#!/usr/bin/env python3
"""Deterministic Launch Readiness & Completeness Gate for `virtual-customer-lab` (v2.1).

Reconciles a Customer Lab run manifest against all submitted Persona JSON reports:
  - Enforces 100% unique expected persona roster coverage (missing/duplicate/unexpected -> INCOMPLETE).
  - Enforces full `persona-report.schema.json` contract (`additionalProperties: false`,
    strict types, non-empty required strings, strict bool `fixed` in `fix_verifications`).
  - Validates finite `min_buy_now_ratio` in `(0.0, 1.0]` (NaN/Inf/string/bool -> INCOMPLETE).
  - Verifies every report matches exact `run_id` and `artifact_sha256` (`len >= 7`).
  - Requires screenshot evidence (and file existence with `--require-screenshot-files`)
    for EVERY `P0`/`P1` finding AND every `required_fix_ids` verification.
  - Treats any `prd_checks[].status == "BUG"` with zero corresponding bug findings
    (`P0`/`P1`/`P2`) as a launch blocker (`BLOCKED`).
  - Checks post-lab health audit (`crashes == 0`, `leaks == 0`, `orphan_artifacts == 0`).

Exit codes:
  0 -> READY (all completeness, evidence, health, and BUY_NOW launch criteria met)
  1 -> BLOCKED (evidence complete, but P0/P1/fix/health/BUY_NOW/unlogged-BUG blockers remain)
  2 -> INCOMPLETE (missing persona reports, stale run_id/artifact_sha256, or malformed evidence)

Python 3.9+ stdlib only (zero external dependencies).
"""

from __future__ import annotations

import argparse
from fractions import Fraction
import json
import math
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

EXIT_READY = 0
EXIT_BLOCKED = 1
EXIT_INCOMPLETE = 2

VALID_VERDICTS = frozenset({"BUY_NOW", "LEAN_BUY", "WAIT_FOR_FIX", "WONT_BUY"})
VALID_PRD_STATUS = frozenset({"PASS", "UX_FRICTION", "BUG"})
VALID_SEVERITIES = frozenset({"P0", "P1", "P2", "IDEA"})

REPORT_REQUIRED_KEYS = frozenset(
    {
        "run_id",
        "artifact_sha256",
        "persona_id",
        "persona_name",
        "score_out_of_10",
        "verdict",
        "prd_checks",
        "fix_verifications",
        "findings",
        "aha_moments",
        "customer_quote",
    }
)
PRD_CHECK_KEYS = frozenset({"prd_id", "status", "notes", "screenshot"})
FIX_VERIF_KEYS = frozenset({"item", "fixed", "notes", "screenshot"})
FINDING_KEYS = frozenset({"severity", "title", "details", "screenshot"})


def _is_nonempty_str(val: Any) -> bool:
    return isinstance(val, str) and bool(val.strip())


def _is_optional_str(val: Any) -> bool:
    return val is None or isinstance(val, str)


def _safe_finite_number(val: Any) -> Optional[float]:
    if not isinstance(val, (int, float)) or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except OverflowError:
        return None
    return f if math.isfinite(f) else None


