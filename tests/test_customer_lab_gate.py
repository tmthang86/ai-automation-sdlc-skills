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


if __name__ == "__main__":
    unittest.main()
