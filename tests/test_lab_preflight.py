from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
LAB_SCRIPTS = REPO_ROOT / "skills" / "virtual-customer-lab" / "scripts"
PREFLIGHT_CLI = LAB_SCRIPTS / "lab_preflight.py"
sys.path.insert(0, str(LAB_SCRIPTS))

import contact_sheet as cs  # noqa: E402
import customer_lab_gate as clg  # noqa: E402
import run_envelope as re_env  # noqa: E402


def _run_cli(args: list[str], *, cwd: Path) -> tuple[int, dict]:
    res = subprocess.run(
        [sys.executable, str(PREFLIGHT_CLI), *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
    )
    payload = json.loads(res.stdout) if res.stdout.strip() else {}
    return res.returncode, payload


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)
    return res.stdout.strip()


def _init_git_repo(repo: Path) -> str:
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    (repo / "src" / "theme").mkdir(parents=True)
    (repo / "src" / "theme" / "colors.css").write_text("body { color: #111; }\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")
    return _git(repo, "rev-parse", "HEAD")


def _write_personas(lab_dir: Path, *, leak: bool = False) -> None:
    lab_dir.mkdir(parents=True, exist_ok=True)
    personas = [
        {"id": "P1", "name": "Switcher", "goal_prompt": "Try onboarding and export a sample project."},
        {
            "id": "P2",
            "name": "Localized Specialist",
            "goal_prompt": "Inspect src/theme/colors.ts in docs/PRD.md" if leak else "Switch language and toggle Dark Mode.",
        },
        {"id": "P3", "name": "Power User", "goal_prompt": "Use keyboard navigation and search."},
        {"id": "P4", "name": "Skeptical Buyer", "goal_prompt": "Check pricing transparency and undo safety."},
    ]
    (lab_dir / "personas.json").write_text(json.dumps(personas, indent=2), encoding="utf-8")


def _write_report(
    reports_dir: Path,
    *,
    run_id: str,
    sha: str,
    pid: str,
    score: float = 9.0,
    verdict: str = "BUY_NOW",
    findings: list[dict] | None = None,
    fixes: list[dict] | None = None,
) -> Path:
    rep = {
        "run_id": run_id,
        "artifact_sha256": sha,
        "persona_id": pid,
        "persona_name": f"Persona {pid}",
        "score_out_of_10": score,
        "verdict": verdict,
        "prd_checks": [{"prd_id": "J1", "status": "PASS", "notes": "Smooth journey", "screenshot": "s.png"}],
        "fix_verifications": fixes or [],
        "findings": findings or [],
        "aha_moments": ["Fast and clear"],
        "customer_quote": "Worth buying.",
    }
    p = reports_dir / f"{pid}.json"
    p.write_text(json.dumps(rep, indent=2), encoding="utf-8")
    return p


def _make_solid_png(path: Path, rgb: tuple[int, int, int], *, w: int = 96, h: int = 60) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(cs.encode_png_rgb(w, h, bytes(rgb) * (w * h)))


def _make_banner_png(path: Path, bg: tuple[int, int, int], banner: tuple[int, int, int], *, w: int = 96, h: int = 60) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = bytearray(bytes(bg) * (w * h))
    # Draw thin 3px alert strip across full width at top
    for y in range(3):
        for x in range(w):
            off = (y * w + x) * 3
            buf[off : off + 3] = bytes(banner)
    path.write_bytes(cs.encode_png_rgb(w, h, bytes(buf)))


