from __future__ import annotations

import json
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
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    (repo / ".gitignore").write_text("dist/\n", encoding="utf-8")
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
    def test_validate_manifest_rejects_empty_and_unsafe_configs(self) -> None:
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
                "auditor_groups": [{"id": "../bad/id", "title": "Bad", "screenshot_patterns": ["*.png"]}],
            }
            errs = qr.validate_manifest(bad_manifest, repo)
            self.assertGreaterEqual(len(errs), 4)

    def test_runner_profiles_timeout_dirty_tree_and_strict_l4_reconciliation(self) -> None:
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as outside_td:
            repo = Path(td)
            _write_png(repo / "shots" / "shell-light.png", 0)
            _write_png(repo / "shots" / "modal-settings.png", 16)
            # Symlink pointing outside repo MUST NOT be harvested!
            outside_png = Path(outside_td) / "secret.png"
            _write_png(outside_png, 5)
            (repo / "shots" / "shell-escape.png").symlink_to(outside_png)

            manifest = {
                "schema_version": "2.1",
                "project": "DemoApp",
                "platform": "web",
                "report_dir": "dist/qa-reports",
                "screenshot_globs": ["shots/*.png"],
                "layers": {
                    "spec_gate": {"command": [sys.executable, "-c", "print('spec ok')"]},
                    "l1_invariants": {"command": [sys.executable, "-c", "print('l1 ok')"]},
                    "slow_layer": {"command": [sys.executable, "-c", "import time; time.sleep(10)"], "timeout_sec": 1},
                },
                "profiles": {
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

            # 1. Clean merge-profile run
            rc = qr.main(["--manifest", str(manifest_path), "--profile", "merge", "--compose-sheets"])
            self.assertEqual(rc, 0)
            merge_summary_path = repo / "dist/qa-reports/latest-merge-summary.json"
            summary = json.loads(merge_summary_path.read_text(encoding="utf-8"))
            self.assertTrue(summary["passed"])
            self.assertTrue(summary["tree_clean_start"] and summary["tree_clean_end"])
            self.assertNotIn("shots/shell-escape.png", summary["screenshots_discovered"])
            run_id = summary["run_id"]
            aud_dir = Path(summary["auditor_dir"])

            # 2. Missing L4 auditors MUST FAIL closed!
            ok_no_aud, det_no_aud = qmg.evaluate_merge_gate(merge_summary_path, repo_root=repo)
            self.assertFalse(ok_no_aud)
            self.assertTrue(any("No L4 auditor" in r for r in det_no_aud["reasons"]))

            # 3. Only 1 of 2 groups or empty {} or stale run_id MUST FAIL!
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
            ok_partial, _ = qmg.evaluate_merge_gate(merge_summary_path, repo_root=repo)
            self.assertFalse(ok_partial)

            (aud_dir / "modals.json").write_text("{}", encoding="utf-8")
            ok_empty, _ = qmg.evaluate_merge_gate(merge_summary_path, repo_root=repo)
            self.assertFalse(ok_empty)

            (aud_dir / "modals.json").write_text(
                json.dumps(
                    {
                        "auditor": "modals",
                        "run_id": "stale-run-id",
                        "commit_sha": head_sha,
                        "status": "PASS",
                        "checked_artifacts": ["modals-sheet-1.png"],
                        "findings": [],
                    }
                ),
                encoding="utf-8",
            )
            ok_stale_run, _ = qmg.evaluate_merge_gate(merge_summary_path, repo_root=repo)
            self.assertFalse(ok_stale_run)

            # 4. Both groups valid + exact run_id + commit_sha -> PASS!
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

            # 5. Fast-profile run writes to latest-fast-summary.json & does NOT clobber latest-merge-summary.json
            rc_fast = qr.main(["--manifest", str(manifest_path), "--profile", "fast", "--fast"])
            self.assertEqual(rc_fast, 0)
            self.assertTrue(qmg.evaluate_merge_gate(merge_summary_path, repo_root=repo)[0])

            # 6. Timed-out run MUST overwrite latest-qa-summary.json with status=FAIL (never stale PASS!)
            rc_to = qr.main(["--manifest", str(manifest_path), "--profile", "timeout_prof"])
            self.assertEqual(rc_to, 1)
            latest_qa = json.loads((repo / "dist/qa-reports/latest-qa-summary.json").read_text(encoding="utf-8"))
            self.assertFalse(latest_qa["passed"])
            self.assertEqual(latest_qa["layers_executed"][0]["status"], "TIMEOUT")

            # 7. Dirty working tree -> merge gate fails closed!
            (repo / "README.md").write_text("# Uncommitted change\n", encoding="utf-8")
            rc_dirty = qr.main(["--manifest", str(manifest_path), "--profile", "merge"])
            self.assertEqual(rc_dirty, 0)
            ok_dirty, det_dirty = qmg.evaluate_merge_gate(merge_summary_path, repo_root=repo)
            self.assertFalse(ok_dirty)
            self.assertTrue(any("dirty" in r for r in det_dirty["reasons"]))

    def test_multi_harness_hooks_and_ff_only_allowance(self) -> None:
        # Command parser tests
        self.assertIsNone(qmg.inspect_merge_command("git status"))
        self.assertIsNone(qmg.inspect_merge_command("git merge-base main HEAD"))
        self.assertIsNone(qmg.inspect_merge_command('git commit -m "avoid git merge issues"'))
        self.assertIsNone(qmg.inspect_merge_command("git merge --ff-only origin/reviewer-fix"))
        self.assertEqual(qmg.inspect_merge_command("git -C /tmp/r merge feat/a")["kind"], "git_merge")
        self.assertEqual(qmg.inspect_merge_command("gh pr -R owner/repo merge 42")["kind"], "gh_pr_merge")
        self.assertEqual(qmg.inspect_merge_command("gh api repos/a/b/pulls/42/merge")["kind"], "gh_api_merge")

        with tempfile.TemporaryDirectory() as td:
            missing_report = Path(td) / "missing.json"
            # Antigravity hook contract: exit 0 + {"decision":"deny"} on stdout
            r_agy = subprocess.run(
                [
                    sys.executable,
                    str(QA_SCRIPTS / "qa_merge_gate.py"),
                    "--hook-stdin",
                    "--hook-format",
                    "antigravity",
                    "--report",
                    str(missing_report),
                ],
                input=json.dumps({"command": "git merge feat/x"}),
                text=True,
                capture_output=True,
            )
            self.assertEqual(r_agy.returncode, 0)
            self.assertEqual(json.loads(r_agy.stdout)["decision"], "deny")

            # Claude Code hook contract: exit 2 + permissionDecision=deny on stderr
            r_claude = subprocess.run(
                [
                    sys.executable,
                    str(QA_SCRIPTS / "qa_merge_gate.py"),
                    "--hook-stdin",
                    "--hook-format",
                    "claude",
                    "--report",
                    str(missing_report),
                ],
                input=json.dumps({"tool_input": {"command": "git merge feat/x"}}),
                text=True,
                capture_output=True,
            )
            self.assertEqual(r_claude.returncode, 2)
            self.assertEqual(json.loads(r_claude.stderr)["hookSpecificOutput"]["permissionDecision"], "deny")

            # lean-sdlc Round 2+ Takeover `git merge --ff-only` MUST pass cleanly!
            r_ff = subprocess.run(
                [
                    sys.executable,
                    str(QA_SCRIPTS / "qa_merge_gate.py"),
                    "--hook-stdin",
                    "--hook-format",
                    "claude",
                    "--report",
                    str(missing_report),
                ],
                input=json.dumps({"tool_input": {"command": "git merge --ff-only origin/rev-branch"}}),
                text=True,
                capture_output=True,
            )
            self.assertEqual(r_ff.returncode, 0)


if __name__ == "__main__":
    unittest.main()
