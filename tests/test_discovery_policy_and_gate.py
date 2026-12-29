from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DISC_SCRIPTS = REPO_ROOT / "skills" / "product-discovery-loop" / "scripts"
sys.path.insert(0, str(DISC_SCRIPTS))

import discovery_policy as dp  # noqa: E402
import gate_common as gc  # noqa: E402


def _init_git_repo(repo: Path) -> str:
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    (repo / ".gitignore").write_text(".discovery/state/\n", encoding="utf-8")
    (repo / ".github" / "workflows").mkdir(parents=True, exist_ok=True)
    (repo / ".github" / "workflows" / "ci.yml").write_text("name: CI\n", encoding="utf-8")
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "app.ts").write_text("export const v = 1;\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
    return subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()


class DiscoveryPolicyAndGateTests(unittest.TestCase):
    def test_multilingual_policy_host_allowlist_and_http_mutation_guard(self) -> None:
        cfg = {
            "environment": {
                "mode": "staging",
                "base_url": "http://localhost:3000",
                "allowed_hosts": ["localhost", "127.0.0.1"],
            },
            "deny_list": {
                "extra_phrases": ["nuke workspace"],
                "allowed_test_ids": ["safe-theme-toggle"],
                "allowed_mutation_paths": ["/api/auth/login"],
            },
            "budgets": {"max_steps_per_plan": 5},
        }
        # Allowed safe labels (including "Display settings" -> must NOT false-match "pay")
        self.assertTrue(dp.evaluate_action({"op": "click", "name": "Display settings"}, cfg)[0])
        self.assertTrue(dp.evaluate_action({"op": "click", "name": "", "test_id": "safe-theme-toggle"}, cfg)[0])
        self.assertTrue(dp.evaluate_action({"op": "goto", "url": "/dashboard"}, cfg)[0])

        # Blocked EN + VI (NFC and NFD!) + "Gỡ bỏ" + nameless icon + external host + prod mode (F13 / R2-F09)
        for bad_label in (
            "Delete account",
            "Pay now",
            "Buy now",
            "Transfer funds",
            "Xóa tài khoản",
            "Xo\u0301a ta\u0300i khoa\u0309n",  # Decomposed NFD Vietnamese!
            "Gỡ bỏ thiết bị",
            "Thanh toán",
            "Đăng xuất",
            "",
        ):
            self.assertFalse(dp.evaluate_action({"op": "click", "name": bad_label}, cfg)[0], f"Should block {bad_label!r}")

        self.assertFalse(dp.evaluate_action({"op": "goto", "url": "https://prod.example.com/"}, cfg)[0])
        self.assertFalse(dp.evaluate_action({"op": "key_nav", "key": "Enter"}, cfg)[0])
        self.assertTrue(dp.evaluate_action({"op": "key_nav", "key": "Escape"}, cfg)[0])

        # HTTP mutation guard
        self.assertTrue(dp.evaluate_request("GET", "/api/items", cfg)[0])
        self.assertTrue(dp.evaluate_request("POST", "/api/auth/login", cfg)[0])
        self.assertFalse(dp.evaluate_request("POST", "/api/users/wipe", cfg)[0])
        self.assertFalse(dp.evaluate_request("DELETE", "/api/auth/login", cfg)[0])

        # Production mode & non-allowlisted base_url forbidden in BOTH validate_plan AND evaluate_action (Opus P2-6, R3-F12)!
        prod_cfg = {**cfg, "environment": {**cfg["environment"], "mode": "production"}}
        self.assertFalse(dp.check_origin("http://localhost:3000/", prod_cfg)[0])
        ok_prod_plan, det_prod_plan = dp.validate_plan({"steps": [{"op": "click", "name": "Display settings"}]}, prod_cfg)
        self.assertFalse(ok_prod_plan, det_prod_plan)

        bad_base_cfg = {
            **cfg,
            "environment": {
                "mode": "staging",
                "base_url": "https://prod.example.com",
                "allowed_hosts": ["localhost"],
            },
        }
        self.assertFalse(dp.evaluate_action({"op": "click", "name": "Open"}, bad_base_cfg)[0])
        self.assertFalse(dp.validate_plan({"steps": [{"op": "click", "name": "Open"}]}, bad_base_cfg)[0])

        # Backslash and userinfo URL host-split bypasses MUST be blocked (Opus P2-7)!
        self.assertFalse(dp.check_origin(r"http://evil.com\@localhost/", cfg)[0])
        self.assertFalse(dp.check_origin("http://evil.com@localhost/", cfg)[0])

        # Exported JS policy contains zero Python-only `(?i)` inline groups and exports NFC normalization
        js_pol = dp.export_js_policy(cfg)
        self.assertNotIn("(?i)", json.dumps(js_pol))
        self.assertEqual(js_pol["unicode_normalization"], "NFC")
        self.assertTrue(js_pol["reject_backslashes"])

    def test_gate_fail_closed_dot_watch_paths_reservation_and_recurrence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            sha1 = _init_git_repo(repo)
            state_file = root / "last_run.json"
            t0 = 1_700_000_000.0

            # 1. Missing quota without --no-quota-check MUST fail closed (EXIT_FAIL_CLOSED=2)
            code_mq, res_mq = gc.evaluate_gate(repo=repo, state_file=state_file, now_ts=t0)
            self.assertEqual(code_mq, gc.EXIT_FAIL_CLOSED)
            self.assertEqual(res_mq["reason"], "quota_missing_fail_closed")

            # 2. Non-git dir MUST fail closed (never fall into weekly_cadence!)
            non_git = root / "not_a_repo"
            non_git.mkdir()
            code_ng, res_ng = gc.evaluate_gate(repo=non_git, state_file=state_file, no_quota_check=True, now_ts=t0)
            self.assertEqual(code_ng, gc.EXIT_FAIL_CLOSED)
            self.assertEqual(res_ng["reason"], "git_unavailable_fail_closed")

            # 3. Corrupt state file MUST fail closed (never reset caps!)
            state_file.write_text("{corrupt", encoding="utf-8")
            code_cs, res_cs = gc.evaluate_gate(repo=repo, state_file=state_file, no_quota_check=True, now_ts=t0)
            self.assertEqual(code_cs, gc.EXIT_FAIL_CLOSED)
            self.assertEqual(res_cs["reason"], "state_corrupt_fail_closed")
            state_file.unlink()

            # 4. Locked acquire-run prevents concurrent double-run; stale/empty finalize-run rejected with ZERO mutation (R2-F08)!
            code_a1, res_a1 = gc.acquire_run(repo=repo, state_file=state_file, watch_paths=[".github/"], no_quota_check=True, now_ts=t0)
            self.assertEqual(code_a1, gc.EXIT_RUN)
            code_a2, res_a2 = gc.acquire_run(repo=repo, state_file=state_file, watch_paths=[".github/"], no_quota_check=True, now_ts=t0 + 5)
            self.assertEqual(code_a2, gc.EXIT_SKIP)
            self.assertEqual(res_a2["reason"], "run_already_active")

            with self.assertRaises(ValueError):
                gc.finalize_run(state_file, run_id="stale-old-run", head_sha="deadbeef", now_ts=t0 + 10)
            with self.assertRaises(ValueError):
                gc.finalize_run(state_file, run_id="", head_sha=sha1, now_ts=t0 + 10)
            # Active reservation & state MUST be untouched!
            cur_state = gc.load_json_dict_strict(state_file)
            self.assertEqual(cur_state["active_reservation"]["run_id"], res_a1["run_id"])
            self.assertNotIn("last_sha", cur_state)

            gc.finalize_run(state_file, run_id=res_a1["run_id"], head_sha=sha1, outcome="completed", now_ts=t0 + 60)

            # 4b. Quota-shed run at 85% (enhancement excluded): BOTH evaluate_gate AND acquire_run report weekly_due=False,
            # and finalize_run refuses --mark-weekly or omitted head_sha (Opus P3-2, R3-F17)!
            state_q = root / "quota_shed.json"
            c_ev, r_ev = gc.evaluate_gate(repo=repo, state_file=state_q, quota_raw=85, now_ts=t0)
            self.assertEqual(c_ev, gc.EXIT_RUN)
            self.assertFalse(r_ev["weekly_due"])
            c_qs, r_qs = gc.acquire_run(repo=repo, state_file=state_q, quota_raw=85, now_ts=t0)
            self.assertEqual(c_qs, gc.EXIT_RUN)
            self.assertFalse(r_qs["weekly_due"])
            with self.assertRaises(ValueError):
                gc.finalize_run(state_q, run_id=r_qs["run_id"], head_sha="", outcome="completed", now_ts=t0 + 20)
            with self.assertRaises(ValueError):
                gc.finalize_run(state_q, run_id=r_qs["run_id"], head_sha=sha1, mark_weekly=True, outcome="completed", now_ts=t0 + 25)
            st_qs = gc.finalize_run(state_q, run_id=r_qs["run_id"], head_sha=sha1, outcome="completed", now_ts=t0 + 30)
            self.assertNotIn("last_weekly_ts", st_qs)

            # Next check on clean repo after cooldown -> EXIT_SKIP (true 0-token idle day!)
            code_idle, res_idle = gc.evaluate_gate(repo=repo, state_file=state_file, watch_paths=[".github/"], no_quota_check=True, now_ts=t0 + 20 * 3600)
            self.assertEqual(code_idle, gc.EXIT_SKIP)
            self.assertEqual(res_idle["reason"], "no_delta")

            # 5. Dot-prefixed watch path `.github/` matches reliably (never stripped by lstrip("./")!)
            (repo / ".github" / "workflows" / "ci.yml").write_text("name: CI v2\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", ".github/workflows/ci.yml"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "ci change"], check=True)
            code_dot, res_dot = gc.evaluate_gate(repo=repo, state_file=state_file, watch_paths=[".github/"], no_quota_check=True, now_ts=t0 + 20 * 3600)
            self.assertEqual(code_dot, gc.EXIT_RUN)
            self.assertIn(".github/workflows/ci.yml", res_dot["matched_files"])

            # 6. Distinct-run_id recurrence + 30-day expiry + transactional cap + latest Taste Memory
            inbox = root / "observations.jsonl"
            decisions = root / "decisions.md"
            decisions.write_text(
                "| Date | Topic | Issue | Decision | Reason |\n"
                "| 2026-12-01 | `enh:a` | #1 | **REJECTED** | No |\n"
                "| 2026-12-10 | `enh:a` | #2 | APPROVED | Changed mind |\n"
                "| 2026-12-12 | `enh:b` | #3 | REJECTED (out of scope) | Skip |\n",
                encoding="utf-8",
            )
            obs_rows = [
                # Two rows in SAME run_id -> recurrence MUST be 1, NOT 2!
                {"obs_id": "o1", "run_id": "run-1", "ts": gc._iso_utc(t0 - 3600), "category": "bug", "root_cause_key": "bug:same-run"},
                {"obs_id": "o2", "run_id": "run-1", "ts": gc._iso_utc(t0 - 3500), "category": "bug", "root_cause_key": "bug:same-run"},
                # Two rows in DISTINCT run_ids -> recurrence MUST be 2!
                {"obs_id": "o3", "run_id": "run-1", "ts": gc._iso_utc(t0 - 7200), "category": "bug", "root_cause_key": "bug:two-runs"},
                {"obs_id": "o4", "run_id": "run-2", "ts": gc._iso_utc(t0 - 1800), "category": "bug", "root_cause_key": "bug:two-runs"},
                # 35-day old held item -> MUST expire!
                {"obs_id": "o_old", "run_id": "run-0", "ts": gc._iso_utc(t0 - 35 * 86400), "category": "bug", "root_cause_key": "bug:expired"},
            ]
            inbox.write_text("\n".join(json.dumps(r) for r in obs_rows) + "\n", encoding="utf-8")
            summ = gc.summarize_untriaged(inbox, decisions_file=decisions, max_enhancements_per_week=2, now_ts=t0)
            self.assertEqual(summ["expired_held_count"], 1)
            by_id = {r["obs_id"]: r for r in summ["untriaged"]}
            self.assertEqual(by_id["o1"]["recurrence_count"], 1)
            self.assertEqual(by_id["o4"]["recurrence_count"], 2)
            # `enh:a` was later APPROVED -> only `enh:b` remains suppressed!
            self.assertEqual([d["key"] for d in summ["rejected_or_deferred_memory"]], ["enh:b"])

            # Weekly enhancement cap enforced transactionally via durable reserve-enhancements + mark-triaged (R3-F13, Opus P3-3)
            # Test JSONL missing trailing newline does NOT corrupt appended reservation!
            inbox.write_text(inbox.read_text(encoding="utf-8").rstrip("\n"), encoding="utf-8")
            r_enh1 = gc.reserve_enhancements(inbox, count=2, run_id="run-1", max_enhancements_per_week=2, now_ts=t0)
            # Even 2000s later (past old 1800s window), unresolved reservation STILL holds capacity for the 7-day window!
            self.assertEqual(gc.summarize_untriaged(inbox, max_enhancements_per_week=2, now_ts=t0 + 2000)["enhancements_remaining_this_week"], 0)
            # Reconciling with empty filed_enhancements WITHOUT release_unused=True MUST fail!
            with self.assertRaises(ValueError):
                gc.append_triage_mark(
                    inbox,
                    triaged_obs_ids=["o1"],
                    filed_enhancements=[],
                    reservation_id=r_enh1["reservation_id"],
                    run_id="run-1",
                    max_enhancements_per_week=2,
                    now_ts=t0 + 5,
                )
            # Concurrent judge attempting another reservation MUST fail before filing external issues!
            with self.assertRaises(ValueError):
                gc.reserve_enhancements(inbox, count=1, run_id="run-2", max_enhancements_per_week=2, now_ts=t0 + 5)
            # Reconciling reservation via mark-triaged with matching run_id succeeds cleanly!
            gc.append_triage_mark(
                inbox,
                triaged_obs_ids=["o1"],
                filed_enhancements=["#1", "#2"],
                reservation_id=r_enh1["reservation_id"],
                run_id="run-1",
                max_enhancements_per_week=2,
                now_ts=t0 + 10,
            )
            with self.assertRaises(ValueError):
                gc.append_triage_mark(inbox, triaged_obs_ids=["o2"], filed_enhancements=["#3"], max_enhancements_per_week=2, now_ts=t0 + 20)

    def test_run_discovery_sh_dry_run_isolation_and_corrupt_config_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "repo"
            repo.mkdir()
            _init_git_repo(repo)
            wrapper = DISC_SCRIPTS / "run_discovery.sh"

            # 1. Missing quota MUST exit non-zero (exit 2), NEVER silently exit 0!
            r_noq = subprocess.run(["bash", str(wrapper), "--repo", str(repo), "--harness", "dry-run"], capture_output=True, text=True)
            self.assertEqual(r_noq.returncode, 2)

            # 2. Corrupt surface-map.json MUST fail closed with exit 2 (F8 / R2-F09)!
            (repo / ".discovery").mkdir(parents=True, exist_ok=True)
            (repo / ".discovery" / "surface-map.json").write_text("{corrupt json", encoding="utf-8")
            r_badcfg = subprocess.run(
                ["bash", str(wrapper), "--repo", str(repo), "--harness", "dry-run", "--no-quota-check"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r_badcfg.returncode, 2)
            (repo / ".discovery" / "surface-map.json").unlink()

            # 3. Dry-run MUST verify gate and release reservation WITHOUT advancing last_sha / schedule state (F7 / R2-F17)!
            r1 = subprocess.run(["bash", str(wrapper), "--repo", str(repo), "--harness", "dry-run", "--no-quota-check"], capture_output=True, text=True)
            self.assertEqual(r1.returncode, 0, r1.stderr)
            st = json.loads((repo / ".discovery/state/last_run.json").read_text(encoding="utf-8"))
            self.assertNotIn("active_reservation", st)
            self.assertNotIn("last_sha", st)
            self.assertNotIn("last_weekly_ts", st)

            # Second dry-run still runs (proving dry-run did NOT consume cooldown or SHA)!
            r2 = subprocess.run(["bash", str(wrapper), "--repo", str(repo), "--harness", "dry-run", "--no-quota-check"], capture_output=True, text=True)
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertIn("Dry-run OK", r2.stdout)

            # 4. Read-only trap catches re-editing an ALREADY-DIRTY file AND commits even when harness exits non-zero (F9 / R2-F16)!
            (repo / "src" / "app.ts").write_text("export const v = 2; // pre-existing dirty edit\n", encoding="utf-8")
            fake_bin = Path(td) / "fake_bin"
            fake_bin.mkdir()
            mock_claude = fake_bin / "claude"
            mock_claude.write_text(
                "#!/usr/bin/env bash\n"
                "echo 'export const v = 999; // tampered!' > src/app.ts\n"
                "exit 1\n",
                encoding="utf-8",
            )
            mock_claude.chmod(0o755)
            mock_env = {**os.environ, "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}"}
            r_tamper = subprocess.run(
                ["bash", str(wrapper), "--repo", str(repo), "--harness", "claude", "--no-quota-check"],
                env=mock_env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(r_tamper.returncode, 3, f"Expected exit 3 on tamper, got {r_tamper.returncode}: {r_tamper.stderr}")
            self.assertIn("SECURITY VIOLATION", r_tamper.stderr)
            st_after = json.loads((repo / ".discovery/state/last_run.json").read_text(encoding="utf-8"))
            self.assertEqual(st_after["last_outcome"], "failed")
            self.assertNotIn("last_sha", st_after)

            # 5. Staging an already-dirty file changes index -> MUST trigger SECURITY VIOLATION (R3-F18)!
            mock_claude.write_text("#!/usr/bin/env bash\ngit add src/app.ts\nexit 0\n", encoding="utf-8")
            (repo / ".discovery/state/last_run.json").unlink()
            r_stage = subprocess.run(
                ["bash", str(wrapper), "--repo", str(repo), "--harness", "claude", "--no-quota-check"],
                env=mock_env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(r_stage.returncode, 3, f"Expected exit 3 on git add tamper, got {r_stage.returncode}: {r_stage.stderr}")
            self.assertIn("SECURITY VIOLATION", r_stage.stderr)

            # 6. Sibling Lean SDLC worktree committing on another branch MUST NOT false-trigger SECURITY VIOLATION (Opus P2-5)!
            subprocess.run(["git", "-C", str(repo), "reset", "-q", "HEAD"], check=True)
            subprocess.run(["git", "-C", str(repo), "checkout", "-q", "--", "src/app.ts"], check=True)
            sib_wt = Path(td) / "sibling-wt"
            subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "-b", "sib-branch", str(sib_wt)], check=True)
            mock_claude.write_text(
                f"#!/usr/bin/env bash\n"
                f"echo 'sib' > {sib_wt}/sib.txt\n"
                f"git -C {sib_wt} add sib.txt && git -C {sib_wt} commit -q -m 'sib commit'\n"
                f"exit 0\n",
                encoding="utf-8",
            )
            (repo / ".discovery/state/last_run.json").unlink()
            r_sib = subprocess.run(
                ["bash", str(wrapper), "--repo", str(repo), "--harness", "claude", "--no-quota-check"],
                env=mock_env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(r_sib.returncode, 0, f"Sibling worktree commit should NOT fail discovery: {r_sib.stderr}")

            # 7. --skip-healthcheck allows offline bootstrap dry-run, and FAILS CLOSED on live harnesses!
            (repo / ".discovery" / "state" / "last_run.json").unlink()
            (repo / ".discovery" / "surface-map.json").write_text(
                json.dumps(
                    {
                        "schema_version": "2.2",
                        "environment": {
                            "mode": "local",
                            "base_url": "http://127.0.0.1:1",
                            "allowed_hosts": ["127.0.0.1", "localhost"],
                            "healthcheck_url": "http://127.0.0.1:1/health",
                            "watch_paths": ["src/"],
                        },
                    }
                ),
                encoding="utf-8",
            )
            r_unhealthy = subprocess.run(
                ["bash", str(wrapper), "--repo", str(repo), "--harness", "dry-run", "--no-quota-check"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r_unhealthy.returncode, 2)
            self.assertIn("env_unhealthy", r_unhealthy.stderr)

            r_skip_ok = subprocess.run(
                [
                    "bash",
                    str(wrapper),
                    "--repo",
                    str(repo),
                    "--harness",
                    "dry-run",
                    "--no-quota-check",
                    "--skip-healthcheck",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r_skip_ok.returncode, 0, r_skip_ok.stderr)
            self.assertIn("Dry-run OK", r_skip_ok.stdout)

            for live_h in ("claude", "codex", "antigravity"):
                r_live_skip = subprocess.run(
                    [
                        "bash",
                        str(wrapper),
                        "--repo",
                        str(repo),
                        "--harness",
                        live_h,
                        "--no-quota-check",
                        "--skip-healthcheck",
                    ],
                    env=mock_env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(r_live_skip.returncode, 2, f"--skip-healthcheck must fail closed for {live_h}")
                self.assertIn("only allowed with --harness dry-run", r_live_skip.stderr)

            # 8. Desktop/macOS/Mobile/CLI local-only config (empty healthcheck_url) passes both policy and dry-run!
            desktop_cfg = {
                "schema_version": "2.2",
                "environment": {
                    "mode": "local",
                    "base_url": "http://127.0.0.1",
                    "allowed_hosts": ["127.0.0.1", "localhost"],
                    "healthcheck_url": "",
                    "watch_paths": ["src/"],
                },
            }
            (repo / ".discovery" / "surface-map.json").write_text(json.dumps(desktop_cfg), encoding="utf-8")
            self.assertTrue(dp.evaluate_action({"op": "click", "name": "Open Preferences"}, desktop_cfg)[0])
            self.assertFalse(dp.evaluate_action({"op": "click", "name": "Xóa toàn bộ"}, desktop_cfg)[0])
            r_desk = subprocess.run(
                ["bash", str(wrapper), "--repo", str(repo), "--harness", "dry-run", "--no-quota-check"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r_desk.returncode, 0, r_desk.stderr)

            # 9. Native local-non-web mode works cleanly WITHOUT any fake loopback base_url,
            #    while STILL failing closed on goto/HTTP calls when allowed_hosts is empty!
            non_web_cfg = {
                "schema_version": "2.2",
                "environment": {
                    "mode": "local-non-web",
                    "base_url": "",
                    "allowed_hosts": [],
                    "healthcheck_url": "",
                    "watch_paths": ["src/"],
                },
                "delivery": {"channel": "local-digest"},
            }
            (repo / ".discovery" / "surface-map.json").write_text(json.dumps(non_web_cfg), encoding="utf-8")
            self.assertTrue(dp.validate_environment(non_web_cfg)[0])
            self.assertTrue(dp.evaluate_action({"op": "click", "name": "Inspect Settings"}, non_web_cfg)[0])
            self.assertFalse(dp.evaluate_action({"op": "goto", "url": "https://example.com"}, non_web_cfg)[0])
            self.assertFalse(dp.evaluate_request("GET", "http://127.0.0.1:8080/health", non_web_cfg)[0])

            # 10. Vendor-agnostic `--harness custom` fails closed without commands, succeeds cleanly when read-only,
            #     and fails with exit 3 if custom explorer mutates a product file!
            r_custom_missing = subprocess.run(
                ["bash", str(wrapper), "--repo", str(repo), "--harness", "custom", "--no-quota-check"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r_custom_missing.returncode, 2)
            self.assertIn("requires both --explorer-cmd and --judge-cmd", r_custom_missing.stderr)

            r_custom_ok = subprocess.run(
                [
                    "bash",
                    str(wrapper),
                    "--repo",
                    str(repo),
                    "--harness",
                    "custom",
                    "--no-quota-check",
                    "--force",
                    "--explorer-cmd",
                    'test -n "$DISCOVERY_RUN_ID" && test "$DISCOVERY_DELIVERY" = "local-digest" && echo explorer-ok',
                    "--judge-cmd",
                    'test -n "$DISCOVERY_PROMPT" && echo judge-ok',
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r_custom_ok.returncode, 0, r_custom_ok.stderr)
            self.assertIn("Completed cleanly", r_custom_ok.stdout)

            r_custom_mut = subprocess.run(
                [
                    "bash",
                    str(wrapper),
                    "--repo",
                    str(repo),
                    "--harness",
                    "custom",
                    "--no-quota-check",
                    "--force",
                    "--explorer-cmd",
                    "echo mut >> src/app.txt",
                    "--judge-cmd",
                    "echo judge-ok",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r_custom_mut.returncode, 3, r_custom_mut.stderr)
            self.assertIn("SECURITY VIOLATION", r_custom_mut.stderr)


if __name__ == "__main__":
    unittest.main()
