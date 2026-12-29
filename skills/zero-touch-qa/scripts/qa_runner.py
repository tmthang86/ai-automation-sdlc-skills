#!/usr/bin/env python3
"""Hardened Portable Zero-Touch Autonomous QA Engine CLI Runner (v2.1).

Hardening guarantees (Python 3.9+ stdlib, zero external deps):
  - Strict manifest validation (`--validate-only` and before every run): checks
    platform enum, non-empty layers, safe auditor group IDs, path containment
    inside repo_root, and valid profiles.
  - Per-run isolated evidence directory (`<report_dir>/runs/<run_id>/`) and
    per-profile latest pointers (`latest-<profile>-summary.json`) so fast runs
    NEVER overwrite merge-profile reports and stale screenshots never leak.
  - Writes `status: "INCOMPLETE", passed: false` BEFORE Layer 1 starts; catches
    timeouts (killing the entire process group via `os.killpg`) and exceptions
    so crashed runs NEVER leave an earlier green report standing.
  - Records `commit_sha`, `commit_sha_end`, `tree_clean_start`, `tree_clean_end`,
    `manifest_sha256`, `fast`, `profile`, `required_layers`, and
    `required_auditor_groups`.
  - Uses `dedup_mode="exact"` + area-averaging downscale for L4 Contact Sheets
    so subtle UI defects (e.g., 20px red banners) are NEVER dropped.
"""

from __future__ import annotations

import argparse
import fnmatch
import glob
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import contact_sheet as cs  # noqa: E402
import run_envelope as re_env  # noqa: E402

VALID_PLATFORMS = frozenset(
    {"web", "ios", "android", "macos-appkit", "macos-swiftui", "desktop", "electron", "flutter", "cli-api"}
)
VALID_SEVERITIES = frozenset({"P0", "P1", "P2", "P3"})
SAFE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

LAYER_ALIASES: Dict[str, str] = {
    "spec": "spec_gate",
    "spec_gate": "spec_gate",
    "l1": "l1_invariants",
    "l1_invariants": "l1_invariants",
    "l2": "l2_fuzzer",
    "l2_fuzzer": "l2_fuzzer",
    "nfr": "nfr_gate",
    "nfr_gate": "nfr_gate",
    "l3": "l3_live_e2e",
    "l3_live_e2e": "l3_live_e2e",
    "regression": "regression_gate",
    "regression_gate": "regression_gate",
}

