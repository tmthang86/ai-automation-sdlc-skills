#!/usr/bin/env python3
"""Deterministic Launch Readiness & Completeness Gate for `virtual-customer-lab` (v2).

Reconciles a Customer Lab run manifest against all submitted Persona JSON reports:
  - Enforces 100% expected persona roster coverage (missing/duplicate/unexpected -> INCOMPLETE).
  - Verifies every report matches exact `run_id` and `artifact_sha256`.
  - Validates verdicts (`BUY_NOW`, `LEAN_BUY`, `WAIT_FOR_FIX`, `WONT_BUY`), scores
    (`0..10`), non-empty `prd_checks`, and mandatory screenshot proof for every `P0`/`P1`.
  - Verifies every `required_fix_ids` item was verified `fixed: true`.
  - Checks post-lab health audit (`crashes == 0`, `leaks == 0`, `orphan_artifacts == 0`).

Exit codes:
  0 -> READY (all completeness, evidence, health, and BUY_NOW launch criteria met)
  1 -> BLOCKED (evidence complete, but P0/P1/fix/health/BUY_NOW blockers remain)
  2 -> INCOMPLETE (missing persona reports, stale run_id/artifact_sha256, or malformed evidence)

Python 3.9+ stdlib only (zero external dependencies).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

EXIT_READY = 0
EXIT_BLOCKED = 1
EXIT_INCOMPLETE = 2

VALID_VERDICTS = frozenset({"BUY_NOW", "LEAN_BUY", "WAIT_FOR_FIX", "WONT_BUY"})
VALID_PRD_STATUS = frozenset({"PASS", "UX_FRICTION", "BUG"})
VALID_SEVERITIES = frozenset({"P0", "P1", "P2", "IDEA"})


def evaluate_customer_lab(
    manifest_path: Path,
    reports_dir: Path,
    *,
    require_screenshot_files: bool = False,
) -> Tuple[int, Dict[str, Any]]:
    incomplete_reasons: List[str] = []
    blocker_reasons: List[str] = []

    if not manifest_path.is_file():
        return EXIT_INCOMPLETE, {"status": "INCOMPLETE", "incomplete_reasons": [f"Lab manifest missing: {manifest_path}"]}
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return EXIT_INCOMPLETE, {"status": "INCOMPLETE", "incomplete_reasons": [f"Manifest unreadable JSON: {exc}"]}

    if not isinstance(manifest, dict):
        return EXIT_INCOMPLETE, {"status": "INCOMPLETE", "incomplete_reasons": ["Manifest must be a JSON object"]}

    run_id = str(manifest.get("run_id") or "").strip()
    artifact_sha = str(manifest.get("artifact_sha256") or "").strip()
    expected_personas = [str(p).strip() for p in (manifest.get("expected_personas") or []) if str(p).strip()]
    required_fixes = [str(f).strip() for f in (manifest.get("required_fix_ids") or []) if str(f).strip()]
    min_buy_now_ratio = float(manifest.get("min_buy_now_ratio", 0.75))

    if not run_id:
        incomplete_reasons.append("Manifest missing 'run_id'")
    if not artifact_sha:
        incomplete_reasons.append("Manifest missing 'artifact_sha256'")
    if not expected_personas:
        incomplete_reasons.append("Manifest must list non-empty 'expected_personas'")
    if not reports_dir.is_dir():
        incomplete_reasons.append(f"Reports directory missing: {reports_dir}")

    if incomplete_reasons:
        return EXIT_INCOMPLETE, {"status": "INCOMPLETE", "incomplete_reasons": incomplete_reasons, "blocker_reasons": []}

    seen_personas: Set[str] = set()
    scores: List[float] = []
    buy_now_count = 0
    verdict_counts: Dict[str, int] = {v: 0 for v in sorted(VALID_VERDICTS)}
    p0_findings: List[Dict[str, Any]] = []
    p1_findings: List[Dict[str, Any]] = []
    p2_count = 0
    idea_count = 0
    fix_results: Dict[str, bool] = {}

    report_files = sorted(reports_dir.glob("*.json"))
    for rf in report_files:
        try:
            rep = json.loads(rf.read_text(encoding="utf-8"))
        except Exception as exc:
            incomplete_reasons.append(f"Report {rf.name} unreadable JSON: {exc}")
            continue
        if not isinstance(rep, dict):
            incomplete_reasons.append(f"Report {rf.name} must be a JSON object")
            continue

        pid = str(rep.get("persona_id") or "").strip()
        if not pid:
            incomplete_reasons.append(f"Report {rf.name} missing 'persona_id'")
            continue
        if pid in seen_personas:
            incomplete_reasons.append(f"Duplicate report for persona_id '{pid}'")
            continue
        seen_personas.add(pid)

        if str(rep.get("run_id") or "") != run_id:
            incomplete_reasons.append(f"Persona '{pid}' stale run_id={rep.get('run_id')!r} != {run_id!r}")
        if str(rep.get("artifact_sha256") or "") != artifact_sha:
            incomplete_reasons.append(
                f"Persona '{pid}' stale artifact_sha256={rep.get('artifact_sha256')!r} != {artifact_sha!r}"
            )

        score = rep.get("score_out_of_10")
        if not isinstance(score, (int, float)) or isinstance(score, bool) or not (0.0 <= float(score) <= 10.0):
            incomplete_reasons.append(f"Persona '{pid}' invalid score_out_of_10={score!r}")
        else:
            scores.append(float(score))

        verdict = rep.get("verdict")
        if verdict not in VALID_VERDICTS:
            incomplete_reasons.append(f"Persona '{pid}' invalid verdict={verdict!r} (allowed: {sorted(VALID_VERDICTS)})")
        else:
            verdict_counts[verdict] += 1
            if verdict == "BUY_NOW":
                buy_now_count += 1

        prd_checks = rep.get("prd_checks")
        if not isinstance(prd_checks, list) or not prd_checks:
            incomplete_reasons.append(f"Persona '{pid}' has empty prd_checks")
        else:
            for idx, chk in enumerate(prd_checks):
                if not isinstance(chk, dict) or chk.get("status") not in VALID_PRD_STATUS:
                    incomplete_reasons.append(f"Persona '{pid}' prd_checks[{idx}] invalid status")

        for fv in rep.get("fix_verifications") or []:
            if isinstance(fv, dict) and isinstance(fv.get("item"), str) and isinstance(fv.get("fixed"), bool):
                item_id = fv["item"].strip()
                # If multiple personas check the same fix, ALL must report fixed=True.
                fix_results[item_id] = fix_results.get(item_id, True) and fv["fixed"]

        findings = rep.get("findings")
        if not isinstance(findings, list):
            incomplete_reasons.append(f"Persona '{pid}' missing findings array")
            continue
        for idx, f in enumerate(findings):
            if not isinstance(f, dict):
                incomplete_reasons.append(f"Persona '{pid}' findings[{idx}] must be an object")
                continue
            sev = f.get("severity")
            if sev not in VALID_SEVERITIES:
                incomplete_reasons.append(f"Persona '{pid}' findings[{idx}] invalid severity={sev!r}")
                continue
            shot = f.get("screenshot")
            if sev in ("P0", "P1"):
                if not isinstance(shot, str) or not shot.strip():
                    incomplete_reasons.append(f"Persona '{pid}' {sev} finding '{f.get('title')}' missing required screenshot evidence")
                elif require_screenshot_files and not (reports_dir / shot).is_file() and not Path(shot).is_file():
                    incomplete_reasons.append(f"Persona '{pid}' {sev} screenshot file missing: {shot}")
                entry = {"persona_id": pid, "severity": sev, "title": f.get("title", ""), "screenshot": shot}
                if sev == "P0":
                    p0_findings.append(entry)
                else:
                    p1_findings.append(entry)
            elif sev == "P2":
                p2_count += 1
            elif sev == "IDEA":
                idea_count += 1

    # Roster completeness checks
    expected_set = set(expected_personas)
    missing_personas = sorted(expected_set - seen_personas)
    unexpected_personas = sorted(seen_personas - expected_set)
    if missing_personas:
        incomplete_reasons.append(f"Missing persona report(s): {missing_personas}")
    if unexpected_personas:
        incomplete_reasons.append(f"Unexpected persona report(s): {unexpected_personas}")

    # Prior fix verification completeness
    for rfix in required_fixes:
        if rfix not in fix_results:
            incomplete_reasons.append(f"Required prior fix not verified in any report: '{rfix}'")
        elif not fix_results[rfix]:
            blocker_reasons.append(f"Required prior fix FAILED verification: '{rfix}'")

    # Post-lab health audit check
    health = manifest.get("health")
    if not isinstance(health, dict):
        incomplete_reasons.append("Manifest missing post-lab 'health' object ({crashes, leaks, orphan_artifacts})")
    else:
        for hkey in ("crashes", "leaks", "orphan_artifacts"):
            val = health.get(hkey)
            if not isinstance(val, int) or isinstance(val, bool) or val < 0:
                incomplete_reasons.append(f"Health field '{hkey}' must be a non-negative integer")
            elif val > 0:
                blocker_reasons.append(f"Health audit failed: {hkey}={val} (must be 0)")

    # Launch blocker checks
    if p0_findings:
        blocker_reasons.append(f"{len(p0_findings)} P0 blocker finding(s)")
    if p1_findings:
        blocker_reasons.append(f"{len(p1_findings)} P1 high finding(s)")

    total_expected = len(expected_personas)
    buy_now_ratio = round(buy_now_count / total_expected, 4) if total_expected else 0.0
    if not incomplete_reasons and buy_now_ratio < min_buy_now_ratio:
        blocker_reasons.append(
            f"BUY_NOW ratio {buy_now_count}/{total_expected} ({buy_now_ratio:.0%}) below threshold {min_buy_now_ratio:.0%}"
        )

    avg_score = round(sum(scores) / len(scores), 2) if scores else 0.0

    if incomplete_reasons:
        status = "INCOMPLETE"
        code = EXIT_INCOMPLETE
    elif blocker_reasons:
        status = "BLOCKED"
        code = EXIT_BLOCKED
    else:
        status = "READY"
        code = EXIT_READY

    return code, {
        "status": status,
        "run_id": run_id,
        "artifact_sha256": artifact_sha,
        "personas_expected": total_expected,
        "personas_received": len(seen_personas),
        "avg_score": avg_score,
        "buy_now_count": buy_now_count,
        "buy_now_ratio": buy_now_ratio,
        "min_buy_now_ratio": min_buy_now_ratio,
        "verdict_counts": verdict_counts,
        "p0_count": len(p0_findings),
        "p1_count": len(p1_findings),
        "p2_count": p2_count,
        "idea_count": idea_count,
        "p0_findings": p0_findings,
        "p1_findings": p1_findings,
        "incomplete_reasons": incomplete_reasons,
        "blocker_reasons": blocker_reasons,
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Deterministic Launch Readiness gate for Virtual Customer Lab")
    parser.add_argument("--manifest", required=True, type=Path, help="Lab run manifest JSON")
    parser.add_argument("--reports-dir", required=True, type=Path, help="Directory of Persona report JSONs")
    parser.add_argument("--require-screenshot-files", action="store_true", help="Verify P0/P1 screenshot files exist on disk")
    args = parser.parse_args(argv)

    code, payload = evaluate_customer_lab(
        args.manifest,
        args.reports_dir,
        require_screenshot_files=args.require_screenshot_files,
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
