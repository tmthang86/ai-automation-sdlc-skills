from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
LAB_SCRIPTS = REPO_ROOT / "skills" / "virtual-customer-lab" / "scripts"
sys.path.insert(0, str(LAB_SCRIPTS))

import customer_lab_gate as clg  # noqa: E402


def _make_report(
    pid: str,
    *,
    run_id: str = "run-1",
    sha: str = "abcdef1234567",
    score: float = 9.0,
    verdict: str = "BUY_NOW",
    findings: list[dict] | None = None,
    fixes: list[dict] | None = None,
) -> dict:
    return {
        "run_id": run_id,
        "artifact_sha256": sha,
        "persona_id": pid,
        "persona_name": f"Persona {pid}",
        "score_out_of_10": score,
        "verdict": verdict,
        "prd_checks": [{"prd_id": "A1", "status": "PASS", "notes": "Works cleanly", "screenshot": "s1.png"}],
        "fix_verifications": fixes or [],
        "findings": findings or [],
        "aha_moments": ["Fast startup"],
        "customer_quote": "Great tool, would buy.",
    }


class CustomerLabGateTests(unittest.TestCase):
    def test_ready_incomplete_and_blocked_states(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            reports = root / "reports"
            reports.mkdir()
            manifest_path = root / "manifest.json"
            manifest = {
                "run_id": "run-1",
                "artifact_sha256": "abcdef1234567",
                "expected_personas": ["P1", "P2", "P3", "P4"],
                "required_fix_ids": ["FIX-1"],
                "min_buy_now_ratio": 0.75,
                "health": {"crashes": 0, "leaks": 0, "orphan_artifacts": 0},
            }
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            # 1. Partial roster (3/4 received, even with 100% BUY_NOW) -> INCOMPLETE (exit 2)
            for pid in ("P1", "P2", "P3"):
                (reports / f"{pid}.json").write_text(
                    json.dumps(_make_report(pid, fixes=[{"item": "FIX-1", "fixed": True, "notes": "ok", "screenshot": "f.png"}] if pid == "P1" else [])),
                    encoding="utf-8",
                )
            code, res = clg.evaluate_customer_lab(manifest_path, reports)
            self.assertEqual(code, clg.EXIT_INCOMPLETE)
            self.assertIn("Missing persona report(s)", " ".join(res["incomplete_reasons"]))

            # 2. Complete 4/4 roster (3 BUY_NOW + 1 LEAN_BUY = 75%) -> READY (exit 0)
            (reports / "P4.json").write_text(json.dumps(_make_report("P4", score=8.4, verdict="LEAN_BUY")), encoding="utf-8")
            code, res = clg.evaluate_customer_lab(manifest_path, reports)
            self.assertEqual(code, clg.EXIT_READY, res)
            self.assertEqual(res["buy_now_ratio"], 0.75)

            # 3. P1 finding missing screenshot -> INCOMPLETE (exit 2)
            (reports / "P4.json").write_text(
                json.dumps(
                    _make_report(
                        "P4",
                        verdict="WAIT_FOR_FIX",
                        findings=[{"severity": "P1", "title": "Overflow", "details": "Clipped", "screenshot": None}],
                    )
                ),
                encoding="utf-8",
            )
            code, _ = clg.evaluate_customer_lab(manifest_path, reports)
            self.assertEqual(code, clg.EXIT_INCOMPLETE)

            # 4. P1 finding WITH screenshot -> BLOCKED (exit 1)
            (reports / "P4.json").write_text(
                json.dumps(
                    _make_report(
                        "P4",
                        verdict="WONT_BUY",
                        findings=[{"severity": "P1", "title": "Overflow", "details": "Clipped", "screenshot": "p4.png"}],
                    )
                ),
                encoding="utf-8",
            )
            code, res = clg.evaluate_customer_lab(manifest_path, reports)
            self.assertEqual(code, clg.EXIT_BLOCKED)
            self.assertEqual(res["p1_count"], 1)

            # 5. Legacy "PASS" verdict rejected (must be WONT_BUY)
            (reports / "P4.json").write_text(json.dumps(_make_report("P4", verdict="PASS")), encoding="utf-8")
            code, _ = clg.evaluate_customer_lab(manifest_path, reports)
            self.assertEqual(code, clg.EXIT_INCOMPLETE)

            # 6. Contradictory prd_checks BUG with empty findings -> BLOCKED (F11)!
            bad_prd = _make_report("P4", verdict="BUY_NOW")
            bad_prd["prd_checks"] = [{"prd_id": "A1", "status": "BUG", "notes": "Broken checkout", "screenshot": "b.png"}]
            (reports / "P4.json").write_text(json.dumps(bad_prd), encoding="utf-8")
            code, res = clg.evaluate_customer_lab(manifest_path, reports)
            self.assertEqual(code, clg.EXIT_BLOCKED, res)

            # 7. Malformed fix_verifications ("fixed": "false" string) & missing required-fix screenshot -> INCOMPLETE (F11 / R2-F10)
            (reports / "P4.json").write_text(
                json.dumps(_make_report("P4", fixes=[{"item": "FIX-1", "fixed": "false", "notes": "bad", "screenshot": "x.png"}])),
                encoding="utf-8",
            )
            code, _ = clg.evaluate_customer_lab(manifest_path, reports)
            self.assertEqual(code, clg.EXIT_INCOMPLETE)

            (reports / "P4.json").write_text(json.dumps(_make_report("P4", verdict="BUY_NOW")), encoding="utf-8")
            (reports / "P1.json").write_text(
                json.dumps(_make_report("P1", fixes=[{"item": "FIX-1", "fixed": True, "notes": "ok", "screenshot": None}])),
                encoding="utf-8",
            )
            code, res = clg.evaluate_customer_lab(manifest_path, reports)
            self.assertEqual(code, clg.EXIT_INCOMPLETE)
            self.assertIn("missing required screenshot", " ".join(res["incomplete_reasons"]))

            # Restore P1 screenshot and test --require-screenshot-files checks fix screenshot existence!
            (reports / "P1.json").write_text(
                json.dumps(_make_report("P1", fixes=[{"item": "FIX-1", "fixed": True, "notes": "ok", "screenshot": "fix1.png"}])),
                encoding="utf-8",
            )
            code_missing_file, _ = clg.evaluate_customer_lab(manifest_path, reports, require_screenshot_files=True)
            self.assertEqual(code_missing_file, clg.EXIT_INCOMPLETE)
            (reports / "fix1.png").write_bytes(b"fake")
            code_has_file, _ = clg.evaluate_customer_lab(manifest_path, reports, require_screenshot_files=True)
            self.assertEqual(code_has_file, clg.EXIT_READY)

            # 8. NaN / non-finite / string min_buy_now_ratio & duplicate expected_personas -> INCOMPLETE (F11 / R2-F10)
            for bad_ratio in ("NaN", 0.0, -0.5, 1.5, True):
                m_bad = {**manifest, "min_buy_now_ratio": bad_ratio}
                manifest_path.write_text(json.dumps(m_bad), encoding="utf-8")
                code_r, _ = clg.evaluate_customer_lab(manifest_path, reports)
                self.assertEqual(code_r, clg.EXIT_INCOMPLETE, f"Ratio {bad_ratio!r} must be INCOMPLETE")

            m_dup = {**manifest, "expected_personas": ["P1", "P1", "P2", "P3"]}
            manifest_path.write_text(json.dumps(m_dup), encoding="utf-8")
            code_dup, _ = clg.evaluate_customer_lab(manifest_path, reports)
            self.assertEqual(code_dup, clg.EXIT_INCOMPLETE)

            # 9. Unrounded threshold comparison: 2/3 (0.66666...) < 0.6667 MUST be BLOCKED, NOT READY (R3-F14)!
            m_3 = {**manifest, "expected_personas": ["P1", "P2", "P3"], "min_buy_now_ratio": 0.6667}
            manifest_path.write_text(json.dumps(m_3), encoding="utf-8")
            (reports / "P4.json").unlink()
            (reports / "P3.json").write_text(json.dumps(_make_report("P3", verdict="LEAN_BUY")), encoding="utf-8")
            code_round, res_round = clg.evaluate_customer_lab(manifest_path, reports)
            self.assertEqual(code_round, clg.EXIT_BLOCKED, res_round)

            # 10. Non-string unhashable verdict `[]` and huge integer score MUST return structured INCOMPLETE (no TypeError/OverflowError; Opus P3-4, R3-F19)!
            bad_types = _make_report("P3")
            bad_types["verdict"] = []
            bad_types["score_out_of_10"] = 10**400
            (reports / "P3.json").write_text(json.dumps(bad_types), encoding="utf-8")
            code_badt, res_badt = clg.evaluate_customer_lab(manifest_path, reports)
            self.assertEqual(code_badt, clg.EXIT_INCOMPLETE, res_badt)

    def test_v22_phase_a_lock_immutability_and_tamper_detection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            reports = root / "reports"
            locks = root / "phase_a_locks"
            reports.mkdir()
            locks.mkdir()
            manifest_path = root / "manifest.json"
            manifest = {
                "run_id": "run-lock-1",
                "artifact_sha256": "abcdef1234567",
                "expected_personas": ["P1", "P2"],
                "required_fix_ids": ["FIX-9"],
                "require_phase_a_lock": True,
                "min_buy_now_ratio": 0.75,
                "health": {"crashes": 0, "leaks": 0, "orphan_artifacts": 0},
            }
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            p1 = _make_report(
                "P1",
                run_id="run-lock-1",
                score=9.2,
                verdict="BUY_NOW",
                findings=[{"severity": "P2", "title": "Tiny tooltip typo", "details": "Minor", "screenshot": None}],
                fixes=[{"item": "FIX-9", "fixed": True, "notes": "verified", "screenshot": "f9.png"}],
            )
            p2 = _make_report("P2", run_id="run-lock-1", score=8.8, verdict="BUY_NOW")
            (reports / "P1.json").write_text(json.dumps(p1), encoding="utf-8")
            (reports / "P2.json").write_text(json.dumps(p2), encoding="utf-8")

            # Missing Phase A locks when require_phase_a_lock=True -> INCOMPLETE
            code_miss, res_miss = clg.evaluate_customer_lab(manifest_path, reports)
            self.assertEqual(code_miss, clg.EXIT_INCOMPLETE, res_miss)
            self.assertIn("missing required Phase A lock", " ".join(res_miss["incomplete_reasons"]))

            # Valid matching Phase A locks -> READY
            for pid, rep in (("P1", p1), ("P2", p2)):
                lock = {
                    "run_id": "run-lock-1",
                    "artifact_sha256": "abcdef1234567",
                    "persona_id": pid,
                    "score_out_of_10": rep["score_out_of_10"],
                    "verdict": rep["verdict"],
                    "customer_quote": rep["customer_quote"],
                    "phase_a_findings": [{"severity": f["severity"], "title": f["title"]} for f in rep["findings"]],
                }
                (locks / f"{pid}.json").write_text(json.dumps(lock), encoding="utf-8")
            code_ok, res_ok = clg.evaluate_customer_lab(manifest_path, reports)
            self.assertEqual(code_ok, clg.EXIT_READY, res_ok)
            self.assertEqual(res_ok["phase_a_locks_verified"], ["P1", "P2"])

            # Tamper with score_out_of_10 in Phase B -> INCOMPLETE
            p1_tampered = dict(p1)
            p1_tampered["score_out_of_10"] = 9.8
            (reports / "P1.json").write_text(json.dumps(p1_tampered), encoding="utf-8")
            code_tamp, res_tamp = clg.evaluate_customer_lab(manifest_path, reports)
            self.assertEqual(code_tamp, clg.EXIT_INCOMPLETE, res_tamp)
            self.assertIn("tampered with frozen Phase A score_out_of_10", " ".join(res_tamp["incomplete_reasons"]))

            # Drop a Phase A finding in Phase B -> INCOMPLETE
            p1_dropped = dict(p1)
            p1_dropped["findings"] = []
            (reports / "P1.json").write_text(json.dumps(p1_dropped), encoding="utf-8")
            code_drop, res_drop = clg.evaluate_customer_lab(manifest_path, reports)
            self.assertEqual(code_drop, clg.EXIT_INCOMPLETE, res_drop)
            self.assertIn("dropped or downgraded Phase A finding", " ".join(res_drop["incomplete_reasons"]))

    def test_v22_delta_council_fail_closed_and_allow_delta_separation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Base full run (b24): P1 had a P1 finding; P2, P3, P4 were clean BUY_NOW
            base_dir = root / "runs" / "base-full"
            base_reports = base_dir / "reports"
            base_reports.mkdir(parents=True)
            base_manifest = {
                "run_id": "base-full",
                "artifact_sha256": "aaaa1111111",
                "run_mode": "full",
                "expected_personas": ["P1", "P2", "P3", "P4"],
                "required_fix_ids": [],
                "min_buy_now_ratio": 0.75,
                "health": {"crashes": 0, "leaks": 0, "orphan_artifacts": 0},
            }
            (base_dir / "manifest.json").write_text(json.dumps(base_manifest), encoding="utf-8")
            (base_reports / "P1.json").write_text(
                json.dumps(
                    _make_report(
                        "P1",
                        run_id="base-full",
                        sha="aaaa1111111",
                        score=6.5,
                        verdict="WAIT_FOR_FIX",
                        findings=[{"severity": "P1", "title": "Theme glitch", "details": "Broken", "screenshot": "t.png"}],
                    )
                ),
                encoding="utf-8",
            )
            for pid in ("P2", "P3", "P4"):
                (base_reports / f"{pid}.json").write_text(
                    json.dumps(_make_report(pid, run_id="base-full", sha="aaaa1111111", score=9.0, verdict="BUY_NOW")),
                    encoding="utf-8",
                )

            # Delta run (b26): re-tests P1 (fixed) + P2 (canary), carries over P3 & P4
            delta_dir = root / "runs" / "delta-1"
            delta_reports = delta_dir / "reports"
            delta_reports.mkdir(parents=True)
            delta_manifest = {
                "run_id": "delta-1",
                "artifact_sha256": "bbbb2222222",
                "run_mode": "delta",
                "base_run": {
                    "run_id": "base-full",
                    "artifact_sha256": "aaaa1111111",
                    "manifest_path": "../base-full/manifest.json",
                    "reports_dir": "../base-full/reports",
                },
                "expected_personas": ["P1", "P2", "P3", "P4"],
                "interactive_personas": ["P1", "P2"],
                "regression_check_personas": ["P3", "P4"],
                "canary_personas": ["P2"],
                "regression_strategy": "canary_backed_carryover",
                "required_fix_ids": ["P1-THEME"],
                "min_buy_now_ratio": 0.75,
                "health": {"crashes": 0, "leaks": 0, "orphan_artifacts": 0},
            }
            (delta_dir / "manifest.json").write_text(json.dumps(delta_manifest), encoding="utf-8")
            (delta_reports / "P1.json").write_text(
                json.dumps(
                    _make_report(
                        "P1",
                        run_id="delta-1",
                        sha="bbbb2222222",
                        score=9.1,
                        verdict="BUY_NOW",
                        fixes=[{"item": "P1-THEME", "fixed": True, "notes": "clean", "screenshot": "ok.png"}],
                    )
                ),
                encoding="utf-8",
            )
            (delta_reports / "P2.json").write_text(
                json.dumps(_make_report("P2", run_id="delta-1", sha="bbbb2222222", score=9.0, verdict="BUY_NOW")),
                encoding="utf-8",
            )

            # 1. Default strict launch gate MUST refuse delta -> EXIT_BLOCKED (DELTA_NOT_LAUNCH_READY)
            code_strict, res_strict = clg.evaluate_customer_lab(delta_dir / "manifest.json", delta_reports)
            self.assertEqual(code_strict, clg.EXIT_BLOCKED, res_strict)
            self.assertEqual(res_strict["status"], "DELTA_NOT_LAUNCH_READY")
            self.assertFalse(res_strict["launch_grade"])

            # 2. Explicit --allow-delta -> EXIT_READY with status=DELTA_READY & launch_grade=False
            code_delta, res_delta = clg.evaluate_customer_lab(
                delta_dir / "manifest.json", delta_reports, allow_delta=True
            )
            self.assertEqual(code_delta, clg.EXIT_READY, res_delta)
            self.assertEqual(res_delta["status"], "DELTA_READY")
            self.assertFalse(res_delta["launch_grade"])
            self.assertEqual(res_delta["carried_over_personas"], ["P3", "P4"])
            self.assertEqual(res_delta["buy_now_count"], 4)

            # 3. Carrying over a persona that had P1 in base_run (P1 in regression_check_personas) -> INCOMPLETE!
            bad_carry = dict(delta_manifest)
            bad_carry["interactive_personas"] = ["P2", "P3"]
            bad_carry["regression_check_personas"] = ["P1", "P4"]
            bad_carry["canary_personas"] = ["P2"]
            (delta_dir / "manifest.json").write_text(json.dumps(bad_carry), encoding="utf-8")
            code_bad_carry, res_bad_carry = clg.evaluate_customer_lab(
                delta_dir / "manifest.json", delta_reports, allow_delta=True
            )
            self.assertEqual(code_bad_carry, clg.EXIT_INCOMPLETE, res_bad_carry)
            self.assertIn("had P0/P1 finding(s) in base_run", " ".join(res_bad_carry["incomplete_reasons"]))

            # 4. Restore valid delta manifest and try delta-on-delta chaining -> INCOMPLETE!
            (delta_dir / "manifest.json").write_text(json.dumps(delta_manifest), encoding="utf-8")
            delta2_dir = root / "runs" / "delta-2"
            (delta2_dir / "reports").mkdir(parents=True)
            delta2_manifest = {
                **delta_manifest,
                "run_id": "delta-2",
                "artifact_sha256": "cccc3333333",
                "base_run": {
                    "run_id": "delta-1",
                    "artifact_sha256": "bbbb2222222",
                    "manifest_path": "../delta-1/manifest.json",
                    "reports_dir": "../delta-1/reports",
                },
            }
            (delta2_dir / "manifest.json").write_text(json.dumps(delta2_manifest), encoding="utf-8")
            code_chain, res_chain = clg.evaluate_customer_lab(
                delta2_dir / "manifest.json", delta2_dir / "reports", allow_delta=True
            )
            self.assertEqual(code_chain, clg.EXIT_INCOMPLETE, res_chain)
            self.assertIn("Delta-on-delta chaining is forbidden", " ".join(res_chain["incomplete_reasons"]))

            # 5. smoke_visual_diff strategy requires valid non-escalated regression proofs!
            smoke_manifest = {**delta_manifest, "regression_strategy": "smoke_visual_diff"}
            (delta_dir / "manifest.json").write_text(json.dumps(smoke_manifest), encoding="utf-8")
            code_no_proof, res_no_proof = clg.evaluate_customer_lab(
                delta_dir / "manifest.json", delta_reports, allow_delta=True
            )
            self.assertEqual(code_no_proof, clg.EXIT_INCOMPLETE, res_no_proof)

            reg_dir = delta_dir / "regression"
            reg_dir.mkdir(exist_ok=True)
            for pid in ("P3", "P4"):
                (reg_dir / f"{pid}.json").write_text(
                    json.dumps(
                        {
                            "run_id": "delta-1",
                            "artifact_sha256": "bbbb2222222",
                            "base_run_id": "base-full",
                            "persona_id": pid,
                            "escalated": False,
                            "runtime_errors": 0,
                        }
                    ),
                    encoding="utf-8",
                )
            code_smoke_ok, res_smoke_ok = clg.evaluate_customer_lab(
                delta_dir / "manifest.json", delta_reports, allow_delta=True
            )
            self.assertEqual(code_smoke_ok, clg.EXIT_READY, res_smoke_ok)
            self.assertEqual(res_smoke_ok["status"], "DELTA_READY")


if __name__ == "__main__":
    unittest.main()
