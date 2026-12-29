from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
QA_SCRIPTS = REPO_ROOT / "skills" / "zero-touch-qa" / "scripts"
sys.path.insert(0, str(QA_SCRIPTS))

import contact_sheet as cs  # noqa: E402
import qa_merge_gate as qmg  # noqa: E402
import qa_runner as qr  # noqa: E402


def _init_git_repo(repo: Path) -> str:
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    (repo / ".gitignore").write_text("dist/\nshots/\n", encoding="utf-8")
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
    return subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()


def _write_png(path: Path, shift: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    w, h = 96, 64
    rgb = bytearray(w * h * 3)
    for y in range(h):
        for x in range(w):
            off = (y * w + x) * 3
            v = 220 if ((x + shift) // 16 + y // 16) % 2 == 0 else 40
            rgb[off], rgb[off + 1], rgb[off + 2] = v, (v + shift) % 256, 120
    path.write_bytes(cs.encode_png_rgb(w, h, bytes(rgb)))


class QaRunnerAndGateTests(unittest.TestCase):
    def test_validate_manifest_rejects_empty_string_bools_and_unknown_keys(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            self.assertTrue(qr.validate_manifest({"layers": {}}, repo))
            bad_manifest = {
                "schema_version": "2.1",
                "project": "X",
                "platform": "web",
                "report_dir": "../../escape",
                "screenshot_globs": ["../outside/*.png"],
                "layers": {"l1": {"cmd": "echo hi"}},
                "profiles": {
                    "merge": {
                        "layers": ["l1"],
                        "allow_fast": "false",  # R2-F12: string bool MUST fail!
                        "typo_key": True,       # R2-F12: unknown key MUST fail!
                    }
                },
                "auditor_groups": [{"id": "../bad/id", "title": "Bad", "screenshot_patterns": ["*.png"]}],
            }
            errs = qr.validate_manifest(bad_manifest, repo)
            joined = " ".join(errs)
            self.assertIn("allow_fast", joined)
            self.assertIn("unknown key", joined)
            self.assertGreaterEqual(len(errs), 6)

            # `--layers` MUST override `--profile` consistently with --help (Opus P3)
            good = {
                "schema_version": "2.1",
                "project": "X",
                "platform": "web",
                "layers": {"spec_gate": {"command": ["true"]}, "l1_invariants": {"command": ["true"]}},
                "profiles": {"merge": {"layers": ["spec_gate", "l1_invariants"]}},
            }
            prof, sel, _ = qr.resolve_profile_and_layers(good, profile="merge", raw_layers="spec_gate")
            self.assertEqual(prof, "custom")
            self.assertEqual(sel, ["spec_gate"])

    def test_runner_fresh_screenshots_profiles_timeout_and_strict_l4_reconciliation(self) -> None:
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as outside_td:
            repo = Path(td)
            # Symlink pointing outside repo MUST NOT be harvested!
            outside_png = Path(outside_td) / "secret.png"
            _write_png(outside_png, 5)
            (repo / "shots").mkdir(parents=True)
            (repo / "shots" / "shell-escape.png").symlink_to(outside_png)

            # Layer writes fresh PNGs directly into $QA_SCREENSHOT_DIR (isolated run dir, never dirties tree!)
            emit_shots_code = (
                "import os, sys; from pathlib import Path; "
                f"sys.path.insert(0, {str(QA_SCRIPTS)!r}); import contact_sheet as cs; "
                "d = Path(os.environ['QA_SCREENSHOT_DIR']); "
                "w,h = 64,48; "
                "(d / 'shell-light.png').write_bytes(cs.encode_png_rgb(w,h, bytes([200,120,80]*w*h))); "
                "(d / 'modal-settings.png').write_bytes(cs.encode_png_rgb(w,h, bytes([80,140,210]*w*h)))"
            )
            manifest = {
                "schema_version": "2.1",
                "project": "DemoApp",
                "platform": "web",
                "report_dir": "dist/qa-reports",
                "screenshot_globs": ["shots/*.png"],
                "layers": {
                    "spec_gate": {"command": [sys.executable, "-c", "print('spec ok')"]},
                    "l1_invariants": {"command": [sys.executable, "-c", emit_shots_code]},
                    "slow_layer": {"command": [sys.executable, "-c", "import time; time.sleep(10)"], "timeout_sec": 1},
                },
                "profiles": {
                    "starter": {"layers": ["spec_gate", "l1_invariants"], "allow_fast": True, "require_auditors": False, "require_clean_tree": False},
                    "fast": {"layers": ["spec_gate"], "allow_fast": True, "require_auditors": False, "require_clean_tree": False},
                    "merge": {"layers": ["spec_gate", "l1_invariants"], "allow_fast": False, "require_auditors": True, "require_clean_tree": True},
                    "timeout_prof": {"layers": ["slow_layer"], "allow_fast": False, "require_auditors": False, "require_clean_tree": True},
                },
                "auditor_groups": [
                    {"id": "shell", "title": "Shell", "screenshot_patterns": ["*shell*"]},
                    {"id": "modals", "title": "Modals", "screenshot_patterns": ["*modal*"]},
                ],
                "convergence": {"max_iterations": 3, "fail_on_severities": ["P0", "P1", "P2"]},
            }
            manifest_path = repo / "qa-engine.json"
            manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            head_sha = _init_git_repo(repo)

            # 0. Starter profile MUST succeed even when screenshots match auditor groups (R2-F19)
            rc_st = qr.main(["--manifest", str(manifest_path), "--profile", "starter"])
            self.assertEqual(rc_st, 0)
            st_path = repo / "dist/qa-reports/latest-starter-summary.json"
            ok_st, det_st = qmg.evaluate_merge_gate(
                st_path, repo_root=repo, allowed_profiles={"starter"}, allow_fast=True, allow_dirty=True
            )
            self.assertTrue(ok_st, det_st)

            # 1. Clean merge-profile run harvests fresh PNGs from $QA_SCREENSHOT_DIR with clean tree!
            rc = qr.main(["--manifest", str(manifest_path), "--profile", "merge", "--compose-sheets"])
            self.assertEqual(rc, 0)
            merge_summary_path = repo / "dist/qa-reports/latest-merge-summary.json"
            summary = json.loads(merge_summary_path.read_text(encoding="utf-8"))
            self.assertTrue(summary["passed"])
            self.assertTrue(summary["tree_clean_start"] and summary["tree_clean_end"])
            self.assertNotIn("shots/shell-escape.png", summary["screenshots_discovered"])
            self.assertEqual(summary["required_auditor_groups"], ["shell", "modals"])
            run_id = summary["run_id"]
            aud_dir = Path(summary["auditor_dir"])

            # 2. Missing L4 auditors MUST FAIL closed!
            ok_no_aud, det_no_aud = qmg.evaluate_merge_gate(merge_summary_path, repo_root=repo)
            self.assertFalse(ok_no_aud)
            self.assertTrue(any("No L4 auditor" in r for r in det_no_aud["reasons"]))

            # 3. Unrelated auditor citing nonexistent artifact or malformed finding MUST FAIL (R2-F04)!
            (aud_dir / "rogue.json").write_text(
                json.dumps(
                    {
                        "auditor": "rogue",
                        "run_id": run_id,
                        "commit_sha": head_sha,
                        "status": "PASS",
                        "checked_artifacts": ["missing.png"],
                        "findings": [{"severity": "P3"}],
                    }
                ),
                encoding="utf-8",
            )
            ok_rogue, det_rogue = qmg.evaluate_merge_gate(merge_summary_path, repo_root=repo)
            self.assertFalse(ok_rogue)
            joined_rogue = " ".join(det_rogue["reasons"])
            self.assertIn("not belonging to run", joined_rogue)
            self.assertIn("Unexpected auditor", joined_rogue)
            (aud_dir / "rogue.json").unlink()

            # 4. Both required groups valid + exact run_id + commit_sha + valid run artifact -> PASS!
            (aud_dir / "shell.json").write_text(
                json.dumps(
                    {
                        "auditor": "shell",
                        "run_id": run_id,
                        "commit_sha": head_sha,
                        "status": "PASS",
                        "checked_artifacts": ["shell-sheet-1.png"],
                        "findings": [],
                    }
                ),
                encoding="utf-8",
            )
            (aud_dir / "modals.json").write_text(
                json.dumps(
                    {
                        "auditor": "modals",
                        "run_id": run_id,
                        "commit_sha": head_sha,
                        "status": "PASS",
                        "checked_artifacts": ["modals-sheet-1.png"],
                        "findings": [
                            {
                                "id": "M1",
                                "severity": "P3",
                                "category": "typography",
                                "screen": "settings",
                                "element_id": None,
                                "description": "Minor label polish",
                                "evidence_path": "modals-sheet-1.png",
                                "repro_steps": [],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            ok_good, det_good = qmg.evaluate_merge_gate(merge_summary_path, repo_root=repo)
            self.assertTrue(ok_good, det_good)

            # 5. Fast & dirty report MUST be REFUSED by default merge gate (F4 / R2-F03)!
            (repo / "README.md").write_text("# Dirty edit\n", encoding="utf-8")
            rc_fast = qr.main(["--manifest", str(manifest_path), "--profile", "fast", "--fast"])
            self.assertEqual(rc_fast, 0)
            fast_path = repo / "dist/qa-reports/latest-fast-summary.json"
            ok_fast_def, det_fast_def = qmg.evaluate_merge_gate(fast_path, repo_root=repo)
            self.assertFalse(ok_fast_def)
            joined_fast = " ".join(det_fast_def["reasons"])
            self.assertIn("not authorized", joined_fast)
            self.assertIn("Fast-mode", joined_fast)
            self.assertIn("dirty", joined_fast)
            # Clean merge summary was NOT clobbered by fast run!
            self.assertTrue(qmg.evaluate_merge_gate(merge_summary_path, repo_root=repo)[0])

            # 6. Stale screenshot older than run start MUST NOT satisfy required auditor group (F5 / F6)!
            (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
            stale_shot = repo / "shots" / "modal-old.png"
            _write_png(stale_shot, 7)
            old_ts = 1_600_000_000.0
            os.utime(stale_shot, (old_ts, old_ts))
            manifest_no_modal = dict(manifest)
            manifest_no_modal["layers"] = {
                **manifest["layers"],
                "l1_invariants": {"command": [sys.executable, "-c", "print('no shots emitted')"]},
            }
            m_stale_path = repo / "qa-stale.json"
            m_stale_path.write_text(json.dumps(manifest_no_modal), encoding="utf-8")
            rc_stale = qr.main(["--manifest", str(m_stale_path), "--profile", "merge"])
            self.assertEqual(rc_stale, 1, "Missing fresh screenshots for required group MUST fail merge run!")

            # 7. Timed-out run MUST overwrite latest-qa-summary.json with status=FAIL
            rc_to = qr.main(["--manifest", str(manifest_path), "--profile", "timeout_prof"])
            self.assertEqual(rc_to, 1)
            latest_qa = json.loads((repo / "dist/qa-reports/latest-qa-summary.json").read_text(encoding="utf-8"))
            self.assertFalse(latest_qa["passed"])
            self.assertEqual(latest_qa["layers_executed"][0]["status"], "TIMEOUT")

    def test_shell_parser_antigravity_payload_and_incoming_ref_sha_verification(self) -> None:
        # Non-merges
        self.assertEqual(qmg.inspect_merge_commands("git status"), [])
        self.assertEqual(qmg.inspect_merge_commands("git merge-base main HEAD"), [])
        self.assertEqual(qmg.inspect_merge_commands('git commit -m "avoid git merge issues"'), [])

        # Complex shell forms (F2 / R2-F02)
        self.assertEqual(qmg.inspect_merge_commands("echo hi\ngit merge feat/x")[0]["refs"], ["feat/x"])
        self.assertEqual(qmg.inspect_merge_commands("(git merge feat/x)")[0]["refs"], ["feat/x"])
        self.assertEqual(qmg.inspect_merge_commands("bash -c 'git merge feat/x'")[0]["refs"], ["feat/x"])
        self.assertEqual(qmg.inspect_merge_commands('eval "git merge feat/x"')[0]["refs"], ["feat/x"])
        self.assertEqual(qmg.inspect_merge_commands("if true; then gh pr merge 42; fi")[0]["pr_ref"], "42")
        m_env = qmg.inspect_merge_commands("env GH_TOKEN=a gh pr merge 42 -R owner/repo --match-head-commit deadbeef")[0]
        self.assertEqual(m_env["gh_repo"], "owner/repo")
        self.assertEqual(m_env["match_head_commit"], "deadbeef")
        self.assertEqual(qmg.inspect_merge_commands("git merge --ff-only --no-ff feat/x")[0]["ff_mode"], "no-ff")
        self.assertEqual(
            qmg.inspect_merge_commands("gh api graphql -f query='mutation { mergePullRequest(input:{}) { clientMutationId } }'")[0]["kind"],
            "gh_api_merge",
        )
        # Multi-merge returns EVERY merge!
        both = qmg.inspect_merge_commands("git merge feat/a && gh pr merge 42")
        self.assertEqual([m["kind"] for m in both], ["git_merge", "gh_pr_merge"])
        # Parse error containing merge token fails closed!
        self.assertEqual(qmg.inspect_merge_commands("git merge 'unclosed")[0]["kind"], "unparseable_merge")

        # Real git repo incoming-ref SHA verification + Antigravity real payload format (F1, F3, R2-F01)
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            main_sha = _init_git_repo(repo)
            manifest = {
                "schema_version": "2.1",
                "project": "HookDemo",
                "platform": "cli-api",
                "report_dir": "dist/qa-reports",
                "layers": {"spec_gate": {"command": [sys.executable, "-c", "print('ok')"]}},
                "profiles": {"merge": {"layers": ["spec_gate"], "allow_fast": False, "require_auditors": False, "require_clean_tree": True}},
            }
            (repo / "qa-engine.json").write_text(json.dumps(manifest), encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "qa-engine.json"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "add manifest"], check=True)
            main_sha = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()

            # QA runs cleanly on `main`
            self.assertEqual(qr.main(["--manifest", str(repo / "qa-engine.json"), "--profile", "merge"]), 0)

            # Create untested `topic` branch
            subprocess.run(["git", "-C", str(repo), "checkout", "-q", "-b", "topic"], check=True)
            (repo / "feature.txt").write_text("untested\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "feature.txt"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "untested feat"], check=True)
            topic_sha = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()

            # On non-protected `topic`, Lean SDLC `--ff-only` and `git merge main` are ALLOWED!
            for allowed_cmd in ("git merge --ff-only origin/rev", "git merge main"):
                r_ok = subprocess.run(
                    [sys.executable, str(QA_SCRIPTS / "qa_merge_gate.py"), "--hook-stdin", "--hook-format", "antigravity"],
                    input=json.dumps({"toolCall": {"args": {"CommandLine": allowed_cmd, "Cwd": str(repo)}}}),
                    text=True,
                    capture_output=True,
                )
                self.assertEqual(r_ok.returncode, 0)
                self.assertEqual(r_ok.stdout.strip(), "", f"Expected allow for {allowed_cmd}, got: {r_ok.stdout}")

            # Switch back to protected `main`: `git merge topic` & `git merge --ff-only topic` MUST be DENIED!
            subprocess.run(["git", "-C", str(repo), "checkout", "-q", "main"], check=True)
            for blocked_cmd in ("git merge topic", "git merge --ff-only topic"):
                r_agy = subprocess.run(
                    [sys.executable, str(QA_SCRIPTS / "qa_merge_gate.py"), "--hook-stdin", "--hook-format", "antigravity"],
                    input=json.dumps({"toolCall": {"args": {"CommandLine": blocked_cmd, "Cwd": str(repo)}}}),
                    text=True,
                    capture_output=True,
                )
                self.assertEqual(r_agy.returncode, 0)
                dec = json.loads(r_agy.stdout)
                self.assertEqual(dec["decision"], "deny", f"Must deny {blocked_cmd} when only main was QA'd!")
                self.assertIn(topic_sha[:12], dec["reason"])

            # Non-empty unextractable hook payload MUST fail-closed (F1)!
            r_unex = subprocess.run(
                [sys.executable, str(QA_SCRIPTS / "qa_merge_gate.py"), "--hook-stdin", "--hook-format", "antigravity"],
                input=json.dumps({"unexpected": "shape"}),
                text=True,
                capture_output=True,
            )
            self.assertEqual(r_unex.returncode, 0)
            self.assertEqual(json.loads(r_unex.stdout)["decision"], "deny")

            # Run QA on `topic` (with `main` as ancestor): now `git merge --no-ff topic` on `main` PASSES!
            subprocess.run(["git", "-C", str(repo), "checkout", "-q", "topic"], check=True)
            self.assertEqual(qr.main(["--manifest", str(repo / "qa-engine.json"), "--profile", "merge"]), 0)
            subprocess.run(["git", "-C", str(repo), "checkout", "-q", "main"], check=True)
            r_pass = subprocess.run(
                [sys.executable, str(QA_SCRIPTS / "qa_merge_gate.py"), "--hook-stdin", "--hook-format", "antigravity"],
                input=json.dumps({"toolCall": {"args": {"CommandLine": "git merge --no-ff topic", "Cwd": str(repo)}}}),
                text=True,
                capture_output=True,
            )
            self.assertEqual(r_pass.returncode, 0)
            self.assertEqual(r_pass.stdout.strip(), "", f"Expected allow after QA on topic, got: {r_pass.stdout}")

            # Advance `main` so `topic` diverges -> 3-way merge tree untested -> MUST DENY!
            (repo / "other.txt").write_text("main moved\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "other.txt"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "main moved"], check=True)
            r_div = subprocess.run(
                [sys.executable, str(QA_SCRIPTS / "qa_merge_gate.py"), "--hook-stdin", "--hook-format", "claude"],
                input=json.dumps({"tool_input": {"command": "git merge --no-ff topic"}, "cwd": str(repo)}),
                text=True,
                capture_output=True,
            )
            self.assertEqual(r_div.returncode, 2)
            self.assertIn("not an ancestor", json.loads(r_div.stderr)["hookSpecificOutput"]["permissionDecisionReason"])

            # Verified --batch-manifest allows landing constituent PR tested on batch_sha (F14)
            bm_path = repo / "batch-manifest.json"
            bm_path.write_text(
                json.dumps({"base_sha": main_sha, "batch_sha": topic_sha, "pr_heads": [{"pr": 42, "sha": topic_sha}]}),
                encoding="utf-8",
            )
            r_bm = subprocess.run(
                [
                    sys.executable,
                    str(QA_SCRIPTS / "qa_merge_gate.py"),
                    "--hook-stdin",
                    "--hook-format",
                    "claude",
                    "--batch-manifest",
                    str(bm_path),
                ],
                input=json.dumps({"tool_input": {"command": "git merge --no-ff topic"}, "cwd": str(repo)}),
                text=True,
                capture_output=True,
            )
            self.assertEqual(r_bm.returncode, 0, r_bm.stderr)

            # Mock `gh` CLI to test gh pr merge requiring --match-head-commit (R2-F02)
            fake_bin = repo / "fake_bin"
            fake_bin.mkdir()
            gh_mock = fake_bin / "gh"
            gh_mock.write_text(f"#!/usr/bin/env bash\necho {topic_sha}\n", encoding="utf-8")
            gh_mock.chmod(0o755)
            mock_env = {**os.environ, "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}"}

            r_gh_unpinned = subprocess.run(
                [sys.executable, str(QA_SCRIPTS / "qa_merge_gate.py"), "--hook-stdin", "--hook-format", "codex"],
                input=json.dumps({"command": "gh pr merge 42 -R o/r"}),
                env=mock_env,
                text=True,
                capture_output=True,
            )
            self.assertEqual(r_gh_unpinned.returncode, 2)
            self.assertIn("--match-head-commit", r_gh_unpinned.stderr)

            r_gh_pinned = subprocess.run(
                [sys.executable, str(QA_SCRIPTS / "qa_merge_gate.py"), "--hook-stdin", "--hook-format", "codex"],
                input=json.dumps({"command": f"gh pr merge 42 -R o/r --match-head-commit {topic_sha}", "cwd": str(repo)}),
                env=mock_env,
                text=True,
                capture_output=True,
            )
            self.assertEqual(r_gh_pinned.returncode, 0, r_gh_pinned.stderr)


if __name__ == "__main__":
    unittest.main()
