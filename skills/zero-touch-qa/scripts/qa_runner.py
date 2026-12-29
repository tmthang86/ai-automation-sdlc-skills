#!/usr/bin/env python3
"""Hardened Portable Zero-Touch Autonomous QA Engine CLI Runner (v2.2).

Python 3.9+ stdlib only (zero external dependencies).

Hardening guarantees:
  - Strict recursive manifest validation (`additionalProperties: false`, strict
    boolean types so `"allow_fast": "false"` is rejected, safe IDs, repo-contained paths).
  - `--layers` overrides `--profile` consistently with `--help`.
  - Isolated per-run evidence directory (`<report_dir>/runs/<run_id>/`) with
    dedicated `$QA_RUN_DIR/screenshots` harvesting + freshness filter (`mtime >= run_start`)
    so stale screenshots from older commits NEVER satisfy a new run.
  - Serialized latest-summary publication under `fcntl.flock` keyed by latest
    reserved `run_id` per profile (older overlapping runs can NEVER clobber newer ones).
  - Process-group timeout termination monitors the entire PGID (kills surviving
    descendants with SIGKILL even if the group leader exited on SIGTERM).
  - When `require_auditors` is true, requires EVERY non-optional manifest auditor
    group and marks the run `FAIL` if any required group matched 0 fresh screenshots.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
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
from typing import Any, Dict, Iterator, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import contact_sheet as cs  # noqa: E402
import run_envelope as re_env  # noqa: E402

VALID_PLATFORMS = frozenset(
    {
        "web",
        "ios",
        "android",
        "react-native",
        "macos-appkit",
        "macos-swiftui",
        "windows",
        "linux",
        "desktop",
        "electron",
        "tauri",
        "flutter",
        "cli-api",
        "backend-api",
        "library",
        "data-ml",
        "custom",
    }
)
VALID_SEVERITIES = frozenset({"P0", "P1", "P2", "P3"})
SAFE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

TOP_KEYS = frozenset(
    {"schema_version", "project", "platform", "report_dir", "screenshot_globs", "layers", "profiles", "auditor_groups", "mcp_sensors", "convergence"}
)
LAYER_KEYS = frozenset({"description", "command", "shell", "fast_args", "timeout_sec", "env"})
PROFILE_KEYS = frozenset({"layers", "allow_fast", "require_auditors", "require_clean_tree"})
GROUP_KEYS = frozenset({"id", "title", "screenshot_patterns", "optional", "focus_checks"})
CONV_KEYS = frozenset({"max_iterations", "fail_on_severities", "require_regression_test_per_bug"})
MCP_KEYS = frozenset({"optional_exploratory_servers", "notes"})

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


def _check_unknown_keys(obj: Dict[str, Any], allowed: frozenset[str], ctx: str, errors: List[str]) -> None:
    extra = sorted(set(obj.keys()) - allowed)
    if extra:
        errors.append(f"{ctx} contains unknown key(s): {extra}")


def _check_optional_bool(obj: Dict[str, Any], key: str, ctx: str, errors: List[str]) -> None:
    if key in obj and not isinstance(obj[key], bool):
        errors.append(f"{ctx}.{key} must be a boolean, got {type(obj[key]).__name__} ({obj[key]!r})")


def validate_manifest(manifest: Any, repo_root: Path) -> List[str]:
    """Strict recursive stdlib contract validator for qa-engine.json."""
    errors: List[str] = []
    if not isinstance(manifest, dict):
        return ["Manifest root must be a JSON object"]

    _check_unknown_keys(manifest, TOP_KEYS, "manifest", errors)
    for req_key in ("schema_version", "project", "platform", "layers"):
        if req_key not in manifest:
            errors.append(f"Missing required top-level key: '{req_key}'")

    if not isinstance(manifest.get("schema_version"), str) or not str(manifest.get("schema_version")).strip():
        errors.append("'schema_version' must be a non-empty string")
    if not isinstance(manifest.get("project"), str) or not str(manifest.get("project")).strip():
        errors.append("'project' must be a non-empty string")

    plat = manifest.get("platform")
    if not isinstance(plat, str) or plat not in VALID_PLATFORMS:
        errors.append(f"Invalid platform {plat!r}; allowed: {sorted(VALID_PLATFORMS)}")

    repo_real = Path(os.path.realpath(str(repo_root)))
    report_dir_raw = manifest.get("report_dir", "dist/qa-reports")
    if not isinstance(report_dir_raw, str) or not report_dir_raw.strip():
        errors.append("'report_dir' must be a non-empty relative path string")
    elif Path(report_dir_raw).is_absolute():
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
                errors.append(f"Invalid layer name {lname!r}")
            if not isinstance(lspec, dict):
                errors.append(f"Layer '{lname}' must be an object")
                continue
            _check_unknown_keys(lspec, LAYER_KEYS, f"layers.{lname}", errors)
            _check_optional_bool(lspec, "shell", f"layers.{lname}", errors)
            if "description" in lspec and not isinstance(lspec["description"], str):
                errors.append(f"Layer '{lname}'.description must be a string")
            cmd = lspec.get("command")
            if isinstance(cmd, str):
                if not cmd.strip():
                    errors.append(f"Layer '{lname}' has empty 'command' string")
            elif isinstance(cmd, list):
                if not cmd or not all(isinstance(x, str) and x.strip() for x in cmd):
                    errors.append(f"Layer '{lname}' array 'command' must contain non-empty strings")
            else:
                errors.append(f"Layer '{lname}' missing valid 'command' (string or argv array)")
            if "fast_args" in lspec:
                fa = lspec["fast_args"]
                if not isinstance(fa, str) and not (isinstance(fa, list) and all(isinstance(x, str) for x in fa)):
                    errors.append(f"Layer '{lname}'.fast_args must be a string or array of strings")
            if "timeout_sec" in lspec:
                tsec = lspec["timeout_sec"]
                if not isinstance(tsec, int) or isinstance(tsec, bool) or tsec < 1:
                    errors.append(f"Layer '{lname}'.timeout_sec must be an integer >= 1")
            if "env" in lspec:
                env_map = lspec["env"]
                if not isinstance(env_map, dict) or not all(
                    isinstance(k, str) and isinstance(v, str) for k, v in env_map.items()
                ):
                    errors.append(f"Layer '{lname}'.env must map strings to strings")

    if "profiles" in manifest:
        profiles = manifest["profiles"]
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
                _check_unknown_keys(pspec, PROFILE_KEYS, f"profiles.{pname}", errors)
                _check_optional_bool(pspec, "allow_fast", f"profiles.{pname}", errors)
                _check_optional_bool(pspec, "require_auditors", f"profiles.{pname}", errors)
                _check_optional_bool(pspec, "require_clean_tree", f"profiles.{pname}", errors)
                pl = pspec.get("layers")
                if not isinstance(pl, list) or not pl or not all(isinstance(item, str) and item.strip() for item in pl):
                    errors.append(f"Profile '{pname}' must define a non-empty 'layers' array of strings")
                else:
                    for item in pl:
                        mapped = LAYER_ALIASES.get(item.lower(), item)
                        if mapped not in layer_names:
                            errors.append(f"Profile '{pname}' references undefined layer '{item}'")

    groups = manifest.get("auditor_groups", []) if "auditor_groups" in manifest else []
    if "auditor_groups" in manifest and not isinstance(manifest["auditor_groups"], list):
        errors.append("'auditor_groups' must be an array")
    else:
        seen_ids: set[str] = set()
        for idx, grp in enumerate(groups):
            if not isinstance(grp, dict):
                errors.append(f"auditor_groups[{idx}] must be an object")
                continue
            _check_unknown_keys(grp, GROUP_KEYS, f"auditor_groups[{idx}]", errors)
            _check_optional_bool(grp, "optional", f"auditor_groups[{idx}]", errors)
            gid = grp.get("id")
            if not isinstance(gid, str) or not SAFE_ID_RE.match(gid):
                errors.append(f"Invalid auditor group id {gid!r}")
            elif gid in seen_ids:
                errors.append(f"Duplicate auditor group id: {gid!r}")
            else:
                seen_ids.add(gid)
            if not isinstance(grp.get("title"), str) or not str(grp.get("title")).strip():
                errors.append(f"Auditor group {gid!r} missing non-empty 'title'")
            pats = grp.get("screenshot_patterns")
            if not isinstance(pats, list) or not pats or not all(isinstance(p, str) and p.strip() for p in pats):
                errors.append(f"Auditor group {gid!r} must have non-empty 'screenshot_patterns'")
            if "focus_checks" in grp:
                fc = grp["focus_checks"]
                if not isinstance(fc, list) or not all(isinstance(x, str) and x.strip() for x in fc):
                    errors.append(f"Auditor group {gid!r}.focus_checks must be an array of non-empty strings")

    if "mcp_sensors" in manifest:
        mcp_cfg = manifest["mcp_sensors"]
        if not isinstance(mcp_cfg, dict):
            errors.append("'mcp_sensors' must be an object")
        else:
            _check_unknown_keys(mcp_cfg, MCP_KEYS, "mcp_sensors", errors)
            if "notes" in mcp_cfg and not isinstance(mcp_cfg["notes"], str):
                errors.append("mcp_sensors.notes must be a string")
            if "optional_exploratory_servers" in mcp_cfg:
                srvs = mcp_cfg["optional_exploratory_servers"]
                if not isinstance(srvs, list) or not all(isinstance(x, str) and x.strip() for x in srvs):
                    errors.append("mcp_sensors.optional_exploratory_servers must be an array of non-empty strings")

    if "convergence" in manifest:
        conv = manifest["convergence"]
        if not isinstance(conv, dict):
            errors.append("'convergence' must be an object")
        else:
            _check_unknown_keys(conv, CONV_KEYS, "convergence", errors)
            _check_optional_bool(conv, "require_regression_test_per_bug", "convergence", errors)
            if "max_iterations" in conv:
                mi = conv["max_iterations"]
                if not isinstance(mi, int) or isinstance(mi, bool) or mi < 1:
                    errors.append("convergence.max_iterations must be an integer >= 1")
            if "fail_on_severities" in conv:
                sevs = conv["fail_on_severities"]
                if not isinstance(sevs, list) or not sevs or not all(isinstance(s, str) and s in VALID_SEVERITIES for s in sevs):
                    errors.append(f"convergence.fail_on_severities must be a non-empty subset of {sorted(VALID_SEVERITIES)}")

    return errors


def resolve_profile_and_layers(
    manifest: Dict[str, Any],
    *,
    profile: Optional[str],
    raw_layers: Optional[str],
) -> Tuple[str, List[str], Dict[str, Any]]:
    """Resolve profile settings; explicit `--layers` ALWAYS overrides profile layers."""
    manifest_layers = manifest["layers"]
    profiles = manifest.get("profiles") or {}

    prof_name = profile or ("custom" if raw_layers else "merge")
    if prof_name in profiles:
        p_cfg = dict(profiles[prof_name])
        default_layers = [LAYER_ALIASES.get(str(x).lower(), str(x)) for x in p_cfg["layers"]]
    elif prof_name == "fast":
        default_layers = [n for n in ("spec_gate", "l1_invariants", "regression_gate") if n in manifest_layers] or list(manifest_layers.keys())[:1]
        p_cfg = {"layers": default_layers, "allow_fast": True, "require_auditors": False, "require_clean_tree": False}
    elif prof_name in ("merge", "release", "starter", "custom"):
        default_layers = [n for n in DEFAULT_ORDER if n in manifest_layers]
        default_layers += [n for n in manifest_layers if n not in default_layers]
        p_cfg = {
            "layers": default_layers,
            "allow_fast": prof_name == "starter",
            "require_auditors": bool(manifest.get("auditor_groups")) and prof_name in ("merge", "release"),
            "require_clean_tree": prof_name in ("merge", "release"),
        }
    else:
        raise ValueError(f"Unknown profile '{prof_name}'. Defined: {', '.join(sorted(profiles.keys())) or 'starter, fast, merge, release'}")

    if raw_layers:
        tokens = [t.strip().lower() for t in raw_layers.split(",") if t.strip()]
        if "all" in tokens:
            selected = [n for n in DEFAULT_ORDER if n in manifest_layers]
            selected += [n for n in manifest_layers if n not in selected]
        else:
            selected = []
            for tok in tokens:
                mapped = LAYER_ALIASES.get(tok, tok)
                if mapped not in manifest_layers:
                    raise ValueError(f"Layer '{tok}' not defined in manifest. Available: {', '.join(manifest_layers.keys())}")
                if mapped not in selected:
                    selected.append(mapped)
        # Explicit --layers run publishes under 'custom' so it never masquerades as a full profile report!
        return "custom", selected, {**p_cfg, "layers": selected}

    # Deduplicate while preserving order
    dedup_layers: List[str] = []
    for l in default_layers:
        if l not in dedup_layers:
            dedup_layers.append(l)
    return prof_name, dedup_layers, p_cfg


def collect_screenshots_safe(
    repo_root: Path,
    report_dir: Path,
    run_dir: Path,
    patterns: List[str],
    *,
    fresh_since_ts: Optional[float] = None,
) -> List[str]:
    """Collect fresh PNGs from `$QA_RUN_DIR/screenshots` AND repo-contained `screenshot_globs`."""
    repo_real = Path(os.path.realpath(str(repo_root)))
    report_real = Path(os.path.realpath(str(report_dir)))
    run_shots_real = Path(os.path.realpath(str(run_dir / "screenshots")))
    found: set[str] = set()

    # 1. Preferred: screenshots written directly into this isolated run's `$QA_RUN_DIR/screenshots`!
    if run_shots_real.is_dir():
        for p in sorted(run_shots_real.rglob("*.png")):
            if p.is_file():
                real_p = Path(os.path.realpath(str(p)))
                if not _is_within(real_p, run_shots_real):
                    continue
                if fresh_since_ts is not None and real_p.stat().st_mtime < fresh_since_ts:
                    continue
                found.add(str(real_p.relative_to(repo_real)))

    # 2. Repo-level screenshot_globs (must stay inside repo, outside report_dir, and be fresh if fresh_since_ts set).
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
                continue
            if _is_within(real_p, report_real):
                continue
            if fresh_since_ts is not None and real_p.stat().st_mtime < fresh_since_ts:
                continue  # Strict mtime >= run_start: reject stale screenshots from older commits!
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
) -> Tuple[Dict[str, List[Dict[str, Any]]], Dict[str, List[str]]]:
    """Compose area-averaged exact-dedup Contact Sheets per specialist group."""
    sheets_dir = run_dir / "contact-sheets"
    sheets_dir.mkdir(parents=True, exist_ok=True)
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    matched_by_group: Dict[str, List[str]] = {}

    for group in auditor_groups:
        gid = str(group["id"])
        pats = [str(p) for p in group.get("screenshot_patterns") or []]
        matched: List[Path] = []
        matched_rels: List[str] = []
        for rel in screenshots:
            name = Path(rel).name
            if any(fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(name, pat) for pat in pats):
                p = (repo_root / rel).resolve()
                if p.is_file():
                    matched.append(p)
                    matched_rels.append(rel)
        matched_by_group[gid] = matched_rels
        if not matched:
            grouped[gid] = []
            continue

        group_sheets: List[Dict[str, Any]] = []
        for chunk_idx in range(0, len(matched), max_tiles_per_sheet):
            chunk = matched[chunk_idx : chunk_idx + max_tiles_per_sheet]
            tiles = [(p.stem[:24], p) for p in chunk]
            sheet_idx = (chunk_idx // max_tiles_per_sheet) + 1
            out_png = sheets_dir / f"{gid}-sheet-{sheet_idx}.png"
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

    return grouped, matched_by_group


def _pgid_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _kill_process_group(proc: subprocess.Popen[Any]) -> None:
    """Terminate the entire process group, waiting for ALL descendants before sending SIGKILL."""
    pgid = proc.pid
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except Exception:
        proc.terminate()

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if proc.poll() is not None and not _pgid_alive(pgid):
            return
        time.sleep(0.05)

    # Always SIGKILL the entire PGID if leader OR any child descendant survived SIGTERM.
    if _pgid_alive(pgid):
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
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
    env["QA_SCREENSHOT_DIR"] = str(run_dir / "screenshots")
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


@contextlib.contextmanager
def _publish_lock(report_dir: Path) -> Iterator[None]:
    report_dir.mkdir(parents=True, exist_ok=True)
    lock_path = report_dir / ".publish.lock"
    with lock_path.open("a+", encoding="utf-8") as lfh:
        fcntl.flock(lfh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)


def _is_managed_latest_path(custom_report: Path, report_dir: Path) -> bool:
    """Detect whether custom_report targets any managed latest-*-summary.json or .latest-runs.json file."""
    rdir_real = Path(os.path.realpath(str(report_dir)))
    cust_real = Path(os.path.realpath(str(custom_report)))
    if cust_real.parent != rdir_real:
        return False
    name = cust_real.name
    return name == ".latest-runs.json" or (name.startswith("latest-") and name.endswith("-summary.json"))


def _publish_summary_serialized(
    summary: Dict[str, Any],
    *,
    run_summary_path: Path,
    report_dir: Path,
    profile_name: str,
    custom_report: Optional[Path],
    claim_latest: bool,
) -> None:
    """Serialize latest-pointer publication so overlapping older runs NEVER overwrite newer ones."""
    re_env.atomic_write_json(run_summary_path, summary)

    run_id = summary["run_id"]
    with _publish_lock(report_dir):
        idx_path = report_dir / ".latest-runs.json"
        idx: Dict[str, str] = {}
        if idx_path.is_file():
            try:
                raw = json.loads(idx_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    idx = {str(k): str(v) for k, v in raw.items()}
            except Exception:
                idx = {}

        if claim_latest:
            idx[profile_name] = run_id
            idx["__qa__"] = run_id
            re_env.atomic_write_json(idx_path, idx)

        if idx.get(profile_name) == run_id:
            re_env.atomic_write_json(report_dir / f"latest-{profile_name}-summary.json", summary)
        if idx.get("__qa__") == run_id:
            re_env.atomic_write_json(report_dir / "latest-qa-summary.json", summary)

        if custom_report is not None:
            # If custom_report resolves to a managed latest-summary file, obey the locked ownership check!
            if _is_managed_latest_path(custom_report, report_dir):
                cust_real = Path(os.path.realpath(str(custom_report)))
                if cust_real.name == "latest-qa-summary.json":
                    if idx.get("__qa__") == run_id:
                        re_env.atomic_write_json(cust_real, summary)
                elif cust_real.name == f"latest-{profile_name}-summary.json":
                    if idx.get(profile_name) == run_id:
                        re_env.atomic_write_json(cust_real, summary)
            else:
                re_env.atomic_write_json(custom_report, summary)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Hardened Zero-Touch QA Engine runner (v2.2)")
    parser.add_argument("--manifest", default="qa-engine.json", help="Path to qa-engine.json manifest")
    parser.add_argument("--profile", default="", help="Named profile (starter, fast, merge, release, or custom)")
    parser.add_argument("--layers", default="", help="Explicit comma-separated layers (overrides profile)")
    parser.add_argument("--fast", action="store_true", help="Append manifest fast_args when available")
    parser.add_argument("--compose-sheets", action="store_true", help="Build exact-dedup area-averaged Contact Sheets")
    parser.add_argument("--allow-stale-screenshots", action="store_true", help="Allow harvesting PNGs older than run start")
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

    try:
        profile_name, selected_layers, profile_cfg = resolve_profile_and_layers(
            manifest,
            profile=args.profile.strip() or None,
            raw_layers=args.layers.strip() or None,
        )
    except ValueError as exc:
        print(json.dumps({"valid": False, "errors": [str(exc)]}, indent=2), file=sys.stderr)
        return 2

    if not selected_layers:
        print(json.dumps({"valid": False, "errors": ["Zero layers selected"]}, indent=2), file=sys.stderr)
        return 2

    if args.allow_stale_screenshots and profile_name in ("merge", "release"):
        print(
            json.dumps(
                {
                    "valid": False,
                    "errors": [f"--allow-stale-screenshots is forbidden for authoritative profile '{profile_name}'"],
                },
                indent=2,
            ),
            file=sys.stderr,
        )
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
    (run_dir / "screenshots").mkdir(parents=True, exist_ok=True)
    run_summary_path = run_dir / "summary.json"
    custom_report = Path(args.report).resolve() if args.report else None
    if custom_report is not None and _is_managed_latest_path(custom_report, report_dir):
        print(
            json.dumps(
                {
                    "valid": False,
                    "errors": [
                        f"--report cannot target managed latest-summary file {custom_report.name}; "
                        f"qa_runner publishes managed summaries automatically under lock."
                    ],
                },
                indent=2,
            ),
            file=sys.stderr,
        )
        return 2
    run_wall_start = time.time()

    git_ok, head_sha_start, tree_clean_start, git_detail = re_env.inspect_git_state(repo_root)
    envelope = re_env.init_envelope(
        tool="zero-touch-qa",
        project=manifest["project"],
        commit_sha=head_sha_start if git_ok else "",
        tree_clean_start=tree_clean_start,
        run_id=run_id,
    )

    require_auditors = bool(profile_cfg.get("require_auditors", False))
    auditor_groups = manifest.get("auditor_groups", [])
    expected_required_groups = (
        [str(g["id"]) for g in auditor_groups if not g.get("optional", False)]
        if require_auditors
        else []
    )

    summary: Dict[str, Any] = {
        **envelope,
        "schema_version": "2.2",
        "platform": manifest["platform"],
        "profile": profile_name,
        "fast": bool(args.fast),
        "allow_stale_screenshots": bool(args.allow_stale_screenshots),
        "allow_fast": bool(profile_cfg.get("allow_fast", False)),
        "require_auditors": require_auditors,
        "require_clean_tree": bool(profile_cfg.get("require_clean_tree", True)),
        "manifest_sha256": re_env.sha256_file(manifest_path),
        "run_dir": str(run_dir),
        "auditor_dir": str(run_dir / "auditors"),
        "required_layers": selected_layers,
        "required_auditor_groups": expected_required_groups,
        "git_start_detail": git_detail,
        "passed": False,
        "layers_executed": [],
        "screenshots_discovered": [],
        "contact_sheets": {},
        "auditor_groups": auditor_groups,
        "convergence": manifest.get("convergence", {}),
        "errors": [],
    }

    _publish_summary_serialized(
        summary,
        run_summary_path=run_summary_path,
        report_dir=report_dir,
        profile_name=profile_name,
        custom_report=custom_report,
        claim_latest=True,
    )

    results: List[Dict[str, Any]] = []
    all_passed = True
    try:
        for layer_name in selected_layers:
            res = run_layer(layer_name, manifest["layers"][layer_name], repo_root, run_dir, fast=args.fast)
            results.append(res)
            if res["status"] != "PASS" or res["exit_code"] != 0:
                all_passed = False

        screenshots = collect_screenshots_safe(
            repo_root,
            report_dir,
            run_dir,
            manifest.get("screenshot_globs", []),
            fresh_since_ts=None if args.allow_stale_screenshots else run_wall_start,
        )
        contact_sheets: Dict[str, List[Dict[str, Any]]] = {}
        matched_by_group: Dict[str, List[str]] = {}

        if auditor_groups:
            if args.compose_sheets and screenshots:
                contact_sheets, matched_by_group = compose_group_contact_sheets(
                    repo_root, run_dir, screenshots, auditor_groups
                )
            else:
                for grp in auditor_groups:
                    gid = str(grp["id"])
                    pats = [str(p) for p in grp.get("screenshot_patterns") or []]
                    matched_by_group[gid] = [
                        rel for rel in screenshots if any(fnmatch.fnmatch(rel, p) or fnmatch.fnmatch(Path(rel).name, p) for p in pats)
                    ]

            # When auditors are required, EVERY non-optional group MUST have >= 1 fresh screenshot!
            if require_auditors:
                missing_visual = [gid for gid in expected_required_groups if not matched_by_group.get(gid)]
                if missing_visual:
                    all_passed = False
                    summary["errors"].append(
                        f"missing_required_screenshots: required auditor group(s) matched 0 fresh screenshots: {missing_visual}"
                    )

        summary["layers_executed"] = results
        summary["screenshots_discovered"] = screenshots
        summary["contact_sheets"] = contact_sheets
        summary["matched_screenshots_by_group"] = matched_by_group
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

    _publish_summary_serialized(
        summary,
        run_summary_path=run_summary_path,
        report_dir=report_dir,
        profile_name=profile_name,
        custom_report=custom_report,
        claim_latest=False,
    )
    print(f"[qa-runner] Summary ({summary['status']}) written to {run_summary_path}", flush=True)
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
