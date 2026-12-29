#!/usr/bin/env python3
"""Fail-Closed Layer-0 0-Token Preflight, Mode Router, Phase-A Lock, and
Visual Regression Escalation CLI for `virtual-customer-lab` (v2.2).

Python 3.9+ stdlib only (zero external dependencies; 100% vendor-, model-,
language-, and framework-agnostic).

Subcommands:
  preflight         Layer-0 0-token gate: quota, personas blindness-leak check,
                    artifact SHA-256 (file/dir/URL/explicit), zero-touch-qa
                    prerequisite check, READY idempotency skip (exit 10),
                    full vs delta routing, run reservation & manifest creation.
  lock-phase-a      Freeze Phase A score/verdict/quote/findings BEFORE Phase B
                    starts (refuses silent overwrite so Phase B cannot tamper).
  check-step        0-token per-step visual delta sensor for State-Compressed
                    Observation Loops (flags `no_visual_change` dead-click and
                    `blank_screen` anomalies instead of silently deduplicating).
  check-regression  0-token baseline vs current PNG diff for delta-council
                    untouched personas; writes regression proof or auto-escalates
                    manifest to interactive Phase A (exit 11).
  finalize-run      Verify gate, persist full READY / full baseline state safely,
                    and release active run lock.
  release-lock      Release active run reservation cleanly (teardown / trap).

Exit codes:
  0  -> OK / RUN
  10 -> SKIP_ALREADY_READY (0-token idempotent skip)
  11 -> ESCALATE_TO_INTERACTIVE (delta regression diff/error detected; manifest updated)
  2  -> FAIL_CLOSED (corrupt config, quota stop, QA unmet, leak detected, unsafe delta, active lock)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import contact_sheet as cs  # noqa: E402
import customer_lab_gate as clg  # noqa: E402
import run_envelope as re_env  # noqa: E402

EXIT_OK = 0
EXIT_FAIL_CLOSED = 2
EXIT_SKIP_READY = 10
EXIT_ESCALATE = 11

DEFAULT_RESERVATION_TTL_SEC = 7200.0
DEFAULT_MAX_DELTA_FILES = 25
DEFAULT_CANARY_COUNT = 1
DEFAULT_DIFF_THRESHOLD_PCT = 1.0
DEFAULT_ROW_BANNER_GUARD_PCT = 20.0
DEFAULT_MIN_BUY_NOW_RATIO = 0.75

DEFAULT_FULL_COUNCIL_TRIGGERS: Tuple[str, ...] = (
    "**/auth*",
    "**/billing*",
    "**/payment*",
    "**/permission*",
    "**/security*",
    "**/migration*",
    "**/schema*",
    "**/install*",
    "package.json",
    "Package.swift",
    "Cargo.toml",
    "go.mod",
    "pyproject.toml",
    "pubspec.yaml",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "composer.json",
    "Gemfile",
    "*.csproj",
    "*.sln",
)

# Precise blindness-leak detectors: catch host paths, internal repo specs, or source file pointers
# without false-positiving normal customer words or product URLs.
_HOST_LEAK_RE = re.compile(
    r"(?:/" + r"Users/|/home/[a-zA-Z0-9._-]+/|C:\\\\Users\\\\|file://)",
    re.IGNORECASE,
)
_INTERNAL_SPEC_RE = re.compile(
    r"(?:^|[\s\"'(\[])(?:docs/PRD(?:\.md)?|docs/living/|REGISTER\.md|qa-engine\.json|\.sdlc/config\.json)\b"
)
_SOURCE_PATH_RE = re.compile(
    r"(?:^|[\s\"'(\[])(?:src|Sources|lib|app|packages|internal|cmd)/[\w./-]+\."
    r"(?:py|ts|tsx|js|jsx|mjs|swift|kt|kts|java|go|rs|dart|cs|rb|php|cpp|cc|c|h|hpp)\b"
)


def _is_nonempty_str(val: Any) -> bool:
    return isinstance(val, str) and bool(val.strip())


def _parse_csv(raw: Optional[str]) -> List[str]:
    if not raw:
        return []
    out: List[str] = []
    seen: Set[str] = set()
    for tok in raw.split(","):
        t = tok.strip()
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out


def _resolve_under(base: Path, raw: str) -> Path:
    p = Path(raw)
    return p if p.is_absolute() else (base / p).resolve()


def _scan_strings_for_leaks(obj: Any, path_prefix: str = "$") -> List[str]:
    leaks: List[str] = []
    if isinstance(obj, str):
        if _HOST_LEAK_RE.search(obj):
            leaks.append(f"{path_prefix}: contains host/local path leak")
        if _INTERNAL_SPEC_RE.search(obj):
            leaks.append(f"{path_prefix}: contains internal repo spec/PRD pointer")
        if _SOURCE_PATH_RE.search(obj):
            leaks.append(f"{path_prefix}: contains repository source-code path")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            leaks.extend(_scan_strings_for_leaks(item, f"{path_prefix}[{idx}]"))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            leaks.extend(_scan_strings_for_leaks(v, f"{path_prefix}.{k}"))
    return leaks


def load_and_validate_personas(personas_path: Path) -> Tuple[List[str], List[Dict[str, Any]], str, List[str]]:
    """Load personas.json strictly and verify unique IDs + zero source-code/PRD blindness leaks."""
    errors: List[str] = []
    if not personas_path.is_file():
        return [], [], "", [f"Missing personas file: {personas_path}"]

    try:
        raw_bytes = personas_path.read_bytes()
        data = json.loads(raw_bytes.decode("utf-8"))
    except Exception as exc:
        return [], [], "", [f"Unreadable personas JSON ({personas_path}): {exc}"]

    if isinstance(data, list):
        items = data
    elif isinstance(data, dict) and isinstance(data.get("personas"), list):
        items = data["personas"]
    else:
        return [], [], "", [f"{personas_path} must be a JSON array or an object with a 'personas' array"]

    if not items:
        return [], [], "", [f"{personas_path} defines 0 personas (must define at least 1)"]
    if len(items) > 12:
        return [], [], "", [f"{personas_path} defines {len(items)} personas (max 12 supported)"]

    ids: List[str] = []
    normalized: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for idx, entry in enumerate(items):
        if not isinstance(entry, dict):
            errors.append(f"personas[{idx}] must be a JSON object")
            continue
        raw_id = entry.get("id") if entry.get("id") is not None else entry.get("persona_id")
        if not _is_nonempty_str(raw_id):
            errors.append(f"personas[{idx}] missing non-empty 'id'")
            continue
        pid = raw_id.strip()
        if pid in seen:
            errors.append(f"Duplicate persona id '{pid}' in {personas_path}")
            continue
        seen.add(pid)
        ids.append(pid)
        normalized.append(entry)
        errors.extend(_scan_strings_for_leaks(entry, f"personas[{pid}]"))

    sha = hashlib.sha256(raw_bytes).hexdigest()
    return ids, normalized, sha, errors


def load_optional_lab_config(lab_dir: Path) -> Tuple[Dict[str, Any], List[str]]:
    """Load optional .customer-lab/lab-config.json strictly (works seamlessly when absent)."""
    cfg_path = lab_dir / "lab-config.json"
    if not cfg_path.exists():
        return {}, []
    try:
        cfg = re_env.load_json_dict_strict(cfg_path)
    except ValueError as exc:
        return {}, [str(exc)]

    errors: List[str] = []
    if "min_buy_now_ratio" in cfg:
        val = cfg["min_buy_now_ratio"]
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)) or not (0.0 < float(val) <= 1.0):
            errors.append(f"lab-config.json 'min_buy_now_ratio' must be finite in (0, 1], got {val!r}")
    if "max_delta_files" in cfg:
        val = cfg["max_delta_files"]
        if isinstance(val, bool) or not isinstance(val, int) or val < 1:
            errors.append(f"lab-config.json 'max_delta_files' must be a positive integer, got {val!r}")
    if "canary_count" in cfg:
        val = cfg["canary_count"]
        if isinstance(val, bool) or not isinstance(val, int) or val < 1:
            errors.append(f"lab-config.json 'canary_count' must be a positive integer, got {val!r}")
    if "full_council_triggers" in cfg:
        val = cfg["full_council_triggers"]
        if not isinstance(val, list) or not all(_is_nonempty_str(x) for x in val):
            errors.append("lab-config.json 'full_council_triggers' must be an array of non-empty strings")
    if "surface_owners" in cfg:
        val = cfg["surface_owners"]
        if not isinstance(val, dict):
            errors.append("lab-config.json 'surface_owners' must be a JSON object mapping persona_id -> string[]")
        else:
            for k, v in val.items():
                if not _is_nonempty_str(k) or not isinstance(v, list) or not all(_is_nonempty_str(x) for x in v):
                    errors.append(f"lab-config.json surface_owners[{k!r}] must map to an array of non-empty strings")
    return cfg, errors


def _compute_seed_fingerprint(lab_dir: Path, lab_cfg: Dict[str, Any]) -> str:
    h = hashlib.sha256()
    seed_cmd = lab_cfg.get("seed_command")
    if seed_cmd is not None:
        h.update(b"CMD:" + json.dumps(seed_cmd, sort_keys=True).encode("utf-8") + b"\0")
    seed_files = sorted(p for p in lab_dir.glob("seed-world*") if p.is_file())
    for sf in seed_files:
        h.update(sf.name.encode("utf-8") + b":" + re_env.sha256_file(sf).encode("ascii") + b"\0")
    return h.hexdigest()


def compute_run_fingerprint(
    *,
    artifact_sha256: str,
    personas_sha256: str,
    seed_sha256: str,
    required_fix_ids: Sequence[str],
    min_buy_now_ratio: float,
) -> str:
    payload = {
        "artifact_sha256": artifact_sha256,
        "personas_sha256": personas_sha256,
        "seed_sha256": seed_sha256,
        "required_fix_ids": sorted(required_fix_ids),
        "min_buy_now_ratio": min_buy_now_ratio,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def verify_qa_prerequisite(
    repo: Path,
    *,
    commit_sha: str,
    qa_report: Optional[Path],
    skip_qa_check: bool,
) -> Tuple[bool, Dict[str, Any]]:
    """Verify zero-touch-qa passed on exact commit_sha whenever qa-engine.json or --qa-report is present."""
    if skip_qa_check:
        return True, {"checked": False, "status": "skipped_by_flag"}

    summary_path: Optional[Path] = None
    if qa_report is not None:
        summary_path = qa_report if qa_report.is_absolute() else (repo / qa_report).resolve()
    else:
        qa_manifest = repo / "qa-engine.json"
        if not qa_manifest.is_file():
            return True, {"checked": False, "status": "no_qa_engine_manifest"}
        try:
            qm = re_env.load_json_dict_strict(qa_manifest)
        except ValueError as exc:
            return False, {"checked": True, "status": "FAIL", "reason": f"Corrupt qa-engine.json: {exc}"}
        report_dir_raw = str(qm.get("report_dir") or "dist/qa-reports")
        report_dir = _resolve_under(repo, report_dir_raw)
        for cand in ("latest-release-summary.json", "latest-merge-summary.json"):
            p = report_dir / cand
            if p.is_file():
                summary_path = p
                break
        if summary_path is None:
            return False, {
                "checked": True,
                "status": "FAIL",
                "reason": f"qa-engine.json is enabled but neither latest-release-summary.json nor latest-merge-summary.json exists in {report_dir}",
            }

    if not summary_path.is_file():
        return False, {"checked": True, "status": "FAIL", "reason": f"QA summary file missing: {summary_path}"}
    try:
        summary = re_env.load_json_dict_strict(summary_path)
    except ValueError as exc:
        return False, {"checked": True, "status": "FAIL", "reason": f"Unreadable QA summary ({summary_path}): {exc}"}

    reasons: List[str] = []
    if summary.get("status") != "PASS":
        reasons.append(f"QA status={summary.get('status')!r} (must be 'PASS')")
    if summary.get("fast") is not False:
        reasons.append(f"QA summary fast={summary.get('fast')!r} (fast runs cannot satisfy Customer Lab prerequisite)")
    if summary.get("tree_clean_start") is not True or summary.get("tree_clean_end") is not True:
        reasons.append("QA summary requires tree_clean_start=true and tree_clean_end=true")
    sum_sha = str(summary.get("commit_sha") or "").strip()
    if commit_sha and sum_sha != commit_sha:
        reasons.append(f"QA commit_sha={sum_sha!r} != target commit_sha={commit_sha!r}")

    # Verify required L4 auditor reports when present in QA summary
    req_auditors = summary.get("required_auditor_groups") or []
    if isinstance(req_auditors, list) and req_auditors:
        run_dir_raw = summary.get("run_dir")
        aud_base = _resolve_under(repo, str(run_dir_raw)) / "auditors" if _is_nonempty_str(run_dir_raw) else summary_path.parent / "auditors"
        qa_run_id = summary.get("run_id")
        for gid in req_auditors:
            if not _is_nonempty_str(gid):
                continue
            af = aud_base / f"{gid.strip()}.json"
            if not af.is_file():
                reasons.append(f"Missing required QA L4 auditor report: {af}")
                continue
            try:
                arep = re_env.load_json_dict_strict(af)
            except ValueError as exc:
                reasons.append(f"Corrupt QA L4 auditor report {af}: {exc}")
                continue
            if arep.get("status") != "PASS":
                reasons.append(f"QA L4 auditor '{gid}' status={arep.get('status')!r} (must be 'PASS')")
            if qa_run_id and arep.get("run_id") != qa_run_id:
                reasons.append(f"QA L4 auditor '{gid}' stale run_id")
            if sum_sha and arep.get("commit_sha") != sum_sha:
                reasons.append(f"QA L4 auditor '{gid}' stale commit_sha")

    if reasons:
        return False, {"checked": True, "status": "FAIL", "report": str(summary_path), "reasons": reasons}
    return True, {
        "checked": True,
        "status": "PASS",
        "report": str(summary_path),
        "qa_run_id": summary.get("run_id"),
        "qa_commit_sha": sum_sha,
    }


def _select_canaries(candidates: Sequence[str], *, count: int, seed_str: str) -> List[str]:
    if not candidates or count <= 0:
        return []
    ordered = list(candidates)
    n = len(ordered)
    k = min(count, n)
    offset = int(hashlib.sha256(seed_str.encode("utf-8")).hexdigest()[:8], 16) % n
    return [ordered[(offset + i) % n] for i in range(k)]


def _check_idempotent_ready(
    lab_dir: Path,
    *,
    fingerprint: str,
) -> Optional[Dict[str, Any]]:
    state_path = lab_dir / "state" / "last_ready.json"
    if not state_path.is_file():
        return None
    try:
        rec = re_env.load_json_dict_strict(state_path)
    except ValueError:
        return None
    if rec.get("fingerprint") != fingerprint:
        return None
    m_raw = rec.get("manifest_path")
    r_raw = rec.get("reports_dir")
    if not _is_nonempty_str(m_raw) or not _is_nonempty_str(r_raw):
        return None
    m_path = _resolve_under(lab_dir, m_raw.strip())
    r_dir = _resolve_under(lab_dir, r_raw.strip())
    if not m_path.is_file() or not r_dir.is_dir():
        return None
    code, res = clg.evaluate_customer_lab(m_path, r_dir, allow_delta=False)
    if code == clg.EXIT_READY and res.get("run_mode") == "full":
        return {"run_id": res.get("run_id"), "manifest_path": str(m_path), "reports_dir": str(r_dir)}
    return None


def _resolve_base_run_manifest(lab_dir: Path, base_run_arg: Optional[Path]) -> Optional[Path]:
    if base_run_arg is not None:
        return base_run_arg.resolve()
    last_full = lab_dir / "state" / "last_full_run.json"
    if last_full.is_file():
        try:
            rec = re_env.load_json_dict_strict(last_full)
            raw = rec.get("manifest_path")
            if _is_nonempty_str(raw):
                cand = _resolve_under(lab_dir, raw.strip())
                if cand.is_file():
                    return cand
        except ValueError:
            return None
    return None


def _evaluate_delta_eligibility(
    *,
    repo: Path,
    base_manifest_path: Path,
    expected_personas: List[str],
    required_fix_ids: List[str],
    explicit_interactive: List[str],
    lab_cfg: Dict[str, Any],
    artifact_sha256: str,
    head_commit_sha: str,
) -> Tuple[bool, str, Dict[str, Any]]:
    if not base_manifest_path.is_file():
        return False, f"base_run manifest missing: {base_manifest_path}", {}
    try:
        bm = re_env.load_json_dict_strict(base_manifest_path)
    except ValueError as exc:
        return False, f"base_run manifest corrupt: {exc}", {}

    if bm.get("run_mode", "full") != "full":
        return False, f"base_run has run_mode={bm.get('run_mode')!r}; delta-on-delta chaining is forbidden", {}

    base_reports_dir = base_manifest_path.parent / "reports"
    if not base_reports_dir.is_dir():
        return False, f"base_run reports dir missing: {base_reports_dir}", {}

    base_code, base_res = clg.evaluate_customer_lab(base_manifest_path, base_reports_dir, allow_delta=False)
    if base_code == clg.EXIT_INCOMPLETE:
        return False, f"base_run '{bm.get('run_id')}' is INCOMPLETE and cannot anchor delta mode", {}

    base_expected = set(bm.get("expected_personas") or [])
    if not set(expected_personas).issubset(base_expected):
        missing_base = sorted(set(expected_personas) - base_expected)
        return False, f"New persona(s) {missing_base} not present in base_run; full-council required", {}

    base_commit = str(bm.get("commit_sha") or "").strip()
    if not base_commit or not head_commit_sha:
        return False, "Cannot evaluate git diff for delta mode without base_run commit_sha and current HEAD commit_sha", {}

    delta = re_env.inspect_git_delta(repo, base_sha=base_commit, head_ref=head_commit_sha)
    if not delta["git_available"] or not delta["diff_available"]:
        return False, f"git diff unavailable between base commit {base_commit!r} and {head_commit_sha!r}", {}

    changed_files: List[str] = delta["changed_files"]
    max_delta_files = int(lab_cfg.get("max_delta_files", DEFAULT_MAX_DELTA_FILES))
    if len(changed_files) > max_delta_files:
        return False, f"Changed file count ({len(changed_files)}) exceeds max_delta_files={max_delta_files}", {}

    triggers = list(DEFAULT_FULL_COUNCIL_TRIGGERS) + list(lab_cfg.get("full_council_triggers") or [])
    hit_triggers = [f for f in changed_files if re_env.matches_path_patterns(f, triggers)]
    if hit_triggers:
        return False, f"Changed file(s) matched full_council_triggers: {hit_triggers[:5]}", {}

    # Compute required interactive personas:
    # 1. Explicitly requested interactive personas
    # 2. Any persona that had P0/P1/unlogged BUG in base_run (cannot carry over a failing persona!)
    # 3. Any persona mapped in lab-config.json surface_owners matching changed_files
    interactive_set: Set[str] = set()
    for pid in explicit_interactive:
        if pid not in expected_personas:
            return False, f"Explicit --interactive-personas entry '{pid}' is not in personas.json", {}
        interactive_set.add(pid)

    base_failing_pids: Set[str] = {
        f["persona_id"]
        for f in (base_res.get("p0_findings", []) + base_res.get("p1_findings", []))
        if isinstance(f, dict) and isinstance(f.get("persona_id"), str)
    }
    # Also scan base reports for unlogged prd_checks BUG
    base_idx = clg._load_base_reports_index(
        base_reports_dir,
        base_run_id=str(bm.get("run_id") or ""),
        base_artifact_sha=str(bm.get("artifact_sha256") or ""),
    )
    for pid, brep in base_idx.items():
        b_prd_bugs = sum(1 for c in (brep.get("prd_checks") or []) if isinstance(c, dict) and c.get("status") == "BUG")
        b_bug_findings = sum(
            1 for f in (brep.get("findings") or []) if isinstance(f, dict) and f.get("severity") in ("P0", "P1", "P2")
        )
        if b_prd_bugs > 0 and b_bug_findings == 0:
            base_failing_pids.add(pid)
    interactive_set.update(p for p in base_failing_pids if p in expected_personas)

    surface_owners = lab_cfg.get("surface_owners") if isinstance(lab_cfg.get("surface_owners"), dict) else {}
    for pid, pats in surface_owners.items():
        if pid in expected_personas and any(re_env.matches_path_patterns(cf, pats) for cf in changed_files):
            interactive_set.add(pid)

    has_smoke = bool(lab_cfg.get("smoke_capture_command"))
    regression_strategy = "smoke_visual_diff" if has_smoke else "canary_backed_carryover"

    # Always pick at least `canary_count` canary persona(s) from untouched pool when carryover exists
    untouched = [p for p in expected_personas if p not in interactive_set]
    canary_count = int(lab_cfg.get("canary_count", DEFAULT_CANARY_COUNT))
    canaries: List[str] = []
    if untouched and (not has_smoke or not interactive_set):
        canaries = _select_canaries(untouched, count=canary_count, seed_str=f"{artifact_sha256}:{head_commit_sha}")
        interactive_set.update(canaries)

    # Ensure at least 1 interactive persona even if required_fix_ids was passed with no owner mapping
    if not interactive_set:
        canaries = _select_canaries(expected_personas, count=canary_count, seed_str=artifact_sha256)
        interactive_set.update(canaries)

    interactive_ordered = [p for p in expected_personas if p in interactive_set]
    regression_ordered = [p for p in expected_personas if p not in interactive_set]

    if not regression_ordered:
        return False, "All personas selected as interactive; promoting cleanly to full-council", {}

    return True, "delta_eligible", {
        "base_run": {
            "run_id": bm["run_id"],
            "artifact_sha256": bm["artifact_sha256"],
            "commit_sha": base_commit,
            "manifest_path": str(base_manifest_path),
            "reports_dir": str(base_reports_dir),
        },
        "interactive_personas": interactive_ordered,
        "regression_check_personas": regression_ordered,
        "canary_personas": canaries,
        "regression_strategy": regression_strategy,
        "changed_files": changed_files,
        "required_fix_ids": required_fix_ids,
    }


def _acquire_active_lock(lab_dir: Path, run_id: str, *, ttl_sec: float = DEFAULT_RESERVATION_TTL_SEC) -> Tuple[bool, str]:
    state_dir = lab_dir / "state"
    lock_file = state_dir / "active_run.json"
    now = time.time()
    with re_env.file_lock(lock_file):
        if lock_file.is_file():
            try:
                cur = re_env.load_json_dict_strict(lock_file)
            except ValueError as exc:
                return False, f"Corrupt active run lock ({lock_file}): {exc}"
            expires = cur.get("expires_at_ts")
            if isinstance(expires, (int, float)) and expires > now:
                return False, f"Another lab run is currently active: run_id={cur.get('run_id')!r} (release with release-lock if stale)"
        re_env.atomic_write_json(
            lock_file,
            {
                "run_id": run_id,
                "acquired_at": re_env.utc_now_iso(),
                "expires_at_ts": now + ttl_sec,
            },
        )
    return True, "acquired"


def _release_active_lock(lab_dir: Path, run_id: Optional[str] = None) -> Dict[str, Any]:
    lock_file = lab_dir / "state" / "active_run.json"
    with re_env.file_lock(lock_file):
        if not lock_file.is_file():
            return {"released": False, "reason": "no_active_lock"}
        try:
            cur = re_env.load_json_dict_strict(lock_file)
        except ValueError:
            lock_file.unlink(missing_ok=True)
            return {"released": True, "reason": "removed_corrupt_lock"}
        if run_id and cur.get("run_id") != run_id:
            return {"released": False, "reason": f"lock_owned_by_other:{cur.get('run_id')}"}
        lock_file.unlink(missing_ok=True)
        return {"released": True, "run_id": cur.get("run_id")}


def cmd_preflight(args: argparse.Namespace) -> int:
    repo = args.repo.resolve()
    lab_dir = args.lab_dir if args.lab_dir.is_absolute() else (repo / args.lab_dir).resolve()
    errors: List[str] = []

    # 1. Fail-closed quota check
    quota_ok, quota_val, quota_reason = re_env.parse_quota_pct(
        args.quota_pct,
        no_quota_check=args.no_quota_check,
    )
    if not quota_ok:
        print(json.dumps({"decision": "FAIL_CLOSED", "reason": quota_reason, "quota_pct": quota_val}, indent=2))
        return EXIT_FAIL_CLOSED

    # 2. Load & validate personas.json (zero source/PRD leaks) + optional lab-config.json
    personas_path = lab_dir / "personas.json"
    expected_personas, _, personas_sha, p_errs = load_and_validate_personas(personas_path)
    errors.extend(p_errs)

    lab_cfg, cfg_errs = load_optional_lab_config(lab_dir)
    errors.extend(cfg_errs)

    # 3. Resolve Artifact SHA-256 (file, directory bundle, or explicit digest/commit SHA)
    artifact_sha = ""
    if args.artifact is not None:
        art_path = args.artifact if args.artifact.is_absolute() else (repo / args.artifact).resolve()
        try:
            artifact_sha = re_env.sha256_path(art_path)
        except ValueError as exc:
            errors.append(str(exc))
        if args.artifact_sha256 and artifact_sha and args.artifact_sha256.strip() != artifact_sha:
            errors.append(
                f"Provided --artifact-sha256 ({args.artifact_sha256.strip()}) does not match computed hash ({artifact_sha})"
            )
    elif args.artifact_sha256:
        cand = args.artifact_sha256.strip()
        if len(cand) < 7:
            errors.append("--artifact-sha256 must be at least 7 characters")
        else:
            artifact_sha = cand
    else:
        errors.append("Provide --artifact <file-or-dir> or --artifact-sha256 <digest-or-commit>")

    # 4. Resolve git commit SHA (optional for non-git standalone artifacts; required for QA check & delta)
    git_ok, git_head, _, _ = re_env.inspect_git_state(repo)
    commit_sha = (args.commit_sha or "").strip() or (git_head if git_ok else "")

    # 5. Optional HTTP healthcheck (Web / SaaS / API staging)
    health_url = (args.healthcheck_url or str(lab_cfg.get("healthcheck_url") or "")).strip()
    health_info: Dict[str, Any] = {"checked": False}
    if health_url:
        h_ok, h_detail = re_env.check_health_url(health_url)
        health_info = {"checked": True, "url": health_url, "ok": h_ok, "detail": h_detail}
        if not h_ok:
            errors.append(f"Staging healthcheck failed for {health_url}: {h_detail}")

    # 6. zero-touch-qa prerequisite check
    qa_ok, qa_info = verify_qa_prerequisite(
        repo,
        commit_sha=commit_sha,
        qa_report=args.qa_report,
        skip_qa_check=args.skip_qa_check,
    )
    if not qa_ok:
        errors.append(f"zero-touch-qa prerequisite failed: {qa_info}")

    # Ratio & fix IDs
    raw_ratio = args.min_buy_now_ratio if args.min_buy_now_ratio is not None else lab_cfg.get("min_buy_now_ratio", DEFAULT_MIN_BUY_NOW_RATIO)
    if isinstance(raw_ratio, bool) or not isinstance(raw_ratio, (int, float)) or not math.isfinite(float(raw_ratio)) or not (0.0 < float(raw_ratio) <= 1.0):
        errors.append(f"Invalid min_buy_now_ratio={raw_ratio!r} (must be finite in (0, 1])")
        min_ratio = DEFAULT_MIN_BUY_NOW_RATIO
    else:
        min_ratio = float(raw_ratio)

    required_fix_ids = _parse_csv(args.required_fix_ids)
    explicit_interactive = _parse_csv(args.interactive_personas)

    if errors:
        print(
            json.dumps(
                {
                    "decision": "FAIL_CLOSED",
                    "errors": errors,
                    "qa_prerequisite": qa_info,
                    "healthcheck": health_info,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return EXIT_FAIL_CLOSED

    # 7. Idempotency check (0-token skip if exact fingerprint already achieved verified full READY!)
    seed_sha = _compute_seed_fingerprint(lab_dir, lab_cfg)
    fingerprint = compute_run_fingerprint(
        artifact_sha256=artifact_sha,
        personas_sha256=personas_sha,
        seed_sha256=seed_sha,
        required_fix_ids=required_fix_ids,
        min_buy_now_ratio=min_ratio,
    )
    if not args.force:
        cached = _check_idempotent_ready(lab_dir, fingerprint=fingerprint)
        if cached is not None:
            print(
                json.dumps(
                    {
                        "decision": "SKIP_ALREADY_READY",
                        "reason": "Exact artifact + personas + seed + fixes already verified READY in full-council",
                        "fingerprint": fingerprint,
                        "artifact_sha256": artifact_sha,
                        "cached_ready_run": cached,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return EXIT_SKIP_READY

    # 8. Mode Routing (`full` vs `delta`)
    run_mode = "full"
    mode_reason = "full_requested"
    interactive_personas = list(expected_personas)
    regression_personas: List[str] = []
    canary_personas: List[str] = []
    regression_strategy = "canary_backed_carryover"
    base_run_obj: Optional[Dict[str, Any]] = None
    changed_files: List[str] = []

    if args.mode in ("delta", "auto"):
        base_cand = _resolve_base_run_manifest(lab_dir, args.base_run)
        if base_cand is None:
            if args.mode == "delta":
                print(
                    json.dumps(
                        {
                            "decision": "FAIL_CLOSED",
                            "errors": ["Explicit --mode delta requires a valid prior full run (--base-run or state/last_full_run.json)"],
                        },
                        indent=2,
                    )
                )
                return EXIT_FAIL_CLOSED
            mode_reason = "no_base_full_run_defaulting_to_full"
        else:
            d_ok, d_reason, d_info = _evaluate_delta_eligibility(
                repo=repo,
                base_manifest_path=base_cand,
                expected_personas=expected_personas,
                required_fix_ids=required_fix_ids,
                explicit_interactive=explicit_interactive,
                lab_cfg=lab_cfg,
                artifact_sha256=artifact_sha,
                head_commit_sha=commit_sha,
            )
            if d_ok:
                run_mode = "delta"
                mode_reason = d_reason
                interactive_personas = d_info["interactive_personas"]
                regression_personas = d_info["regression_check_personas"]
                canary_personas = d_info["canary_personas"]
                regression_strategy = d_info["regression_strategy"]
                base_run_obj = d_info["base_run"]
                changed_files = d_info["changed_files"]
            elif args.mode == "delta":
                print(
                    json.dumps(
                        {
                            "decision": "FAIL_CLOSED",
                            "errors": [f"Delta mode refused (fail-closed): {d_reason}"],
                        },
                        indent=2,
                    )
                )
                return EXIT_FAIL_CLOSED
            else:
                run_mode = "full"
                mode_reason = f"escalated_to_full:{d_reason}"

    run_id = re_env.make_run_id()
    run_dir = lab_dir / "runs" / run_id
    manifest: Dict[str, Any] = {
        "schema_version": "2.2",
        "run_id": run_id,
        "artifact_sha256": artifact_sha,
        "commit_sha": commit_sha,
        "run_mode": run_mode,
        "mode_reason": mode_reason,
        "fingerprint": fingerprint,
        "expected_personas": expected_personas,
        "interactive_personas": interactive_personas,
        "regression_check_personas": regression_personas,
        "canary_personas": canary_personas,
        "escalated_personas": [],
        "regression_strategy": regression_strategy,
        "base_run": base_run_obj,
        "required_fix_ids": required_fix_ids,
        "require_phase_a_lock": bool(required_fix_ids),
        "min_buy_now_ratio": min_ratio,
        "qa_prerequisite": qa_info,
        "created_at": re_env.utc_now_iso(),
        "health": None,
    }

    if args.dry_run:
        print(
            json.dumps(
                {
                    "decision": "DRY_RUN_OK",
                    "run_mode": run_mode,
                    "mode_reason": mode_reason,
                    "quota_reason": quota_reason,
                    "changed_files_count": len(changed_files),
                    "manifest_preview": manifest,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return EXIT_OK

    lock_ok, lock_msg = _acquire_active_lock(lab_dir, run_id)
    if not lock_ok:
        print(json.dumps({"decision": "FAIL_CLOSED", "errors": [lock_msg]}, indent=2))
        return EXIT_FAIL_CLOSED

    for sub in ("reports", "phase_a_locks", "evidence", "regression"):
        (run_dir / sub).mkdir(parents=True, exist_ok=True)
    manifest_path = run_dir / "manifest.json"
    re_env.atomic_write_json(manifest_path, manifest)

    print(
        json.dumps(
            {
                "decision": "RUN",
                "run_id": run_id,
                "run_mode": run_mode,
                "mode_reason": mode_reason,
                "run_dir": str(run_dir),
                "manifest_path": str(manifest_path),
                "reports_dir": str(run_dir / "reports"),
                "phase_a_locks_dir": str(run_dir / "phase_a_locks"),
                "interactive_personas": interactive_personas,
                "regression_check_personas": regression_personas,
                "canary_personas": canary_personas,
                "regression_strategy": regression_strategy,
                "require_phase_a_lock": manifest["require_phase_a_lock"],
                "artifact_sha256": artifact_sha,
                "commit_sha": commit_sha,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return EXIT_OK


def cmd_lock_phase_a(args: argparse.Namespace) -> int:
    manifest_path = args.manifest.resolve()
    report_path = args.report.resolve()
    if not manifest_path.is_file() or not report_path.is_file():
        print(json.dumps({"ok": False, "error": "manifest or report file missing"}, indent=2))
        return EXIT_FAIL_CLOSED

    try:
        manifest = re_env.load_json_dict_strict(manifest_path)
        rep = re_env.load_json_dict_strict(report_path)
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        return EXIT_FAIL_CLOSED

    pid = args.persona_id.strip()
    run_id = str(manifest.get("run_id") or "")
    art_sha = str(manifest.get("artifact_sha256") or "")

    errs: List[str] = []
    if rep.get("run_id") != run_id:
        errs.append(f"Report run_id={rep.get('run_id')!r} != manifest run_id={run_id!r}")
    if rep.get("artifact_sha256") != art_sha:
        errs.append(f"Report artifact_sha256={rep.get('artifact_sha256')!r} != manifest artifact_sha256={art_sha!r}")
    if rep.get("persona_id") != pid:
        errs.append(f"Report persona_id={rep.get('persona_id')!r} != --persona-id={pid!r}")
    score = clg._safe_finite_number(rep.get("score_out_of_10"))
    if score is None or not (0.0 <= score <= 10.0):
        errs.append(f"Invalid score_out_of_10={rep.get('score_out_of_10')!r}")
    if rep.get("verdict") not in clg.VALID_VERDICTS:
        errs.append(f"Invalid verdict={rep.get('verdict')!r}")
    if not _is_nonempty_str(rep.get("customer_quote")):
        errs.append("Missing non-empty customer_quote")
    if errs:
        print(json.dumps({"ok": False, "errors": errs}, indent=2))
        return EXIT_FAIL_CLOSED

    locks_dir = manifest_path.parent / "phase_a_locks"
    locks_dir.mkdir(parents=True, exist_ok=True)
    lock_path = locks_dir / f"{pid}.json"
    if lock_path.exists() and not args.force:
        print(
            json.dumps(
                {"ok": False, "error": f"Phase A lock already exists for '{pid}' ({lock_path}); refusing overwrite"},
                indent=2,
            )
        )
        return EXIT_FAIL_CLOSED

    phase_a_findings = [
        {"severity": f["severity"], "title": f["title"]}
        for f in (rep.get("findings") or [])
        if isinstance(f, dict) and _is_nonempty_str(f.get("severity")) and _is_nonempty_str(f.get("title"))
    ]
    lock_obj = {
        "run_id": run_id,
        "artifact_sha256": art_sha,
        "persona_id": pid,
        "score_out_of_10": rep["score_out_of_10"],
        "verdict": rep["verdict"],
        "customer_quote": rep["customer_quote"],
        "phase_a_findings": phase_a_findings,
        "locked_at": re_env.utc_now_iso(),
    }
    re_env.atomic_write_json(lock_path, lock_obj)
    print(json.dumps({"ok": True, "lock_path": str(lock_path), "lock": lock_obj}, ensure_ascii=False, indent=2))
    return EXIT_OK


def cmd_check_step(args: argparse.Namespace) -> int:
    """0-token step transition sensor for Option 2A State-Compressed Observation Loops.

    Unlike silent visual dedup, explicitly raises `no_visual_change: true` when an
    interactive action produces < min_change_pct screen change (potential dead button/freeze)
    and `blank_screen: true` when luma_std drops below blank_std.
    """
    try:
        prev_img = cs.decode_png_rgb(args.prev)
        curr_img = cs.decode_png_rgb(args.curr)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        return EXIT_FAIL_CLOSED

    metrics = cs.compute_rgb_diff_metrics(prev_img, curr_img)
    luma_std = cs.compute_luma_std(*curr_img)
    blank_screen = luma_std < args.blank_std
    banner_alert = metrics["max_row_diff_pct"] >= args.row_banner_guard
    no_visual_change = bool(
        args.expect_change and metrics["diff_pct"] < args.min_change_pct and not banner_alert
    )
    anomalies: List[str] = []
    if no_visual_change:
        anomalies.append("NO_VISUAL_CHANGE")
    if blank_screen:
        anomalies.append("BLANK_OR_SOLID_SCREEN")
    if banner_alert:
        anomalies.append("BANNER_OR_STRIP_ALERT")

    out = {
        "ok": True,
        "diff_pct": metrics["diff_pct"],
        "max_row_diff_pct": metrics["max_row_diff_pct"],
        "exact_equal": metrics["exact_equal"],
        "luma_std": luma_std,
        "no_visual_change": no_visual_change,
        "blank_screen": blank_screen,
        "banner_alert": banner_alert,
        "recommend_zoom": bool(no_visual_change or blank_screen or banner_alert),
        "anomalies": anomalies,
    }
    print(json.dumps(out, indent=2))
    return EXIT_OK


def cmd_check_regression(args: argparse.Namespace) -> int:
    """Compare baseline vs current smoke PNGs at 0 tokens; auto-escalate manifest on diff or error."""
    manifest_path = args.manifest.resolve()
    if not manifest_path.is_file():
        print(json.dumps({"ok": False, "error": f"Manifest missing: {manifest_path}"}, indent=2))
        return EXIT_FAIL_CLOSED
    try:
        manifest = re_env.load_json_dict_strict(manifest_path)
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        return EXIT_FAIL_CLOSED

    pid = args.persona_id.strip()
    run_id = str(manifest.get("run_id") or "")
    art_sha = str(manifest.get("artifact_sha256") or "")
    base_run = manifest.get("base_run") if isinstance(manifest.get("base_run"), dict) else {}
    base_run_id = str(base_run.get("run_id") or "")

    pairs: List[Tuple[str, Path, Path]] = []
    reasons: List[str] = []

    if args.baseline_dir and args.current_dir:
        b_dir = args.baseline_dir.resolve()
        c_dir = args.current_dir.resolve()
        if not b_dir.is_dir() or not c_dir.is_dir():
            print(json.dumps({"ok": False, "error": "baseline_dir or current_dir missing"}, indent=2))
            return EXIT_FAIL_CLOSED
        b_files = {p.name: p for p in sorted(b_dir.glob("*.png"))}
        c_files = {p.name: p for p in sorted(c_dir.glob("*.png"))}
        if not b_files:
            reasons.append("No baseline PNG tiles found")
        missing = sorted(set(b_files) - set(c_files))
        extra = sorted(set(c_files) - set(b_files))
        if missing:
            reasons.append(f"Missing current PNG tile(s): {missing}")
        if extra:
            reasons.append(f"Unexpected new PNG tile(s): {extra}")
        for name in sorted(set(b_files) & set(c_files)):
            pairs.append((name, b_files[name], c_files[name]))

    for spec in args.pair or []:
        if "=" not in spec:
            print(json.dumps({"ok": False, "error": f"Invalid --pair {spec!r}; expected BASE.png=CURR.png"}, indent=2))
            return EXIT_FAIL_CLOSED
        b_raw, c_raw = spec.split("=", 1)
        bp, cp = Path(b_raw.strip()), Path(c_raw.strip())
        pairs.append((bp.name, bp, cp))

    if not pairs and not reasons:
        print(json.dumps({"ok": False, "error": "Provide --baseline-dir + --current-dir or at least one --pair"}, indent=2))
        return EXIT_FAIL_CLOSED

    tile_results: List[Dict[str, Any]] = []
    max_diff_pct = 0.0
    max_row_pct = 0.0
    for name, bp, cp in pairs:
        try:
            m = cs.compute_rgb_diff_metrics(cs.decode_png_rgb(bp), cs.decode_png_rgb(cp))
        except Exception as exc:
            reasons.append(f"Failed decoding tile '{name}': {exc}")
            continue
        max_diff_pct = max(max_diff_pct, float(m["diff_pct"]))
        max_row_pct = max(max_row_pct, float(m["max_row_diff_pct"]))
        tile_results.append({"tile": name, **m})
        if m["diff_pct"] >= args.diff_threshold_pct:
            reasons.append(f"Tile '{name}' diff_pct={m['diff_pct']}% >= {args.diff_threshold_pct}%")
        elif m["max_row_diff_pct"] >= args.row_banner_guard:
            reasons.append(f"Tile '{name}' max_row_diff_pct={m['max_row_diff_pct']}% >= {args.row_banner_guard}%")

    if args.runtime_errors > 0:
        reasons.append(f"runtime_errors={args.runtime_errors} (> 0)")

    escalated = bool(reasons)
    proof = {
        "run_id": run_id,
        "artifact_sha256": art_sha,
        "base_run_id": base_run_id,
        "persona_id": pid,
        "tiles_compared": len(tile_results),
        "max_diff_pct": round(max_diff_pct, 2),
        "max_row_diff_pct": round(max_row_pct, 2),
        "runtime_errors": args.runtime_errors,
        "escalated": escalated,
        "reasons": reasons,
        "tiles": tile_results,
        "checked_at": re_env.utc_now_iso(),
    }
    reg_dir = manifest_path.parent / "regression"
    reg_dir.mkdir(parents=True, exist_ok=True)
    proof_path = reg_dir / f"{pid}.json"
    re_env.atomic_write_json(proof_path, proof)

    if escalated:
        with re_env.file_lock(manifest_path):
            fresh_m = re_env.load_json_dict_strict(manifest_path)
            inter = list(fresh_m.get("interactive_personas") or [])
            reg = [p for p in (fresh_m.get("regression_check_personas") or []) if p != pid]
            esc = list(fresh_m.get("escalated_personas") or [])
            if pid not in inter:
                inter.append(pid)
            if pid not in esc:
                esc.append(pid)
            fresh_m["interactive_personas"] = inter
            fresh_m["regression_check_personas"] = reg
            fresh_m["escalated_personas"] = esc
            re_env.atomic_write_json(manifest_path, fresh_m)
        print(json.dumps({"decision": "ESCALATE_TO_INTERACTIVE", "proof_path": str(proof_path), **proof}, indent=2))
        return EXIT_ESCALATE

    print(json.dumps({"decision": "REGRESSION_CLEAN", "proof_path": str(proof_path), **proof}, indent=2))
    return EXIT_OK


def cmd_finalize_run(args: argparse.Namespace) -> int:
    """Evaluate final gate state, persist full READY / full baseline pointers safely, and release lock."""
    manifest_path = args.manifest.resolve()
    reports_dir = args.reports_dir.resolve()
    lab_dir = args.lab_dir.resolve()

    code, res = clg.evaluate_customer_lab(
        manifest_path,
        reports_dir,
        require_screenshot_files=args.require_screenshot_files,
        allow_delta=args.allow_delta,
        require_phase_a_lock=args.require_phase_a_lock,
    )
    run_id = res.get("run_id") or None
    lock_info = _release_active_lock(lab_dir, run_id=run_id)

    recorded_ready = False
    recorded_full_baseline = False

    if manifest_path.is_file() and res.get("run_mode") == "full" and code in (clg.EXIT_READY, clg.EXIT_BLOCKED):
        manifest = re_env.load_json_dict_strict(manifest_path)
        state_dir = lab_dir / "state"
        state_dir.mkdir(parents=True, exist_ok=True)
        record = {
            "run_id": res["run_id"],
            "artifact_sha256": res["artifact_sha256"],
            "commit_sha": manifest.get("commit_sha", ""),
            "fingerprint": manifest.get("fingerprint", ""),
            "status": res["status"],
            "manifest_path": str(manifest_path),
            "reports_dir": str(reports_dir),
            "recorded_at": re_env.utc_now_iso(),
        }
        re_env.atomic_write_json(state_dir / "last_full_run.json", record)
        recorded_full_baseline = True
        if code == clg.EXIT_READY:
            re_env.atomic_write_json(state_dir / "last_ready.json", record)
            recorded_ready = True

    print(
        json.dumps(
            {
                "ok": code == clg.EXIT_READY,
                "gate_exit_code": code,
                "status": res.get("status"),
                "run_mode": res.get("run_mode"),
                "recorded_ready": recorded_ready,
                "recorded_full_baseline": recorded_full_baseline,
                "lock": lock_info,
                "gate_result": res,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return code


def cmd_release_lock(args: argparse.Namespace) -> int:
    lab_dir = args.lab_dir.resolve()
    info = _release_active_lock(lab_dir, run_id=args.run_id)
    print(json.dumps({"ok": True, **info}, indent=2))
    return EXIT_OK


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Layer-0 0-Token Preflight, Mode Router, Phase-A Lock & Regression Helper for virtual-customer-lab (v2.2)"
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_pre = sub.add_parser("preflight", help="Run 0-token Layer-0 gate, route full vs delta, and create run manifest")
    p_pre.add_argument("--repo", type=Path, default=Path("."))
    p_pre.add_argument("--lab-dir", type=Path, default=Path(".customer-lab"))
    p_pre.add_argument("--artifact", type=Path, default=None, help="Release artifact file or directory bundle")
    p_pre.add_argument("--artifact-sha256", default=None, help="Explicit artifact SHA-256 or deployed commit SHA")
    p_pre.add_argument("--commit-sha", default=None, help="Override target git commit SHA (defaults to HEAD)")
    p_pre.add_argument("--healthcheck-url", default=None, help="Optional live staging HTTP(S) healthcheck URL")
    p_pre.add_argument("--mode", choices=["auto", "full", "delta"], default="auto")
    p_pre.add_argument("--base-run", type=Path, default=None, help="Prior full-council manifest.json for delta mode")
    p_pre.add_argument("--interactive-personas", default=None, help="Comma-separated persona IDs to run interactively in delta mode")
    p_pre.add_argument("--required-fix-ids", default=None, help="Comma-separated prior fix IDs for Phase B verification")
    p_pre.add_argument("--min-buy-now-ratio", type=float, default=None)
    p_pre.add_argument("--qa-report", type=Path, default=None, help="Explicit zero-touch-qa summary JSON path")
    p_pre.add_argument("--skip-qa-check", action="store_true", help="Skip zero-touch-qa prerequisite check")
    p_pre.add_argument("--quota-pct", default=None, help="Current quota usage percent (required unless --no-quota-check)")
    p_pre.add_argument("--no-quota-check", action="store_true", help="Explicit opt-out for local/unmetered runs")
    p_pre.add_argument("--force", action="store_true", help="Bypass READY idempotency skip")
    p_pre.add_argument("--dry-run", action="store_true", help="Evaluate preflight without creating run dir or lock")

    p_lock = sub.add_parser("lock-phase-a", help="Freeze Phase A blind score/verdict/findings BEFORE Phase B")
    p_lock.add_argument("--manifest", required=True, type=Path)
    p_lock.add_argument("--persona-id", required=True)
    p_lock.add_argument("--report", required=True, type=Path, help="Phase A Persona JSON report")
    p_lock.add_argument("--force", action="store_true", help="Overwrite an existing lock file")

    p_step = sub.add_parser("check-step", help="0-token step diff sensor (flags dead-click NO_VISUAL_CHANGE & blank screen)")
    p_step.add_argument("--prev", required=True, type=Path)
    p_step.add_argument("--curr", required=True, type=Path)
    p_step.add_argument("--expect-change", action="store_true")
    p_step.add_argument("--min-change-pct", type=float, default=0.5)
    p_step.add_argument("--row-banner-guard", type=float, default=DEFAULT_ROW_BANNER_GUARD_PCT)
    p_step.add_argument("--blank-std", type=float, default=3.0)

    p_reg = sub.add_parser("check-regression", help="0-token baseline vs current PNG diff for delta personas")
    p_reg.add_argument("--manifest", required=True, type=Path)
    p_reg.add_argument("--persona-id", required=True)
    p_reg.add_argument("--baseline-dir", type=Path, default=None)
    p_reg.add_argument("--current-dir", type=Path, default=None)
    p_reg.add_argument("--pair", action="append", default=[], help="Explicit BASE.png=CURR.png pair (repeatable)")
    p_reg.add_argument("--diff-threshold-pct", type=float, default=DEFAULT_DIFF_THRESHOLD_PCT)
    p_reg.add_argument("--row-banner-guard", type=float, default=DEFAULT_ROW_BANNER_GUARD_PCT)
    p_reg.add_argument("--runtime-errors", type=int, default=0)

    p_fin = sub.add_parser("finalize-run", help="Verify gate, persist full READY/baseline state safely & release lock")
    p_fin.add_argument("--lab-dir", type=Path, default=Path(".customer-lab"))
    p_fin.add_argument("--manifest", required=True, type=Path)
    p_fin.add_argument("--reports-dir", required=True, type=Path)
    p_fin.add_argument("--require-screenshot-files", action="store_true")
    p_fin.add_argument("--require-phase-a-lock", action="store_true")
    p_fin.add_argument("--allow-delta", action="store_true")

    p_rel = sub.add_parser("release-lock", help="Release active lab run lock cleanly on teardown/failure")
    p_rel.add_argument("--lab-dir", type=Path, default=Path(".customer-lab"))
    p_rel.add_argument("--run-id", default=None)

    args = parser.parse_args(argv)
    if args.cmd == "preflight":
        return cmd_preflight(args)
    if args.cmd == "lock-phase-a":
        return cmd_lock_phase_a(args)
    if args.cmd == "check-step":
        return cmd_check_step(args)
    if args.cmd == "check-regression":
        return cmd_check_regression(args)
    if args.cmd == "finalize-run":
        return cmd_finalize_run(args)
    if args.cmd == "release-lock":
        return cmd_release_lock(args)
    return EXIT_FAIL_CLOSED


if __name__ == "__main__":
    raise SystemExit(main())
