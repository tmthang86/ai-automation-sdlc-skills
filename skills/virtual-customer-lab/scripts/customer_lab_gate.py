#!/usr/bin/env python3
"""Deterministic Launch Readiness & Completeness Gate for `virtual-customer-lab` (v2.2).

Reconciles a Customer Lab run manifest against all submitted Persona JSON reports:
  - Enforces 100% unique expected persona roster coverage (missing/duplicate/unexpected -> INCOMPLETE).
  - Enforces full `persona-report.schema.json` contract (`additionalProperties: false`,
    strict types, non-empty required strings, strict bool `fixed` in `fix_verifications`).
  - Validates finite `min_buy_now_ratio` in `(0.0, 1.0]` (NaN/Inf/string/bool -> INCOMPLETE).
  - Verifies every report matches exact `run_id` and `artifact_sha256` (`len >= 7`).
  - Requires screenshot evidence (and file existence with `--require-screenshot-files`)
    for EVERY `P0`/`P1` finding AND every `required_fix_ids` verification.
  - Enforces True 2-Phase Blindness immutability when Phase A locks exist or
    `require_phase_a_lock` / `--require-phase-a-lock` is enabled (verifies Phase B
    never tampered with frozen `score_out_of_10`, `verdict`, `customer_quote`, or
    dropped Phase A findings).
  - Supports explicit `run_mode` (`"full"` default, or `"delta"` anchored strictly
    to a verified `"full"` `base_run` — forbids delta-on-delta chaining, forbids
    carrying over any persona that had P0/P1/BUG in `base_run`, validates either
    0-token visual-diff regression proofs or interactive canary coverage, and NEVER
    masquerades as full launch `READY`: returns `DELTA_READY` exit `0` ONLY when
    `--allow-delta` is explicitly passed).
  - Treats any `prd_checks[].status == "BUG"` with zero corresponding bug findings
    (`P0`/`P1`/`P2`) as a launch blocker (`BLOCKED`).
  - Checks post-lab health audit (`crashes == 0`, `leaks == 0`, `orphan_artifacts == 0`).

Exit codes:
  0 -> READY (full launch readiness) OR DELTA_READY (only with `--allow-delta`)
  1 -> BLOCKED (evidence complete, but P0/P1/fix/health/BUY_NOW/unlogged-BUG/delta-launch-guard blockers remain)
  2 -> INCOMPLETE (missing persona reports, stale run_id/artifact_sha256, tampered Phase A lock, or malformed evidence)

Python 3.9+ stdlib only (zero external dependencies; 100% vendor/stack-agnostic).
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
VALID_RUN_MODES = frozenset({"full", "delta"})
VALID_REGRESSION_STRATEGIES = frozenset({"canary_backed_carryover", "smoke_visual_diff"})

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
    return (reports_dir / shot).is_file() or (reports_dir.parent / shot).is_file() or Path(shot).is_file()


def _resolve_relative_path(base_dir: Path, raw: str) -> Path:
    p = Path(raw)
    return p if p.is_absolute() else (base_dir / p).resolve()


def _parse_unique_str_list(
    raw: Any,
    field_name: str,
    incomplete_reasons: List[str],
    *,
    allow_empty: bool = False,
) -> List[str]:
    out: List[str] = []
    if not isinstance(raw, list) or (not allow_empty and not raw):
        if allow_empty:
            incomplete_reasons.append(f"Manifest '{field_name}' must be an array of strings")
        else:
            incomplete_reasons.append(f"Manifest must list non-empty '{field_name}' array")
        return out
    seen: Set[str] = set()
    for idx, item in enumerate(raw):
        if not _is_nonempty_str(item):
            incomplete_reasons.append(f"Manifest {field_name}[{idx}] must be a non-empty string")
            continue
        val = item.strip()
        if val in seen:
            incomplete_reasons.append(f"Manifest {field_name} contains duplicate entry '{val}'")
            continue
        seen.add(val)
        out.append(val)
    return out


def _validate_phase_a_lock(
    lock_path: Path,
    rep: Dict[str, Any],
    *,
    pid: str,
    run_id: str,
    artifact_sha: str,
    incomplete_reasons: List[str],
) -> bool:
    """Verify frozen Phase A score, verdict, quote, and findings were not altered in Phase B."""
    if not lock_path.is_file():
        incomplete_reasons.append(f"Persona '{pid}' missing required Phase A lock file: {lock_path}")
        return False
    try:
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
    except Exception as exc:
        incomplete_reasons.append(f"Persona '{pid}' Phase A lock unreadable JSON ({lock_path}): {exc}")
        return False
    if not isinstance(lock, dict):
        incomplete_reasons.append(f"Persona '{pid}' Phase A lock must be a JSON object")
        return False

    ok = True
    if lock.get("run_id") != run_id:
        incomplete_reasons.append(f"Persona '{pid}' Phase A lock run_id={lock.get('run_id')!r} != {run_id!r}")
        ok = False
    if lock.get("artifact_sha256") != artifact_sha:
        incomplete_reasons.append(
            f"Persona '{pid}' Phase A lock artifact_sha256={lock.get('artifact_sha256')!r} != {artifact_sha!r}"
        )
        ok = False
    if lock.get("persona_id") != pid:
        incomplete_reasons.append(f"Persona '{pid}' Phase A lock persona_id={lock.get('persona_id')!r} != {pid!r}")
        ok = False

    lock_score = _safe_finite_number(lock.get("score_out_of_10"))
    rep_score = _safe_finite_number(rep.get("score_out_of_10"))
    if lock_score is None or rep_score is None or lock_score != rep_score:
        incomplete_reasons.append(
            f"Persona '{pid}' Phase B tampered with frozen Phase A score_out_of_10 "
            f"(locked={lock.get('score_out_of_10')!r}, final={rep.get('score_out_of_10')!r})"
        )
        ok = False

    if lock.get("verdict") != rep.get("verdict"):
        incomplete_reasons.append(
            f"Persona '{pid}' Phase B tampered with frozen Phase A verdict "
            f"(locked={lock.get('verdict')!r}, final={rep.get('verdict')!r})"
        )
        ok = False

    if lock.get("customer_quote") != rep.get("customer_quote"):
        incomplete_reasons.append(
            f"Persona '{pid}' Phase B tampered with frozen Phase A customer_quote"
        )
        ok = False

    locked_findings = lock.get("phase_a_findings")
    if locked_findings is not None:
        if not isinstance(locked_findings, list):
            incomplete_reasons.append(f"Persona '{pid}' Phase A lock 'phase_a_findings' must be an array")
            ok = False
        else:
            final_pairs = {
                (f.get("severity"), f.get("title"))
                for f in (rep.get("findings") or [])
                if isinstance(f, dict)
            }
            for idx, lf in enumerate(locked_findings):
                if not isinstance(lf, dict):
                    incomplete_reasons.append(f"Persona '{pid}' Phase A lock phase_a_findings[{idx}] must be an object")
                    ok = False
                    continue
                pair = (lf.get("severity"), lf.get("title"))
                if pair not in final_pairs:
                    incomplete_reasons.append(
                        f"Persona '{pid}' Phase B dropped or downgraded Phase A finding {pair!r}"
                    )
                    ok = False
    return ok


def _validate_single_report(
    rf: Path,
    *,
    run_id: str,
    artifact_sha: str,
    reports_dir: Path,
    require_screenshot_files: bool,
    seen_personas: Set[str],
    incomplete_reasons: List[str],
    blocker_reasons: List[str],
) -> Optional[Dict[str, Any]]:
    try:
        rep = json.loads(rf.read_text(encoding="utf-8"))
    except Exception as exc:
        incomplete_reasons.append(f"Report {rf.name} unreadable JSON: {exc}")
        return None
    if not isinstance(rep, dict):
        incomplete_reasons.append(f"Report {rf.name} must be a JSON object")
        return None

    missing_top = sorted(REPORT_REQUIRED_KEYS - set(rep.keys()))
    extra_top = sorted(set(rep.keys()) - REPORT_REQUIRED_KEYS)
    if missing_top:
        incomplete_reasons.append(f"Report {rf.name} missing required field(s): {missing_top}")
        return None
    if extra_top:
        incomplete_reasons.append(f"Report {rf.name} has unknown extra field(s): {extra_top}")

    pid = rep["persona_id"].strip() if _is_nonempty_str(rep["persona_id"]) else ""
    if not pid:
        incomplete_reasons.append(f"Report {rf.name} invalid 'persona_id'")
        return None
    if pid in seen_personas:
        incomplete_reasons.append(f"Duplicate report for persona_id '{pid}'")
        return None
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

    verdict = rep["verdict"]
    verdict_ok = isinstance(verdict, str) and verdict in VALID_VERDICTS
    if not verdict_ok:
        incomplete_reasons.append(f"Persona '{pid}' invalid verdict={verdict!r} (allowed: {sorted(VALID_VERDICTS)})")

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

    fix_entries: List[Tuple[str, bool, Optional[str]]] = []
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
            fix_entries.append((fv["item"].strip(), fv["fixed"], fv["screenshot"]))

    p0_list: List[Dict[str, Any]] = []
    p1_list: List[Dict[str, Any]] = []
    p2_count = 0
    idea_count = 0
    persona_bug_findings = 0

    findings = rep["findings"]
    if not isinstance(findings, list):
        incomplete_reasons.append(f"Persona '{pid}' missing findings array")
    else:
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
                    p0_list.append(entry)
                else:
                    p1_list.append(entry)
            elif sev == "P2":
                persona_bug_findings += 1
                p2_count += 1
            elif sev == "IDEA":
                idea_count += 1

    unlogged_bug = prd_bug_count > 0 and persona_bug_findings == 0
    if unlogged_bug:
        blocker_reasons.append(
            f"Persona '{pid}' marked {prd_bug_count} prd_checks as BUG without recording any P0/P1/P2 finding"
        )

    return {
        "persona_id": pid,
        "raw": rep,
        "score": score_val,
        "verdict": verdict if verdict_ok else None,
        "p0_findings": p0_list,
        "p1_findings": p1_list,
        "p2_count": p2_count,
        "idea_count": idea_count,
        "fix_entries": fix_entries,
        "unlogged_bug": unlogged_bug,
    }


def _validate_regression_proof(
    proof_path: Path,
    *,
    pid: str,
    run_id: str,
    artifact_sha: str,
    base_run_id: str,
    incomplete_reasons: List[str],
    blocker_reasons: List[str],
) -> None:
    if not proof_path.is_file():
        incomplete_reasons.append(f"Persona '{pid}' missing 0-token regression proof: {proof_path}")
        return
    try:
        proof = json.loads(proof_path.read_text(encoding="utf-8"))
    except Exception as exc:
        incomplete_reasons.append(f"Persona '{pid}' regression proof unreadable JSON ({proof_path}): {exc}")
        return
    if not isinstance(proof, dict):
        incomplete_reasons.append(f"Persona '{pid}' regression proof must be a JSON object")
        return

    if proof.get("run_id") != run_id:
        incomplete_reasons.append(f"Persona '{pid}' regression proof stale run_id={proof.get('run_id')!r} != {run_id!r}")
    if proof.get("artifact_sha256") != artifact_sha:
        incomplete_reasons.append(
            f"Persona '{pid}' regression proof stale artifact_sha256={proof.get('artifact_sha256')!r} != {artifact_sha!r}"
        )
    if proof.get("persona_id") != pid:
        incomplete_reasons.append(f"Persona '{pid}' regression proof persona_id={proof.get('persona_id')!r} != {pid!r}")
    if proof.get("base_run_id") != base_run_id:
        incomplete_reasons.append(
            f"Persona '{pid}' regression proof base_run_id={proof.get('base_run_id')!r} != {base_run_id!r}"
        )

    escalated = proof.get("escalated")
    if not isinstance(escalated, bool):
        incomplete_reasons.append(f"Persona '{pid}' regression proof 'escalated' must be boolean")
    elif escalated:
        incomplete_reasons.append(
            f"Persona '{pid}' regression proof flagged escalated=true; must be re-run interactively in reports/"
        )

    rt_errs = proof.get("runtime_errors", 0)
    if not isinstance(rt_errs, int) or isinstance(rt_errs, bool) or rt_errs < 0:
        incomplete_reasons.append(f"Persona '{pid}' regression proof 'runtime_errors' must be non-negative int")
    elif rt_errs > 0:
        blocker_reasons.append(f"Persona '{pid}' smoke regression check reported runtime_errors={rt_errs}")


def _load_base_reports_index(
    base_reports_dir: Path,
    *,
    base_run_id: str,
    base_artifact_sha: str,
) -> Dict[str, Dict[str, Any]]:
    idx: Dict[str, Dict[str, Any]] = {}
    if not base_reports_dir.is_dir():
        return idx
    for rf in sorted(base_reports_dir.glob("*.json")):
        try:
            rep = json.loads(rf.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(rep, dict):
            continue
        pid = rep.get("persona_id")
        if (
            isinstance(pid, str)
            and pid.strip()
            and rep.get("run_id") == base_run_id
            and rep.get("artifact_sha256") == base_artifact_sha
        ):
            idx[pid.strip()] = rep
    return idx


def evaluate_customer_lab(
    manifest_path: Path,
    reports_dir: Path,
    *,
    require_screenshot_files: bool = False,
    allow_delta: bool = False,
    require_phase_a_lock: bool = False,
    phase_a_locks_dir: Optional[Path] = None,
    _depth: int = 0,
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

    raw_mode = manifest.get("run_mode", "full")
    if not isinstance(raw_mode, str) or raw_mode not in VALID_RUN_MODES:
        incomplete_reasons.append(f"Manifest 'run_mode' must be one of {sorted(VALID_RUN_MODES)}, got {raw_mode!r}")
        run_mode = "full"
    else:
        run_mode = raw_mode

    if "require_phase_a_lock" in manifest and not isinstance(manifest.get("require_phase_a_lock"), bool):
        incomplete_reasons.append(
            f"Manifest 'require_phase_a_lock' must be boolean, got {manifest.get('require_phase_a_lock')!r}"
        )

    expected_personas = _parse_unique_str_list(manifest.get("expected_personas"), "expected_personas", incomplete_reasons)
    required_fixes = _parse_unique_str_list(
        manifest.get("required_fix_ids", []), "required_fix_ids", incomplete_reasons, allow_empty=True
    )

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

    # Delta-mode structural validation (before scanning reports)
    interactive_personas: List[str] = list(expected_personas)
    regression_personas: List[str] = []
    canary_personas: List[str] = []
    regression_strategy = "canary_backed_carryover"
    base_reports_index: Dict[str, Dict[str, Any]] = {}
    base_run_id = ""

    if run_mode == "delta":
        if _depth > 0:
            incomplete_reasons.append("Delta-on-delta chaining is forbidden; base_run must be run_mode='full'")
        else:
            expected_set_chk = set(expected_personas)
            interactive_personas = _parse_unique_str_list(
                manifest.get("interactive_personas"), "interactive_personas", incomplete_reasons
            )
            regression_personas = _parse_unique_str_list(
                manifest.get("regression_check_personas", []),
                "regression_check_personas",
                incomplete_reasons,
                allow_empty=True,
            )
            raw_strat = manifest.get("regression_strategy", "canary_backed_carryover")
            if not isinstance(raw_strat, str) or raw_strat not in VALID_REGRESSION_STRATEGIES:
                incomplete_reasons.append(
                    f"Manifest 'regression_strategy' must be one of {sorted(VALID_REGRESSION_STRATEGIES)}, got {raw_strat!r}"
                )
            else:
                regression_strategy = raw_strat

            if not set(interactive_personas).issubset(expected_set_chk):
                extra_i = sorted(set(interactive_personas) - expected_set_chk)
                incomplete_reasons.append(f"Manifest interactive_personas not in expected_personas: {extra_i}")
            if not set(regression_personas).issubset(expected_set_chk):
                extra_r = sorted(set(regression_personas) - expected_set_chk)
                incomplete_reasons.append(f"Manifest regression_check_personas not in expected_personas: {extra_r}")
            overlap = sorted(set(interactive_personas) & set(regression_personas))
            if overlap:
                incomplete_reasons.append(
                    f"Manifest interactive_personas and regression_check_personas overlap: {overlap}"
                )
            if expected_set_chk and (set(interactive_personas) | set(regression_personas)) != expected_set_chk:
                uncovered = sorted(expected_set_chk - (set(interactive_personas) | set(regression_personas)))
                incomplete_reasons.append(
                    f"Delta manifest leaves expected_personas uncovered: {uncovered}"
                )

            if regression_personas and regression_strategy == "canary_backed_carryover":
                canary_personas = _parse_unique_str_list(
                    manifest.get("canary_personas"), "canary_personas", incomplete_reasons
                )
                if not set(canary_personas).issubset(set(interactive_personas)):
                    bad_c = sorted(set(canary_personas) - set(interactive_personas))
                    incomplete_reasons.append(
                        f"Manifest canary_personas must be executed inside interactive_personas: {bad_c}"
                    )

            base_run = manifest.get("base_run")
            if not isinstance(base_run, dict):
                incomplete_reasons.append("Delta manifest missing 'base_run' object anchoring to a full run")
            else:
                base_run_id = str(base_run.get("run_id") or "").strip() if isinstance(base_run.get("run_id"), str) else ""
                base_art_sha = (
                    str(base_run.get("artifact_sha256") or "").strip()
                    if isinstance(base_run.get("artifact_sha256"), str)
                    else ""
                )
                raw_bm = base_run.get("manifest_path")
                raw_br = base_run.get("reports_dir")
                if not base_run_id or len(base_art_sha) < 7 or not _is_nonempty_str(raw_bm) or not _is_nonempty_str(raw_br):
                    incomplete_reasons.append(
                        "Delta manifest 'base_run' must provide run_id, artifact_sha256, manifest_path, and reports_dir"
                    )
                else:
                    bm_path = _resolve_relative_path(manifest_path.parent, raw_bm.strip())
                    br_path = _resolve_relative_path(manifest_path.parent, raw_br.strip())
                    if not bm_path.is_file():
                        incomplete_reasons.append(f"Delta base_run manifest missing: {bm_path}")
                    elif not br_path.is_dir():
                        incomplete_reasons.append(f"Delta base_run reports_dir missing: {br_path}")
                    else:
                        try:
                            base_manifest = json.loads(bm_path.read_text(encoding="utf-8"))
                        except Exception as exc:
                            incomplete_reasons.append(f"Delta base_run manifest unreadable JSON: {exc}")
                            base_manifest = None
                        if isinstance(base_manifest, dict):
                            bm_mode = base_manifest.get("run_mode", "full")
                            if bm_mode != "full":
                                incomplete_reasons.append(
                                    f"Delta-on-delta chaining is forbidden: base_run has run_mode={bm_mode!r} (must be 'full')"
                                )
                            if base_manifest.get("run_id") != base_run_id:
                                incomplete_reasons.append(
                                    f"Delta base_run run_id mismatch: manifest has {base_manifest.get('run_id')!r} != {base_run_id!r}"
                                )
                            if base_manifest.get("artifact_sha256") != base_art_sha:
                                incomplete_reasons.append(
                                    f"Delta base_run artifact_sha256 mismatch: manifest has {base_manifest.get('artifact_sha256')!r} != {base_art_sha!r}"
                                )
                            base_code, base_res = evaluate_customer_lab(
                                bm_path,
                                br_path,
                                require_screenshot_files=require_screenshot_files,
                                allow_delta=False,
                                _depth=_depth + 1,
                            )
                            if base_code == EXIT_INCOMPLETE:
                                incomplete_reasons.append(
                                    f"Delta base_run '{base_run_id}' is INCOMPLETE and cannot anchor a delta run"
                                )
                            else:
                                base_reports_index = _load_base_reports_index(
                                    br_path, base_run_id=base_run_id, base_artifact_sha=base_art_sha
                                )
                                base_p0_p1_pids = {
                                    f["persona_id"]
                                    for f in (base_res.get("p0_findings", []) + base_res.get("p1_findings", []))
                                    if isinstance(f, dict) and isinstance(f.get("persona_id"), str)
                                }
                                for rpid in regression_personas:
                                    if rpid not in base_reports_index:
                                        incomplete_reasons.append(
                                            f"Carried-over persona '{rpid}' missing from base_run '{base_run_id}'"
                                        )
                                    elif rpid in base_p0_p1_pids:
                                        incomplete_reasons.append(
                                            f"Persona '{rpid}' had P0/P1 finding(s) in base_run '{base_run_id}' "
                                            f"and CANNOT be carried over; must run in interactive_personas"
                                        )
                                    else:
                                        # Also ensure base report had zero unlogged BUGs in prd_checks
                                        brep = base_reports_index[rpid]
                                        b_prd_bugs = sum(
                                            1 for c in (brep.get("prd_checks") or [])
                                            if isinstance(c, dict) and c.get("status") == "BUG"
                                        )
                                        b_bug_findings = sum(
                                            1 for f in (brep.get("findings") or [])
                                            if isinstance(f, dict) and f.get("severity") in ("P0", "P1", "P2")
                                        )
                                        if b_prd_bugs > 0 and b_bug_findings == 0:
                                            incomplete_reasons.append(
                                                f"Persona '{rpid}' had unlogged BUG in base_run '{base_run_id}' "
                                                f"and CANNOT be carried over; must run in interactive_personas"
                                            )

    if incomplete_reasons:
        return EXIT_INCOMPLETE, {
            "status": "INCOMPLETE",
            "run_mode": run_mode,
            "launch_grade": False,
            "incomplete_reasons": incomplete_reasons,
            "blocker_reasons": blocker_reasons,
        }

    locks_dir = phase_a_locks_dir if phase_a_locks_dir is not None else (manifest_path.parent / "phase_a_locks")
    has_any_lock_files = locks_dir.is_dir() and any(locks_dir.glob("*.json"))
    enforce_phase_a_locks = bool(
        require_phase_a_lock or manifest.get("require_phase_a_lock") is True or has_any_lock_files
    )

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
    phase_a_locks_verified: List[str] = []

    report_files = sorted(reports_dir.glob("*.json"))
    for rf in report_files:
        parsed = _validate_single_report(
            rf,
            run_id=run_id,
            artifact_sha=artifact_sha,
            reports_dir=reports_dir,
            require_screenshot_files=require_screenshot_files,
            seen_personas=seen_personas,
            incomplete_reasons=incomplete_reasons,
            blocker_reasons=blocker_reasons,
        )
        if parsed is None:
            continue
        pid = parsed["persona_id"]
        if parsed["score"] is not None:
            scores.append(parsed["score"])
        if parsed["verdict"] is not None:
            verdict_counts[parsed["verdict"]] += 1
            if parsed["verdict"] == "BUY_NOW":
                buy_now_count += 1
        p0_findings.extend(parsed["p0_findings"])
        p1_findings.extend(parsed["p1_findings"])
        p2_count += parsed["p2_count"]
        idea_count += parsed["idea_count"]
        for item_id, is_fixed, shot in parsed["fix_entries"]:
            fix_results[item_id] = fix_results.get(item_id, True) and is_fixed
            fix_screenshots.setdefault(item_id, []).append((pid, shot))

        # Phase A lock immutability verification
        lock_file = locks_dir / f"{pid}.json"
        must_have_lock = (
            (require_phase_a_lock or manifest.get("require_phase_a_lock") is True)
            and (bool(required_fixes) or bool(parsed["fix_entries"]))
        )
        if lock_file.is_file() or must_have_lock:
            if _validate_phase_a_lock(
                lock_file,
                parsed["raw"],
                pid=pid,
                run_id=run_id,
                artifact_sha=artifact_sha,
                incomplete_reasons=incomplete_reasons,
            ):
                phase_a_locks_verified.append(pid)

    # Roster completeness checks
    expected_interactive_set = set(interactive_personas)
    missing_personas = sorted(expected_interactive_set - seen_personas)
    unexpected_personas = sorted(seen_personas - expected_interactive_set)
    if missing_personas:
        incomplete_reasons.append(f"Missing persona report(s): {missing_personas}")
    if unexpected_personas:
        incomplete_reasons.append(f"Unexpected persona report(s): {unexpected_personas}")

    # Delta carried-over regression proofs + combined scoring
    carried_over_personas: List[str] = []
    if run_mode == "delta":
        reg_dir = manifest_path.parent / "regression"
        for rpid in regression_personas:
            if regression_strategy == "smoke_visual_diff":
                _validate_regression_proof(
                    reg_dir / f"{rpid}.json",
                    pid=rpid,
                    run_id=run_id,
                    artifact_sha=artifact_sha,
                    base_run_id=base_run_id,
                    incomplete_reasons=incomplete_reasons,
                    blocker_reasons=blocker_reasons,
                )
            brep = base_reports_index.get(rpid)
            if brep is not None:
                bscore = _safe_finite_number(brep.get("score_out_of_10"))
                bverdict = brep.get("verdict")
                if bscore is not None:
                    scores.append(bscore)
                if isinstance(bverdict, str) and bverdict in VALID_VERDICTS:
                    verdict_counts[bverdict] += 1
                    if bverdict == "BUY_NOW":
                        buy_now_count += 1
                carried_over_personas.append(rpid)

    # Prior fix verification completeness + evidence check (ALWAYS verified on current artifact!)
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
    launch_grade = False

    if incomplete_reasons:
        status = "INCOMPLETE"
        code = EXIT_INCOMPLETE
    elif blocker_reasons:
        status = "BLOCKED"
        code = EXIT_BLOCKED
    elif run_mode == "delta":
        if allow_delta:
            status = "DELTA_READY"
            code = EXIT_READY
            launch_grade = False
        else:
            status = "DELTA_NOT_LAUNCH_READY"
            code = EXIT_BLOCKED
            launch_grade = False
            blocker_reasons.append(
                "run_mode='delta' cannot satisfy full launch READY gate; run full-council before GA or pass --allow-delta for RC iteration"
            )
    else:
        status = "READY"
        code = EXIT_READY
        launch_grade = True

    return code, {
        "status": status,
        "run_mode": run_mode,
        "launch_grade": launch_grade,
        "full_council_required_for_ga": run_mode == "delta",
        "run_id": run_id,
        "artifact_sha256": artifact_sha,
        "personas_expected": total_expected,
        "personas_received": len(seen_personas),
        "interactive_personas": sorted(seen_personas),
        "carried_over_personas": sorted(carried_over_personas),
        "phase_a_locks_enforced": enforce_phase_a_locks,
        "phase_a_locks_verified": sorted(phase_a_locks_verified),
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
    parser = argparse.ArgumentParser(description="Deterministic Launch Readiness gate for Virtual Customer Lab (v2.2)")
    parser.add_argument("--manifest", required=True, type=Path, help="Lab run manifest JSON")
    parser.add_argument("--reports-dir", required=True, type=Path, help="Directory of Persona report JSONs")
    parser.add_argument(
        "--require-screenshot-files",
        action="store_true",
        help="Verify P0/P1 & required-fix screenshot files exist on disk",
    )
    parser.add_argument(
        "--allow-delta",
        action="store_true",
        help="Allow exit 0 (DELTA_READY) for valid delta-council RC iteration runs (never full Launch READY)",
    )
    parser.add_argument(
        "--require-phase-a-lock",
        action="store_true",
        help="Require Phase A immutability lock files whenever prior fixes are verified",
    )
    parser.add_argument(
        "--phase-a-locks-dir",
        type=Path,
        default=None,
        help="Override Phase A lock directory (default: <manifest_dir>/phase_a_locks)",
    )
    args = parser.parse_args(argv)

    code, payload = evaluate_customer_lab(
        args.manifest,
        args.reports_dir,
        require_screenshot_files=args.require_screenshot_files,
        allow_delta=args.allow_delta,
        require_phase_a_lock=args.require_phase_a_lock,
        phase_a_locks_dir=args.phase_a_locks_dir,
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