DEFAULT_ORDER: Tuple[str, ...] = (
    "spec_gate",
    "l1_invariants",
    "l2_fuzzer",
    "nfr_gate",
    "l3_live_e2e",
    "regression_gate",
)


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def validate_manifest(manifest: Any, repo_root: Path) -> List[str]:
    """Strict stdlib contract validator for qa-engine.json."""
    errors: List[str] = []
    if not isinstance(manifest, dict):
        return ["Manifest root must be a JSON object"]

    for req_key in ("schema_version", "project", "platform", "layers"):
        if req_key not in manifest:
            errors.append(f"Missing required top-level key: '{req_key}'")

    if not isinstance(manifest.get("project"), str) or not manifest["project"].strip():
        errors.append("'project' must be a non-empty string")

    plat = manifest.get("platform")
    if plat not in VALID_PLATFORMS:
        errors.append(f"Invalid platform {plat!r}; allowed: {sorted(VALID_PLATFORMS)}")

    repo_real = Path(os.path.realpath(str(repo_root)))
    report_dir_raw = manifest.get("report_dir", "dist/qa-reports")
    if not isinstance(report_dir_raw, str) or not report_dir_raw.strip():
        errors.append("'report_dir' must be a non-empty relative path string")
    else:
        if Path(report_dir_raw).is_absolute():
            errors.append(f"'report_dir' must be repo-relative, got absolute path: {report_dir_raw!r}")
        else:
            resolved_rdir = Path(os.path.realpath(str(repo_real / report_dir_raw)))
            if not _is_within(resolved_rdir, repo_real):
                errors.append(f"'report_dir' escapes repository root: {report_dir_raw!r}")

    globs = manifest.get("screenshot_globs", [])
    if not isinstance(globs, list):
        errors.append("'screenshot_globs' must be an array of strings")
    else:
        for g in globs:
            if not isinstance(g, str) or not g.strip():
                errors.append("Each entry in 'screenshot_globs' must be a non-empty string")
            elif Path(g).is_absolute() or ".." in Path(g).parts:
                errors.append(f"Unsafe screenshot glob (absolute or '..' escape): {g!r}")

    layers = manifest.get("layers")
    if not isinstance(layers, dict) or not layers:
        errors.append("'layers' must be a non-empty object")
    else:
        for lname, lspec in layers.items():
            if not isinstance(lname, str) or not SAFE_ID_RE.match(lname):
                errors.append(f"Invalid layer name {lname!r} (must match {SAFE_ID_RE.pattern})")
            if not isinstance(lspec, dict):
                errors.append(f"Layer '{lname}' must be an object")
                continue
            cmd = lspec.get("command")
            if isinstance(cmd, str):
                if not cmd.strip():
                    errors.append(f"Layer '{lname}' has empty 'command' string")
            elif isinstance(cmd, list):
                if not cmd or not all(isinstance(x, str) and x.strip() for x in cmd):
                    errors.append(f"Layer '{lname}' array 'command' must contain non-empty strings")
            else:
                errors.append(f"Layer '{lname}' missing valid 'command' (string or argv array)")
            tsec = lspec.get("timeout_sec", 1800)
            if not isinstance(tsec, int) or isinstance(tsec, bool) or tsec < 1:
                errors.append(f"Layer '{lname}' timeout_sec must be an integer >= 1")
            env_map = lspec.get("env")
            if env_map is not None and (not isinstance(env_map, dict) or not all(isinstance(k, str) for k in env_map)):
                errors.append(f"Layer '{lname}' env must be an object of string keys")

    profiles = manifest.get("profiles")
    if profiles is not None:
        if not isinstance(profiles, dict):
            errors.append("'profiles' must be an object")
        else:
            layer_names = set(layers.keys()) if isinstance(layers, dict) else set()
            for pname, pspec in profiles.items():
                if not isinstance(pname, str) or not SAFE_ID_RE.match(pname):
                    errors.append(f"Invalid profile name {pname!r}")
                if not isinstance(pspec, dict):
                    errors.append(f"Profile '{pname}' must be an object")
                    continue
                pl = pspec.get("layers")
                if not isinstance(pl, list) or not pl:
                    errors.append(f"Profile '{pname}' must define a non-empty 'layers' array")
                else:
                    for item in pl:
                        mapped = LAYER_ALIASES.get(str(item).lower(), str(item))
                        if mapped not in layer_names:
                            errors.append(f"Profile '{pname}' references undefined layer '{item}'")

    groups = manifest.get("auditor_groups", [])
    if not isinstance(groups, list):
        errors.append("'auditor_groups' must be an array")
    else:
        seen_ids: set[str] = set()
        for grp in groups:
            if not isinstance(grp, dict):
                errors.append("Each auditor_group must be an object")
                continue
            gid = grp.get("id")
            if not isinstance(gid, str) or not SAFE_ID_RE.match(gid):
                errors.append(f"Invalid auditor group id {gid!r} (must match {SAFE_ID_RE.pattern})")
            elif gid in seen_ids:
                errors.append(f"Duplicate auditor group id: {gid!r}")
            else:
                seen_ids.add(gid)
            pats = grp.get("screenshot_patterns")
            if not isinstance(pats, list) or not pats or not all(isinstance(p, str) and p.strip() for p in pats):
                errors.append(f"Auditor group {gid!r} must have non-empty 'screenshot_patterns'")

    conv = manifest.get("convergence")
    if conv is not None:
        if not isinstance(conv, dict):
            errors.append("'convergence' must be an object")
        else:
            sevs = conv.get("fail_on_severities")
            if sevs is not None:
                if not isinstance(sevs, list) or not sevs or not all(s in VALID_SEVERITIES for s in sevs):
                    errors.append(f"convergence.fail_on_severities must be a non-empty subset of {sorted(VALID_SEVERITIES)}")

    return errors