def _screenshot_exists(reports_dir: Path, shot: str) -> bool:
    return (reports_dir / shot).is_file() or Path(shot).is_file()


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

    run_id = str(manifest.get("run_id") or "").strip() if isinstance(manifest.get("run_id"), str) else ""
    artifact_sha = str(manifest.get("artifact_sha256") or "").strip() if isinstance(manifest.get("artifact_sha256"), str) else ""

    raw_expected = manifest.get("expected_personas")
    expected_personas: List[str] = []
    if not isinstance(raw_expected, list) or not raw_expected:
        incomplete_reasons.append("Manifest must list non-empty 'expected_personas' array")
    else:
        seen_exp: Set[str] = set()
        for idx, item in enumerate(raw_expected):
            if not _is_nonempty_str(item):
                incomplete_reasons.append(f"Manifest expected_personas[{idx}] must be a non-empty string")
                continue
            p = item.strip()
            if p in seen_exp:
                incomplete_reasons.append(f"Manifest expected_personas contains duplicate persona_id '{p}'")
                continue
            seen_exp.add(p)
            expected_personas.append(p)

    raw_fixes = manifest.get("required_fix_ids", [])
    required_fixes: List[str] = []
    if not isinstance(raw_fixes, list):
        incomplete_reasons.append("Manifest 'required_fix_ids' must be an array of strings")
    else:
        seen_rfix: Set[str] = set()
        for idx, item in enumerate(raw_fixes):
            if not _is_nonempty_str(item):
                incomplete_reasons.append(f"Manifest required_fix_ids[{idx}] must be a non-empty string")
                continue
            f = item.strip()
            if f in seen_rfix:
                incomplete_reasons.append(f"Manifest required_fix_ids contains duplicate entry '{f}'")
                continue
            seen_rfix.add(f)
            required_fixes.append(f)

    raw_ratio = manifest.get("min_buy_now_ratio", 0.75)
    min_buy_now_ratio = 0.75
    min_buy_now_frac = Fraction(3, 4)
    parsed_ratio = _safe_finite_number(raw_ratio)
    if parsed_ratio is None or not (0.0 < parsed_ratio <= 1.0):
        incomplete_reasons.append(
            f"Manifest 'min_buy_now_ratio' must be a finite number in (0, 1], got {raw_ratio!r}"
        )
    else:
        min_buy_now_ratio = parsed_ratio
        min_buy_now_frac = Fraction(str(raw_ratio))

    if not run_id:
        incomplete_reasons.append("Manifest missing non-empty 'run_id'")
    if len(artifact_sha) < 7:
        incomplete_reasons.append("Manifest missing valid 'artifact_sha256' (min length 7)")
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
    fix_screenshots: Dict[str, List[Tuple[str, Optional[str]]]] = {}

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

        missing_top = sorted(REPORT_REQUIRED_KEYS - set(rep.keys()))
        extra_top = sorted(set(rep.keys()) - REPORT_REQUIRED_KEYS)
        if missing_top:
            incomplete_reasons.append(f"Report {rf.name} missing required field(s): {missing_top}")
            continue
        if extra_top:
            incomplete_reasons.append(f"Report {rf.name} has unknown extra field(s): {extra_top}")

        pid = rep["persona_id"].strip() if _is_nonempty_str(rep["persona_id"]) else ""
        if not pid:
            incomplete_reasons.append(f"Report {rf.name} invalid 'persona_id'")
            continue
        if pid in seen_personas:
            incomplete_reasons.append(f"Duplicate report for persona_id '{pid}'")
            continue
        seen_personas.add(pid)

        if not _is_nonempty_str(rep["persona_name"]):
            incomplete_reasons.append(f"Persona '{pid}' missing non-empty 'persona_name'")
        if not _is_nonempty_str(rep["customer_quote"]):
            incomplete_reasons.append(f"Persona '{pid}' missing non-empty 'customer_quote'")
        aha = rep["aha_moments"]
        if not isinstance(aha, list) or not all(isinstance(x, str) for x in aha):
            incomplete_reasons.append(f"Persona '{pid}' 'aha_moments' must be an array of strings")

        if rep["run_id"] != run_id:
            incomplete_reasons.append(f"Persona '{pid}' stale run_id={rep['run_id']!r} != {run_id!r}")
        if rep["artifact_sha256"] != artifact_sha:
            incomplete_reasons.append(
                f"Persona '{pid}' stale artifact_sha256={rep['artifact_sha256']!r} != {artifact_sha!r}"
            )

        score_raw = rep["score_out_of_10"]
        score_val = _safe_finite_number(score_raw)
        if score_val is None or not (0.0 <= score_val <= 10.0):
            incomplete_reasons.append(f"Persona '{pid}' invalid score_out_of_10={score_raw!r}")
        else:
            scores.append(score_val)

        verdict = rep["verdict"]
        if not isinstance(verdict, str) or verdict not in VALID_VERDICTS:
            incomplete_reasons.append(f"Persona '{pid}' invalid verdict={verdict!r} (allowed: {sorted(VALID_VERDICTS)})")
        else:
            verdict_counts[verdict] += 1
            if verdict == "BUY_NOW":
                buy_now_count += 1

        prd_checks = rep["prd_checks"]
        prd_bug_count = 0
        if not isinstance(prd_checks, list) or not prd_checks:
            incomplete_reasons.append(f"Persona '{pid}' has empty prd_checks")
        else:
            for idx, chk in enumerate(prd_checks):
                if not isinstance(chk, dict):
                    incomplete_reasons.append(f"Persona '{pid}' prd_checks[{idx}] must be an object")
                    continue
                m_c = sorted(PRD_CHECK_KEYS - set(chk.keys()))
                e_c = sorted(set(chk.keys()) - PRD_CHECK_KEYS)
                if m_c or e_c:
                    incomplete_reasons.append(
                        f"Persona '{pid}' prd_checks[{idx}] schema mismatch (missing={m_c}, extra={e_c})"
                    )
                    continue
                if not _is_nonempty_str(chk["prd_id"]):
                    incomplete_reasons.append(f"Persona '{pid}' prd_checks[{idx}] missing non-empty 'prd_id'")
                if not isinstance(chk["status"], str) or chk["status"] not in VALID_PRD_STATUS:
                    incomplete_reasons.append(f"Persona '{pid}' prd_checks[{idx}] invalid status={chk['status']!r}")
                elif chk["status"] == "BUG":
                    prd_bug_count += 1
                if not _is_nonempty_str(chk["notes"]):
                    incomplete_reasons.append(f"Persona '{pid}' prd_checks[{idx}] missing non-empty 'notes'")
                if not _is_optional_str(chk["screenshot"]):
                    incomplete_reasons.append(f"Persona '{pid}' prd_checks[{idx}] screenshot must be string or null")

        fix_verifs = rep["fix_verifications"]
        if not isinstance(fix_verifs, list):
            incomplete_reasons.append(f"Persona '{pid}' 'fix_verifications' must be an array")
        else:
            for idx, fv in enumerate(fix_verifs):
                if not isinstance(fv, dict):
                    incomplete_reasons.append(f"Persona '{pid}' fix_verifications[{idx}] must be an object")
                    continue
                m_f = sorted(FIX_VERIF_KEYS - set(fv.keys()))
                e_f = sorted(set(fv.keys()) - FIX_VERIF_KEYS)
                if m_f or e_f:
                    incomplete_reasons.append(
                        f"Persona '{pid}' fix_verifications[{idx}] schema mismatch (missing={m_f}, extra={e_f})"
                    )
                    continue
                if not _is_nonempty_str(fv["item"]):
                    incomplete_reasons.append(f"Persona '{pid}' fix_verifications[{idx}] missing non-empty 'item'")
                    continue
                if not isinstance(fv["fixed"], bool):
                    incomplete_reasons.append(
                        f"Persona '{pid}' fix_verifications[{idx}] 'fixed' must be boolean, got {fv['fixed']!r}"
                    )
                    continue
                if not _is_nonempty_str(fv["notes"]):
                    incomplete_reasons.append(f"Persona '{pid}' fix_verifications[{idx}] missing non-empty 'notes'")
                if not _is_optional_str(fv["screenshot"]):
                    incomplete_reasons.append(f"Persona '{pid}' fix_verifications[{idx}] screenshot must be string or null")
                item_id = fv["item"].strip()
                fix_results[item_id] = fix_results.get(item_id, True) and fv["fixed"]
                fix_screenshots.setdefault(item_id, []).append((pid, fv["screenshot"]))

        findings = rep["findings"]
        persona_bug_findings = 0
        if not isinstance(findings, list):
            incomplete_reasons.append(f"Persona '{pid}' missing findings array")
            continue
        for idx, f in enumerate(findings):
            if not isinstance(f, dict):
                incomplete_reasons.append(f"Persona '{pid}' findings[{idx}] must be an object")
                continue
            m_g = sorted(FINDING_KEYS - set(f.keys()))
            e_g = sorted(set(f.keys()) - FINDING_KEYS)
            if m_g or e_g:
                incomplete_reasons.append(
                    f"Persona '{pid}' findings[{idx}] schema mismatch (missing={m_g}, extra={e_g})"
                )
                continue
            sev = f["severity"]
            if not isinstance(sev, str) or sev not in VALID_SEVERITIES:
                incomplete_reasons.append(f"Persona '{pid}' findings[{idx}] invalid severity={sev!r}")
                continue
            if not _is_nonempty_str(f["title"]):
                incomplete_reasons.append(f"Persona '{pid}' findings[{idx}] missing non-empty 'title'")
            if not _is_nonempty_str(f["details"]):
                incomplete_reasons.append(f"Persona '{pid}' findings[{idx}] missing non-empty 'details'")
            shot = f["screenshot"]
            if not _is_optional_str(shot):
                incomplete_reasons.append(f"Persona '{pid}' findings[{idx}] screenshot must be string or null")
                continue
            if sev in ("P0", "P1"):
                persona_bug_findings += 1
                if not _is_nonempty_str(shot):
                    incomplete_reasons.append(
                        f"Persona '{pid}' {sev} finding '{f['title']}' missing required screenshot evidence"
                    )
                elif require_screenshot_files and not _screenshot_exists(reports_dir, shot.strip()):
                    incomplete_reasons.append(f"Persona '{pid}' {sev} screenshot file missing: {shot}")
                entry = {"persona_id": pid, "severity": sev, "title": f["title"], "screenshot": shot}
                if sev == "P0":
                    p0_findings.append(entry)
                else:
                    p1_findings.append(entry)
            elif sev == "P2":
                persona_bug_findings += 1
                p2_count += 1
            elif sev == "IDEA":
                idea_count += 1

        if prd_bug_count > 0 and persona_bug_findings == 0:
            blocker_reasons.append(
                f"Persona '{pid}' marked {prd_bug_count} prd_checks as BUG without recording any P0/P1/P2 finding"
            )

    # Roster completeness checks
    expected_set = set(expected_personas)
    missing_personas = sorted(expected_set - seen_personas)
    unexpected_personas = sorted(seen_personas - expected_set)
    if missing_personas:
        incomplete_reasons.append(f"Missing persona report(s): {missing_personas}")
    if unexpected_personas:
        incomplete_reasons.append(f"Unexpected persona report(s): {unexpected_personas}")

    # Prior fix verification completeness + evidence check
    for rfix in required_fixes:
        if rfix not in fix_results:
            incomplete_reasons.append(f"Required prior fix not verified in any report: '{rfix}'")
        else:
            ev_list = fix_screenshots.get(rfix, [])
            for ev_pid, ev_shot in ev_list:
                if not _is_nonempty_str(ev_shot):
                    incomplete_reasons.append(
                        f"Required prior fix '{rfix}' verified by '{ev_pid}' missing required screenshot evidence"
                    )
                elif require_screenshot_files and not _screenshot_exists(reports_dir, ev_shot.strip()):
                    incomplete_reasons.append(
                        f"Required prior fix '{rfix}' screenshot file missing for '{ev_pid}': {ev_shot}"
                    )
            if not fix_results[rfix]:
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
    buy_now_ratio_display = round(buy_now_count / total_expected, 4) if total_expected else 0.0
    if not incomplete_reasons and total_expected and Fraction(buy_now_count, total_expected) < min_buy_now_frac:
        blocker_reasons.append(
            f"BUY_NOW ratio {buy_now_count}/{total_expected} ({buy_now_count / total_expected:.2%}) below threshold {min_buy_now_ratio:.2%}"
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
        "buy_now_ratio": buy_now_ratio_display,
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
    parser.add_argument("--require-screenshot-files", action="store_true", help="Verify P0/P1 & required-fix screenshot files exist on disk")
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