class LabPreflightTests(unittest.TestCase):
    def test_quota_blindness_leak_bundle_hash_and_qa_prerequisite(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            head_sha = _init_git_repo(repo)
            lab_dir = repo / ".customer-lab"

            # Create a directory bundle artifact (like macOS .app or Web dist/)
            bundle = repo / "dist" / "MyApp.app"
            (bundle / "Contents").mkdir(parents=True)
            (bundle / "Contents" / "app.bin").write_bytes(b"release-v1")
            (bundle / ".DS_Store").write_bytes(b"ignored-macos-junk")
            expected_bundle_sha = re_env.sha256_path(bundle)
            self.assertEqual(len(expected_bundle_sha), 64)

            # 1. Missing quota without --no-quota-check -> fail-closed exit 2
            _write_personas(lab_dir)
            rc, out = _run_cli(["preflight", "--repo", str(repo), "--artifact", str(bundle)], cwd=repo)
            self.assertEqual(rc, 2, out)
            self.assertEqual(out["reason"], "quota_missing_fail_closed")

            # 2. Quota >= 95% -> fail-closed exit 2
            rc, out = _run_cli(
                ["preflight", "--repo", str(repo), "--artifact", str(bundle), "--quota-pct", "96"], cwd=repo
            )
            self.assertEqual(rc, 2, out)
            self.assertEqual(out["reason"], "quota_hard_stop")

            # 3. Blindness leak in personas.json -> fail-closed exit 2
            _write_personas(lab_dir, leak=True)
            rc, out = _run_cli(
                ["preflight", "--repo", str(repo), "--artifact", str(bundle), "--no-quota-check", "--dry-run"],
                cwd=repo,
            )
            self.assertEqual(rc, 2, out)
            self.assertIn("source-code path", " ".join(out["errors"]))
            _write_personas(lab_dir, leak=False)

            # 4. qa-engine.json present but no QA summary yet -> fail-closed exit 2
            (repo / "qa-engine.json").write_text(
                json.dumps({"schema_version": "2.2", "project": "Demo", "platform": "web", "report_dir": "dist/qa-reports", "layers": {"l1": {"command": ["true"]}}}),
                encoding="utf-8",
            )
            rc, out = _run_cli(
                ["preflight", "--repo", str(repo), "--artifact", str(bundle), "--no-quota-check", "--dry-run"],
                cwd=repo,
            )
            self.assertEqual(rc, 2, out)
            self.assertIn("zero-touch-qa prerequisite failed", " ".join(out["errors"]))

            # 5. Stale QA summary (wrong commit SHA) -> fail-closed exit 2
            qa_dir = repo / "dist" / "qa-reports"
            qa_dir.mkdir(parents=True, exist_ok=True)
            (qa_dir / "latest-merge-summary.json").write_text(
                json.dumps(
                    {
                        "run_id": "qa-1",
                        "commit_sha": "0000000000000000000000000000000000000000",
                        "status": "PASS",
                        "fast": False,
                        "tree_clean_start": True,
                        "tree_clean_end": True,
                        "required_auditor_groups": [],
                    }
                ),
                encoding="utf-8",
            )
            rc, out = _run_cli(
                ["preflight", "--repo", str(repo), "--artifact", str(bundle), "--no-quota-check", "--dry-run"],
                cwd=repo,
            )
            self.assertEqual(rc, 2, out)

            # 6. Fresh passing QA summary matching exact HEAD -> dry-run exit 0!
            (qa_dir / "latest-merge-summary.json").write_text(
                json.dumps(
                    {
                        "run_id": "qa-2",
                        "commit_sha": head_sha,
                        "status": "PASS",
                        "fast": False,
                        "tree_clean_start": True,
                        "tree_clean_end": True,
                        "required_auditor_groups": [],
                    }
                ),
                encoding="utf-8",
            )
            rc, out = _run_cli(
                ["preflight", "--repo", str(repo), "--artifact", str(bundle), "--quota-pct", "40", "--dry-run"],
                cwd=repo,
            )
            self.assertEqual(rc, 0, out)
            self.assertEqual(out["decision"], "DRY_RUN_OK")
            self.assertEqual(out["manifest_preview"]["artifact_sha256"], expected_bundle_sha)

    def test_idempotent_ready_skip_delta_routing_triggers_and_locks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            _init_git_repo(repo)
            lab_dir = repo / ".customer-lab"
            _write_personas(lab_dir)
            (lab_dir / "lab-config.json").write_text(
                json.dumps(
                    {
                        "schema_version": "2.2",
                        "canary_count": 1,
                        "surface_owners": {"P2": ["src/theme/"]},
                    }
                ),
                encoding="utf-8",
            )
            art = repo / "release.bin"
            art.write_bytes(b"rc-b24")

            # 1. Initial full run via preflight
            rc, pre1 = _run_cli(
                ["preflight", "--repo", str(repo), "--artifact", str(art), "--skip-qa-check", "--no-quota-check"],
                cwd=repo,
            )
            self.assertEqual(rc, 0, pre1)
            self.assertEqual(pre1["run_mode"], "full")
            m1_path = Path(pre1["manifest_path"])
            r1_dir = Path(pre1["reports_dir"])

            # Concurrent second run MUST fail-closed while lock is held!
            rc_dup, out_dup = _run_cli(
                ["preflight", "--repo", str(repo), "--artifact", str(art), "--skip-qa-check", "--no-quota-check"],
                cwd=repo,
            )
            self.assertEqual(rc_dup, 2, out_dup)
            self.assertIn("Another lab run is currently active", " ".join(out_dup["errors"]))

            # Complete all 4 reports + health=0 -> finalize-run records last_ready + last_full_run + releases lock
            for pid in ("P1", "P2", "P3", "P4"):
                _write_report(r1_dir, run_id=pre1["run_id"], sha=pre1["artifact_sha256"], pid=pid)
            m1 = json.loads(m1_path.read_text(encoding="utf-8"))
            m1["health"] = {"crashes": 0, "leaks": 0, "orphan_artifacts": 0}
            m1_path.write_text(json.dumps(m1, indent=2), encoding="utf-8")

            rc_fin, out_fin = _run_cli(
                ["finalize-run", "--lab-dir", str(lab_dir), "--manifest", str(m1_path), "--reports-dir", str(r1_dir)],
                cwd=repo,
            )
            self.assertEqual(rc_fin, 0, out_fin)
            self.assertTrue(out_fin["recorded_ready"])
            self.assertTrue(out_fin["recorded_full_baseline"])

            # 2. Same artifact + same personas -> 0-token SKIP_ALREADY_READY (exit 10)!
            rc_skip, out_skip = _run_cli(
                ["preflight", "--repo", str(repo), "--artifact", str(art), "--skip-qa-check", "--no-quota-check"],
                cwd=repo,
            )
            self.assertEqual(rc_skip, 10, out_skip)
            self.assertEqual(out_skip["decision"], "SKIP_ALREADY_READY")

            # 3. Small theme tweak (b24 -> b26) -> `--mode auto` routes to `delta` with P2 (owner) + 1 canary!
            (repo / "src" / "theme" / "colors.css").write_text("body { color: #222; }\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "tweak default theme")
            art.write_bytes(b"rc-b26")

            rc_d, pre_d = _run_cli(
                [
                    "preflight",
                    "--repo",
                    str(repo),
                    "--artifact",
                    str(art),
                    "--mode",
                    "auto",
                    "--required-fix-ids",
                    "P1-THEME",
                    "--skip-qa-check",
                    "--no-quota-check",
                ],
                cwd=repo,
            )
            self.assertEqual(rc_d, 0, pre_d)
            self.assertEqual(pre_d["run_mode"], "delta")
            self.assertIn("P2", pre_d["interactive_personas"])
            self.assertEqual(len(pre_d["canary_personas"]), 1)
            self.assertEqual(len(pre_d["interactive_personas"]), 2)
            self.assertEqual(len(pre_d["regression_check_personas"]), 2)
            self.assertTrue(pre_d["require_phase_a_lock"])

            # Test Phase A lock helper + overwrite protection
            md_path = Path(pre_d["manifest_path"])
            rd_dir = Path(pre_d["reports_dir"])
            p2_rep = _write_report(rd_dir, run_id=pre_d["run_id"], sha=pre_d["artifact_sha256"], pid="P2")
            rc_lk, out_lk = _run_cli(
                ["lock-phase-a", "--manifest", str(md_path), "--persona-id", "P2", "--report", str(p2_rep)],
                cwd=repo,
            )
            self.assertEqual(rc_lk, 0, out_lk)
            # Refuses silent overwrite without --force
            rc_lk2, _ = _run_cli(
                ["lock-phase-a", "--manifest", str(md_path), "--persona-id", "P2", "--report", str(p2_rep)],
                cwd=repo,
            )
            self.assertEqual(rc_lk2, 2)

            # Release lock before testing trigger escalation
            _run_cli(["release-lock", "--lab-dir", str(lab_dir), "--run-id", pre_d["run_id"]], cwd=repo)

            # 4. Touching a global full_council_trigger (src/auth/login.ts) -> auto escalates to full, explicit delta fails closed!
            (repo / "src" / "auth").mkdir(parents=True)
            (repo / "src" / "auth" / "login.ts").write_text("export const auth = true;\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "touch auth")
            art.write_bytes(b"rc-b27")

            rc_auto, out_auto = _run_cli(
                [
                    "preflight",
                    "--repo",
                    str(repo),
                    "--artifact",
                    str(art),
                    "--mode",
                    "auto",
                    "--skip-qa-check",
                    "--no-quota-check",
                    "--dry-run",
                ],
                cwd=repo,
            )
            self.assertEqual(rc_auto, 0, out_auto)
            self.assertEqual(out_auto["run_mode"], "full")
            self.assertIn("full_council_triggers", out_auto["mode_reason"])

            rc_force_d, out_force_d = _run_cli(
                [
                    "preflight",
                    "--repo",
                    str(repo),
                    "--artifact",
                    str(art),
                    "--mode",
                    "delta",
                    "--skip-qa-check",
                    "--no-quota-check",
                    "--dry-run",
                ],
                cwd=repo,
            )
            self.assertEqual(rc_force_d, 2, out_force_d)

    def test_check_step_dead_click_and_check_regression_auto_escalation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            p_a = root / "step1.png"
            p_b = root / "step2.png"
            p_banner = root / "step3_banner.png"
            _make_solid_png(p_a, (40, 50, 70))
            _make_solid_png(p_b, (40, 50, 70))
            _make_banner_png(p_banner, (40, 50, 70), (220, 40, 40))

            # 1. check-step catches NO_VISUAL_CHANGE + BLANK_OR_SOLID_SCREEN instead of silently deduplicating
            rc, res = _run_cli(
                ["check-step", "--prev", str(p_a), "--curr", str(p_b), "--expect-change"],
                cwd=root,
            )
            self.assertEqual(rc, 0, res)
            self.assertTrue(res["no_visual_change"])
            self.assertTrue(res["blank_screen"])
            self.assertTrue(res["recommend_zoom"])
            self.assertIn("NO_VISUAL_CHANGE", res["anomalies"])

            # 2. Thin full-width error banner triggers BANNER_OR_STRIP_ALERT (NOT dropped as unchanged!)
            rc_ban, res_ban = _run_cli(
                ["check-step", "--prev", str(p_a), "--curr", str(p_banner), "--expect-change"],
                cwd=root,
            )
            self.assertEqual(rc_ban, 0, res_ban)
            self.assertFalse(res_ban["no_visual_change"])
            self.assertTrue(res_ban["banner_alert"])
            self.assertIn("BANNER_OR_STRIP_ALERT", res_ban["anomalies"])

            # 3. check-regression clean (exit 0) vs auto-escalation (exit 11 + mutates manifest!)
            run_dir = root / "run-delta"
            run_dir.mkdir()
            manifest_path = run_dir / "manifest.json"
            manifest = {
                "run_id": "run-delta",
                "artifact_sha256": "dddd4444444",
                "run_mode": "delta",
                "base_run": {"run_id": "run-base", "artifact_sha256": "aaaa1111111"},
                "expected_personas": ["P1", "P2", "P3"],
                "interactive_personas": ["P1"],
                "regression_check_personas": ["P2", "P3"],
                "escalated_personas": [],
            }
            manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

            # Clean match for P2 -> exit 0
            rc_clean, res_clean = _run_cli(
                ["check-regression", "--manifest", str(manifest_path), "--persona-id", "P2", "--pair", f"{p_a}={p_b}"],
                cwd=root,
            )
            self.assertEqual(rc_clean, 0, res_clean)
            self.assertEqual(res_clean["decision"], "REGRESSION_CLEAN")
            self.assertFalse(res_clean["escalated"])

            # Unexpected error banner on P3 -> exit 11 ESCALATE_TO_INTERACTIVE and promotes P3 into interactive_personas!
            rc_esc, res_esc = _run_cli(
                [
                    "check-regression",
                    "--manifest",
                    str(manifest_path),
                    "--persona-id",
                    "P3",
                    "--pair",
                    f"{p_a}={p_banner}",
                ],
                cwd=root,
            )
            self.assertEqual(rc_esc, 11, res_esc)
            self.assertEqual(res_esc["decision"], "ESCALATE_TO_INTERACTIVE")
            self.assertTrue(res_esc["escalated"])

            updated = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertIn("P3", updated["interactive_personas"])
            self.assertIn("P3", updated["escalated_personas"])
            self.assertNotIn("P3", updated["regression_check_personas"])


if __name__ == "__main__":
    unittest.main()