def resolve_profile_and_layers(
    manifest: Dict[str, Any],
    *,
    profile: Optional[str],
    raw_layers: Optional[str],
) -> Tuple[str, List[str], Dict[str, Any]]:
    manifest_layers = manifest["layers"]
    profiles = manifest.get("profiles") or {}

    if profile:
        if profile in profiles:
            p_cfg = dict(profiles[profile])
            selected = []
            for item in p_cfg["layers"]:
                mapped = LAYER_ALIASES.get(str(item).lower(), str(item))
                if mapped not in selected:
                    selected.append(mapped)
            return profile, selected, p_cfg
        if profile == "fast":
            ordered = [n for n in ("spec_gate", "l1_invariants", "regression_gate") if n in manifest_layers]
            if not ordered:
                ordered = list(manifest_layers.keys())[:1]
            return "fast", ordered, {"layers": ordered, "allow_fast": True, "require_auditors": False, "require_clean_tree": False}
        if profile in ("merge", "release", "starter"):
            ordered = [n for n in DEFAULT_ORDER if n in manifest_layers]
            ordered += [n for n in manifest_layers if n not in ordered]
            return profile, ordered, {
                "layers": ordered,
                "allow_fast": False,
                "require_auditors": bool(manifest.get("auditor_groups")) and profile in ("merge", "release"),
                "require_clean_tree": profile in ("merge", "release"),
            }
        raise ValueError(f"Unknown profile '{profile}'. Defined: {', '.join(sorted(profiles.keys())) or 'starter, fast, merge, release'}")

    tokens = [t.strip().lower() for t in (raw_layers or "all").split(",") if t.strip()]
    if not tokens or "all" in tokens:
        ordered = [n for n in DEFAULT_ORDER if n in manifest_layers]
        ordered += [n for n in manifest_layers if n not in ordered]
        return "custom", ordered, {"layers": ordered, "allow_fast": False, "require_auditors": False, "require_clean_tree": True}

    selected = []
    for tok in tokens:
        mapped = LAYER_ALIASES.get(tok, tok)
        if mapped not in manifest_layers:
            raise ValueError(f"Layer '{tok}' not defined in manifest. Available: {', '.join(manifest_layers.keys())}")
        if mapped not in selected:
            selected.append(mapped)
    return "custom", selected, {"layers": selected, "allow_fast": False, "require_auditors": False, "require_clean_tree": True}


def collect_screenshots_safe(repo_root: Path, report_dir: Path, patterns: List[str]) -> List[str]:
    """Collect PNGs strictly contained within repo_root and strictly outside report_dir."""
    repo_real = Path(os.path.realpath(str(repo_root)))
    report_real = Path(os.path.realpath(str(report_dir)))
    found: set[str] = set()
    for pat in patterns:
        if Path(pat).is_absolute() or ".." in Path(pat).parts:
            continue
        abs_pat = str(repo_real / pat)
        for match in glob.glob(abs_pat, recursive=True):
            p = Path(match)
            if not p.is_file() or p.suffix.lower() != ".png":
                continue
            real_p = Path(os.path.realpath(str(p)))
            if not _is_within(real_p, repo_real):
                continue  # refuse symlink escape outside repo
            if _is_within(real_p, report_real):
                continue  # never harvest prior QA run outputs
            found.add(str(real_p.relative_to(repo_real)))
    return sorted(found)


def compose_group_contact_sheets(
    repo_root: Path,
    run_dir: Path,
    screenshots: List[str],
    auditor_groups: List[Dict[str, Any]],
    *,
    cols: int = 4,
    tile_width: int = 480,
    max_tiles_per_sheet: int = 8,
) -> Tuple[Dict[str, List[Dict[str, Any]]], List[str]]:
    """Compose area-averaged exact-dedup Contact Sheets per specialist group."""
    sheets_dir = run_dir / "contact-sheets"
    sheets_dir.mkdir(parents=True, exist_ok=True)
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    required_groups: List[str] = []

    for group in auditor_groups:
        gid = str(group["id"])
        if not SAFE_ID_RE.match(gid):
            raise ValueError(f"Unsafe auditor group id: {gid!r}")
        pats = [str(p) for p in group.get("screenshot_patterns") or []]
        matched: List[Path] = []
        for rel in screenshots:
            name = Path(rel).name
            if any(fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(name, pat) for pat in pats):
                p = (repo_root / rel).resolve()
                if p.is_file():
                    matched.append(p)
        if not matched:
            grouped[gid] = []
            continue

        required_groups.append(gid)
        group_sheets: List[Dict[str, Any]] = []
        for chunk_idx in range(0, len(matched), max_tiles_per_sheet):
            chunk = matched[chunk_idx : chunk_idx + max_tiles_per_sheet]
            tiles = [(p.stem[:24], p) for p in chunk]
            sheet_idx = (chunk_idx // max_tiles_per_sheet) + 1
            out_png = sheets_dir / f"{gid}-sheet-{sheet_idx}.png"
            # Exact-only dedup in QA: NEVER drop subtle visual defects like thin error banners!
            info = cs.compose_contact_sheet(
                tiles,
                out_png,
                cols=min(cols, len(tiles)),
                tile_max_width=tile_width,
                banner_title=f"{gid.upper()} SHEET {sheet_idx}",
                dedup_mode="exact",
            )
            try:
                info["rel_path"] = str(out_png.relative_to(repo_root))
            except ValueError:
                info["rel_path"] = str(out_png)
            group_sheets.append(info)
        grouped[gid] = group_sheets

    return grouped, required_groups


def _kill_process_group(proc: subprocess.Popen[Any]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except Exception:
        proc.terminate()
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            proc.kill()
        try:
            proc.wait(timeout=2)
        except Exception:
            pass


def run_layer(
    name: str,
    spec: Dict[str, Any],
    repo_root: Path,
    run_dir: Path,
    *,
    fast: bool,
) -> Dict[str, Any]:
    raw_cmd = spec["command"]
    use_shell = bool(spec.get("shell", False))
    fast_args = spec.get("fast_args")

    if isinstance(raw_cmd, list):
        cmd_exec: Any = list(raw_cmd)
        if fast and fast_args:
            cmd_exec.extend(fast_args if isinstance(fast_args, list) else shlex.split(str(fast_args)))
        cmd_display = " ".join(shlex.quote(c) for c in cmd_exec)
        use_shell = False
    else:
        cmd_str = str(raw_cmd).strip()
        if fast and fast_args:
            extra = " ".join(fast_args) if isinstance(fast_args, list) else str(fast_args).strip()
            if extra:
                cmd_str = f"{cmd_str} {extra}"
        cmd_display = cmd_str
        # Prefer argv splitting when shell=False and no shell metacharacters are needed;
        # honor explicit `shell: true` or string commands requiring shell syntax.
        if use_shell or any(tok in cmd_str for tok in ("|", "&&", "||", ";", ">", "<", "$", "`")):
            cmd_exec = cmd_str
            use_shell = True
        else:
            cmd_exec = shlex.split(cmd_str)
            use_shell = False

    env = os.environ.copy()
    for k, v in (spec.get("env") or {}).items():
        env[str(k)] = str(v)
    env["QA_RUN_DIR"] = str(run_dir)
    env["QA_REPORT_DIR"] = str(run_dir)

    timeout = int(spec.get("timeout_sec", 1800))
    t0 = time.monotonic()
    print(f"[qa-runner] Running {name}: {cmd_display}", flush=True)
    proc: Optional[subprocess.Popen[Any]] = None
    try:
        proc = subprocess.Popen(
            cmd_exec,
            shell=use_shell,
            cwd=str(repo_root),
            env=env,
            start_new_session=True,
        )
        rc = proc.wait(timeout=timeout)
        dur_ms = int((time.monotonic() - t0) * 1000)
        status = "PASS" if rc == 0 else "FAIL"
        print(f"[qa-runner] {name} -> {status} ({dur_ms / 1000.0:.2f}s)", flush=True)
        return {"layer": name, "command": cmd_display, "status": status, "exit_code": rc, "duration_ms": dur_ms}
    except subprocess.TimeoutExpired:
        if proc is not None:
            _kill_process_group(proc)
        dur_ms = int((time.monotonic() - t0) * 1000)
        print(f"[qa-runner] {name} -> TIMEOUT after {timeout}s", file=sys.stderr, flush=True)
        return {
            "layer": name,
            "command": cmd_display,
            "status": "TIMEOUT",
            "exit_code": 124,
            "duration_ms": dur_ms,
            "error": f"Timed out after {timeout}s (process group terminated)",
        }
    except Exception as exc:
        if proc is not None and proc.poll() is None:
            _kill_process_group(proc)
        dur_ms = int((time.monotonic() - t0) * 1000)
        return {
            "layer": name,
            "command": cmd_display,
            "status": "ERROR",
            "exit_code": 127,
            "duration_ms": dur_ms,
            "error": f"{type(exc).__name__}: {exc}",
        }


def _publish_summary(
    summary: Dict[str, Any],
    *,
    run_summary_path: Path,
    report_dir: Path,
    profile_name: str,
    custom_report: Optional[Path],
) -> None:
    re_env.atomic_write_json(run_summary_path, summary)
    re_env.atomic_write_json(report_dir / f"latest-{profile_name}-summary.json", summary)
    re_env.atomic_write_json(report_dir / "latest-qa-summary.json", summary)
    if custom_report is not None:
        re_env.atomic_write_json(custom_report, summary)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Hardened Zero-Touch QA Engine runner (v2.1)")
    parser.add_argument("--manifest", default="qa-engine.json", help="Path to qa-engine.json manifest")
    parser.add_argument("--profile", default="", help="Named profile (starter, fast, merge, release, or custom)")
    parser.add_argument("--layers", default="", help="Explicit comma-separated layers (overrides profile)")
    parser.add_argument("--fast", action="store_true", help="Append manifest fast_args when available")
    parser.add_argument("--compose-sheets", action="store_true", help="Build exact-dedup area-averaged Contact Sheets")
    parser.add_argument("--report", default="", help="Optional custom output JSON summary path")
    parser.add_argument("--validate-only", action="store_true", help="Strictly validate manifest without running layers")
    args = parser.parse_args(argv)

    manifest_path = Path(args.manifest).resolve()
    if not manifest_path.is_file():
        print(json.dumps({"valid": False, "errors": [f"Manifest not found: {manifest_path}"]}, indent=2), file=sys.stderr)
        return 2

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        print(json.dumps({"valid": False, "errors": [f"Invalid JSON in manifest: {exc}"]}, indent=2), file=sys.stderr)
        return 2

    repo_root = manifest_path.parent
    errors = validate_manifest(manifest, repo_root)
    if errors:
        print(json.dumps({"valid": False, "errors": errors}, indent=2), file=sys.stderr)
        return 2

    profile_arg = args.profile.strip() or (None if args.layers.strip() else "merge")
    try:
        profile_name, selected_layers, profile_cfg = resolve_profile_and_layers(
            manifest, profile=profile_arg, raw_layers=args.layers.strip() or None
        )
    except ValueError as exc:
        print(json.dumps({"valid": False, "errors": [str(exc)]}, indent=2), file=sys.stderr)
        return 2

    if not selected_layers:
        print(json.dumps({"valid": False, "errors": ["Zero layers selected"]}, indent=2), file=sys.stderr)
        return 2

    if args.validate_only:
        print(
            json.dumps(
                {
                    "valid": True,
                    "project": manifest["project"],
                    "platform": manifest["platform"],
                    "profile": profile_name,
                    "selected_layers": selected_layers,
                    "auditor_groups": len(manifest.get("auditor_groups", [])),
                },
                indent=2,
            )
        )
        return 0

    report_dir = (repo_root / manifest.get("report_dir", "dist/qa-reports")).resolve()
    run_id = re_env.make_run_id()
    run_dir = report_dir / "runs" / run_id
    (run_dir / "auditors").mkdir(parents=True, exist_ok=True)
    run_summary_path = run_dir / "summary.json"
    custom_report = Path(args.report).resolve() if args.report else None

    git_ok, head_sha_start, tree_clean_start, git_detail = re_env.inspect_git_state(repo_root)
    envelope = re_env.init_envelope(
        tool="zero-touch-qa",
        project=manifest["project"],
        commit_sha=head_sha_start if git_ok else "",
        tree_clean_start=tree_clean_start,
        run_id=run_id,
    )

    summary: Dict[str, Any] = {
        **envelope,
        "schema_version": "2.1",
        "platform": manifest["platform"],
        "profile": profile_name,
        "fast": bool(args.fast),
        "allow_fast": bool(profile_cfg.get("allow_fast", False)),
        "require_auditors": bool(profile_cfg.get("require_auditors", False)),
        "require_clean_tree": bool(profile_cfg.get("require_clean_tree", True)),
        "manifest_sha256": re_env.sha256_file(manifest_path),
        "run_dir": str(run_dir),
        "auditor_dir": str(run_dir / "auditors"),
        "required_layers": selected_layers,
        "required_auditor_groups": [],
        "git_start_detail": git_detail,
        "passed": False,
        "layers_executed": [],
        "screenshots_discovered": [],
        "contact_sheets": {},
        "auditor_groups": manifest.get("auditor_groups", []),
        "convergence": manifest.get("convergence", {}),
        "errors": [],
    }

    # Fail-closed: publish INCOMPLETE summary BEFORE executing any layer so a crash
    # or timeout NEVER leaves an older PASS summary active as latest!
    _publish_summary(
        summary,
        run_summary_path=run_summary_path,
        report_dir=report_dir,
        profile_name=profile_name,
        custom_report=custom_report,
    )

    results: List[Dict[str, Any]] = []
    all_passed = True
    try:
        for layer_name in selected_layers:
            res = run_layer(layer_name, manifest["layers"][layer_name], repo_root, run_dir, fast=args.fast)
            results.append(res)
            if res["status"] != "PASS" or res["exit_code"] != 0:
                all_passed = False

        screenshots = collect_screenshots_safe(repo_root, report_dir, manifest.get("screenshot_globs", []))
        auditor_groups = manifest.get("auditor_groups", [])
        contact_sheets: Dict[str, List[Dict[str, Any]]] = {}
        required_groups: List[str] = []

        if screenshots and auditor_groups:
            if args.compose_sheets:
                contact_sheets, required_groups = compose_group_contact_sheets(
                    repo_root, run_dir, screenshots, auditor_groups
                )
            else:
                for grp in auditor_groups:
                    pats = [str(p) for p in grp.get("screenshot_patterns") or []]
                    if any(fnmatch.fnmatch(rel, p) or fnmatch.fnmatch(Path(rel).name, p) for rel in screenshots for p in pats):
                        required_groups.append(str(grp["id"]))

        summary["layers_executed"] = results
        summary["screenshots_discovered"] = screenshots
        summary["contact_sheets"] = contact_sheets
        summary["required_auditor_groups"] = required_groups
    except Exception as exc:
        all_passed = False
        summary["layers_executed"] = results
        summary["errors"].append(f"Runner exception: {type(exc).__name__}: {exc}")

    git_ok_end, head_sha_end, tree_clean_end, git_end_detail = re_env.inspect_git_state(repo_root)
    final_status = "PASS" if (all_passed and git_ok and git_ok_end and head_sha_end == head_sha_start) else "FAIL"
    fin_env = re_env.finalize_envelope(
        envelope,
        status=final_status,
        tree_clean_end=tree_clean_end,
        commit_sha_end=head_sha_end if git_ok_end else "",
    )
    summary.update(fin_env)
    summary["git_end_detail"] = git_end_detail
    summary["passed"] = summary["status"] == "PASS"

    _publish_summary(
        summary,
        run_summary_path=run_summary_path,
        report_dir=report_dir,
        profile_name=profile_name,
        custom_report=custom_report,
    )
    print(f"[qa-runner] Summary ({summary['status']}) written to {run_summary_path}", flush=True)
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
