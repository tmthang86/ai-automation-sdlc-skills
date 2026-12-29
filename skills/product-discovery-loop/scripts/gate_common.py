#!/usr/bin/env python3
"""Hardened Layer-0 Gate, Locked Run Reservation, Surface Rotation Cursor, and
Anti-Spam Inbox helper for `product-discovery-loop` (v2.2).

Python 3.9+ stdlib only (zero external dependencies).

Hardening guarantees:
  - Fail-closed (`EXIT_FAIL_CLOSED = 2`) on corrupt state JSON, missing quota
    (unless explicit `--no-quota-check`), unknown/`>= 95%` quota, unavailable
    git repo, or unhealthy staging healthcheck.
  - Exclusive `fcntl.flock` lock around `acquire-run`, `finalize-run`,
    `next-slot --advance`, and `mark-triaged` prevents concurrent double-runs
    and counter clobbering.
  - Run reservation (`acquire-run` -> `finalize-run`) records gate's exact
    `head_sha` and `weekly_due` so clean runs (0 untriaged findings) ALWAYS
    advance cooldown/SHA/weekly timestamps -> genuine 0-token idle days!
  - Exact prefix normalization on `watch_paths` (never `lstrip("./")`, so
    `.github/` and `.discovery/` match reliably; `.` matches whole repo) using
    `git diff -z`.
  - Distinct-`run_id` recurrence counting with 30-day held-item expiration,
    transactional weekly enhancement cap enforcement, and latest-decision
    Taste Memory resolution (supports `**REJECTED**`, `REJECTED (reason)`, and
    later `APPROVED` overrides).

Exit codes for `check` / `acquire-run`:
  0  -> RUN
  10 -> SKIP cleanly (no delta, cooldown active, daily cap, or active run lock)
  2  -> FAIL-CLOSED (corrupt state, missing/unknown/>=95% quota, git unavailable, env unhealthy)
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import run_envelope as re_env  # noqa: E402

EXIT_RUN = 0
EXIT_SKIP = 10
EXIT_FAIL_CLOSED = 2

ALL_LENSES: Tuple[str, ...] = ("bug", "uiux", "hygiene", "enhancement")
DEFAULT_RESERVATION_TTL_SEC = 3600.0
DEFAULT_HELD_EXPIRY_DAYS = 30.0


class StateCorruptError(RuntimeError):
    """Raised when a required JSON state file exists but cannot be parsed."""


def _utc_now(now_ts: Optional[float] = None) -> float:
    return time.time() if now_ts is None else float(now_ts)


def _utc_date(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).strftime("%Y-%m-%d")


def _iso_utc(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso_ts(raw: Any) -> Optional[float]:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    if not isinstance(raw, str) or not raw.strip():
        return None
    s = raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        return dt.datetime.fromisoformat(s).timestamp()
    except ValueError:
        return None


def load_json_dict_strict(path: Path) -> Dict[str, Any]:
    """Return {} only when the file does not exist; raise StateCorruptError if unreadable/corrupt."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise StateCorruptError(f"Corrupt JSON in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise StateCorruptError(f"State file {path} must contain a JSON object")
    return data


def atomic_write_json(path: Path, data: Any) -> None:
    re_env.atomic_write_json(path, data)


@contextlib.contextmanager
def file_lock(target_file: Path) -> Iterator[None]:
    target_file.parent.mkdir(parents=True, exist_ok=True)
    lock_path = target_file.parent / f".{target_file.name}.lock"
    with lock_path.open("a+", encoding="utf-8") as lfh:
        fcntl.flock(lfh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)


def compute_allowed_lenses(
    quota_raw: Optional[Any],
    *,
    no_quota_check: bool = False,
) -> Tuple[List[str], str]:
    """Fail-closed quota shedding ladder."""
    if no_quota_check:
        return list(ALL_LENSES), "quota_check_disabled"

    if quota_raw is None or (isinstance(quota_raw, str) and not quota_raw.strip()):
        return [], "quota_missing_fail_closed"

    if isinstance(quota_raw, str):
        low = quota_raw.strip().lower()
        if low in ("unknown", "err", "error", "unavailable", "nan"):
            return [], "quota_unknown_fail_closed"
        try:
            q = float(low.rstrip("%"))
        except ValueError:
            return [], "quota_unknown_fail_closed"
    elif isinstance(quota_raw, (int, float)) and not isinstance(quota_raw, bool):
        q = float(quota_raw)
    else:
        return [], "quota_unknown_fail_closed"

    if q < 0.0 or q != q:
        return [], "quota_unknown_fail_closed"
    if q >= 95.0:
        return [], "quota_hard_stop"
    if q >= 90.0:
        return ["bug"], "shed_to_p0_p1_only"
    if q >= 80.0:
        return ["bug", "hygiene"], "shed_visual_and_enhancement"
    if q >= 70.0:
        return ["bug", "uiux", "hygiene"], "shed_enhancement"
    return list(ALL_LENSES), "quota_healthy"


def _normalize_watch_prefix(raw: str) -> str:
    """Normalize a repo-relative watch prefix without corrupting dot-directories like `.github/`."""
    p = raw.strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    p = p.rstrip("/")
    return "" if p in ("", ".") else p


def _matches_watch_paths(rel_path: str, watch_paths: List[str]) -> bool:
    if not watch_paths:
        return True
    norm_file = rel_path.replace("\\", "/")
    while norm_file.startswith("./"):
        norm_file = norm_file[2:]
    for raw_wp in watch_paths:
        wp = _normalize_watch_prefix(raw_wp)
        if wp == "":  # "." or "./" watches whole repo
            return True
        if norm_file == wp or norm_file.startswith(wp + "/"):
            return True
    return False


def inspect_git_delta(
    repo: Path,
    *,
    last_sha: str,
    watch_paths: List[str],
    ref: str = "HEAD",
) -> Dict[str, Any]:
    try:
        r_head = subprocess.run(["git", "-C", str(repo), "rev-parse", ref], capture_output=True, text=True, timeout=10)
    except Exception:
        return {"git_available": False, "head_sha": "", "changed_files": [], "matched_files": []}

    if r_head.returncode != 0 or not r_head.stdout.strip():
        return {"git_available": False, "head_sha": "", "changed_files": [], "matched_files": []}

    head_sha = r_head.stdout.strip()
    if not last_sha:
        return {
            "git_available": True,
            "head_sha": head_sha,
            "changed_files": ["<initial-run>"],
            "matched_files": ["<initial-run>"],
            "is_initial": True,
        }

    if last_sha == head_sha:
        return {
            "git_available": True,
            "head_sha": head_sha,
            "changed_files": [],
            "matched_files": [],
            "is_initial": False,
        }

    r_diff = subprocess.run(
        ["git", "-C", str(repo), "diff", "--name-only", "-z", f"{last_sha}..{head_sha}"],
        capture_output=True,
        timeout=10,
    )
    if r_diff.returncode != 0:
        return {
            "git_available": True,
            "head_sha": head_sha,
            "changed_files": ["<history-rewritten>"],
            "matched_files": ["<history-rewritten>"],
            "is_initial": False,
        }

    changed = [item.decode("utf-8", errors="replace") for item in r_diff.stdout.split(b"\x00") if item]
    matched = [f for f in changed if _matches_watch_paths(f, watch_paths)]
    return {
        "git_available": True,
        "head_sha": head_sha,
        "changed_files": changed[:200],
        "matched_files": matched[:200],
        "is_initial": False,
    }


def check_health_url(url: str, *, timeout_sec: float = 5.0) -> Tuple[bool, str]:
    req = urllib.request.Request(url, method="GET", headers={"User-Agent": "product-discovery-loop/2.2"})
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            code = getattr(resp, "status", 200)
            return (200 <= int(code) < 400), f"http_{code}"
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        return False, f"http_{code}"
    except Exception as exc:
        return False, f"unreachable:{type(exc).__name__}"


def evaluate_gate(
    *,
    repo: Path,
    state_file: Path,
    watch_paths: Optional[List[str]] = None,
    cooldown_hours: float = 12.0,
    weekly_days: float = 7.0,
    max_runs_per_day: int = 3,
    quota_raw: Optional[Any] = None,
    no_quota_check: bool = False,
    healthcheck_url: Optional[str] = None,
    health_timeout: float = 5.0,
    force: bool = False,
    now_ts: Optional[float] = None,
) -> Tuple[int, Dict[str, Any]]:
    now = _utc_now(now_ts)
    today = _utc_date(now)

    allowed_lenses, quota_status = compute_allowed_lenses(quota_raw, no_quota_check=no_quota_check)
    if not allowed_lenses:
        return EXIT_FAIL_CLOSED, {
            "should_run": False,
            "reason": quota_status,
            "allowed_lenses": [],
            "quota_status": quota_status,
            "ts": _iso_utc(now),
        }

    try:
        state = load_json_dict_strict(state_file)
    except StateCorruptError as exc:
        return EXIT_FAIL_CLOSED, {
            "should_run": False,
            "reason": "state_corrupt_fail_closed",
            "error": str(exc),
            "allowed_lenses": [],
            "ts": _iso_utc(now),
        }

    # Prevent overlapping concurrent runs via bounded reservation check.
    active_res = state.get("active_reservation")
    if isinstance(active_res, dict) and float(active_res.get("expires_at") or 0.0) > now:
        return EXIT_SKIP, {
            "should_run": False,
            "reason": "run_already_active",
            "active_run_id": active_res.get("run_id"),
            "expires_at": active_res.get("expires_at"),
            "ts": _iso_utc(now),
        }

    daily_runs = state.get("daily_runs") if isinstance(state.get("daily_runs"), dict) else {}
    today_runs = int(daily_runs.get(today, 0) or 0)
    if not force and max_runs_per_day > 0 and today_runs >= max_runs_per_day:
        return EXIT_SKIP, {
            "should_run": False,
            "reason": "daily_cap_reached",
            "today_runs": today_runs,
            "max_runs_per_day": max_runs_per_day,
            "allowed_lenses": allowed_lenses,
            "ts": _iso_utc(now),
        }

    last_sha = str(state.get("last_sha") or "")
    last_run_ts = float(state.get("last_run_ts") or 0.0)
    last_weekly_ts = float(state.get("last_weekly_ts") or 0.0)

    delta = inspect_git_delta(repo, last_sha=last_sha, watch_paths=watch_paths or [])
    if not delta.get("git_available"):
        return EXIT_FAIL_CLOSED, {
            "should_run": False,
            "reason": "git_unavailable_fail_closed",
            "repo": str(repo),
            "ts": _iso_utc(now),
        }

    has_diff = bool(delta.get("matched_files"))
    raw_weekly_due = weekly_days > 0 and (last_weekly_ts <= 0.0 or (now - last_weekly_ts) >= weekly_days * 86400.0)
    weekly_due = raw_weekly_due and ("enhancement" in allowed_lenses)
    cooldown_ok = last_run_ts <= 0.0 or (now - last_run_ts) >= cooldown_hours * 3600.0

    trigger_reason = ""
    if force:
        trigger_reason = "manual_force"
    elif has_diff and cooldown_ok:
        trigger_reason = "diff_changed"
    elif weekly_due and cooldown_ok:
        trigger_reason = "weekly_cadence"
    elif has_diff and not cooldown_ok:
        return EXIT_SKIP, {
            "should_run": False,
            "reason": "cooldown_active",
            "hours_since_last_run": round((now - last_run_ts) / 3600.0, 2),
            "cooldown_hours": cooldown_hours,
            "head_sha": delta["head_sha"],
            "last_sha": last_sha,
            "matched_files": delta["matched_files"],
            "allowed_lenses": allowed_lenses,
            "ts": _iso_utc(now),
        }
    else:
        return EXIT_SKIP, {
            "should_run": False,
            "reason": "no_delta",
            "head_sha": delta["head_sha"],
            "last_sha": last_sha,
            "allowed_lenses": allowed_lenses,
            "ts": _iso_utc(now),
        }

    health_detail = "skipped"
    if healthcheck_url:
        healthy, health_detail = check_health_url(healthcheck_url, timeout_sec=health_timeout)
        if not healthy:
            return EXIT_FAIL_CLOSED, {
                "should_run": False,
                "reason": "env_unhealthy",
                "healthcheck_url": healthcheck_url,
                "health_detail": health_detail,
                "head_sha": delta["head_sha"],
                "ts": _iso_utc(now),
            }

    return EXIT_RUN, {
        "should_run": True,
        "reason": trigger_reason,
        "weekly_due": weekly_due,
        "allowed_lenses": allowed_lenses,
        "quota_status": quota_status,
        "health_detail": health_detail,
        "today_runs": today_runs,
        "head_sha": delta["head_sha"],
        "last_sha": last_sha,
        "matched_files": delta["matched_files"],
        "changed_files_count": len(delta["changed_files"]),
        "ts": _iso_utc(now),
    }


def acquire_run(
    *,
    repo: Path,
    state_file: Path,
    reservation_ttl_sec: float = DEFAULT_RESERVATION_TTL_SEC,
    now_ts: Optional[float] = None,
    **gate_kwargs: Any,
) -> Tuple[int, Dict[str, Any]]:
    """Atomically evaluate gate under flock and reserve a run_id to prevent concurrent double-runs."""
    with file_lock(state_file):
        code, payload = evaluate_gate(repo=repo, state_file=state_file, now_ts=now_ts, **gate_kwargs)
        if code != EXIT_RUN:
            return code, payload
        now = _utc_now(now_ts)
        run_id = re_env.make_run_id()
        state = load_json_dict_strict(state_file)
        allowed_lenses = list(payload.get("allowed_lenses") or [])
        effective_weekly_due = bool(payload.get("weekly_due") and "enhancement" in allowed_lenses)
        state["active_reservation"] = {
            "run_id": run_id,
            "head_sha": payload["head_sha"],
            "weekly_due": effective_weekly_due,
            "allowed_lenses": allowed_lenses,
            "reserved_at": now,
            "expires_at": now + float(reservation_ttl_sec),
        }
        atomic_write_json(state_file, state)
        payload["run_id"] = run_id
        payload["weekly_due"] = effective_weekly_due
        return EXIT_RUN, payload


def release_reservation(state_file: Path, *, run_id: str) -> Dict[str, Any]:
    """Release an active reservation without mutating scheduling state (used by dry-run)."""
    if not run_id or not run_id.strip():
        raise ValueError("release_reservation requires a non-empty run_id")
    with file_lock(state_file):
        state = load_json_dict_strict(state_file)
        res = state.get("active_reservation")
        if not isinstance(res, dict) or res.get("run_id") != run_id:
            active_id = res.get("run_id") if isinstance(res, dict) else None
            raise ValueError(f"Active reservation mismatch: expected {active_id!r}, got {run_id!r}")
        state.pop("active_reservation", None)
        atomic_write_json(state_file, state)
        return {"released": True, "run_id": run_id}


def finalize_run(
    state_file: Path,
    *,
    run_id: str = "",
    head_sha: str = "",
    mode: str = "full",
    outcome: str = "completed",
    mark_weekly: Optional[bool] = None,
    allow_unreserved: bool = False,
    now_ts: Optional[float] = None,
) -> Dict[str, Any]:
    """Atomically verify active reservation ownership and record completion."""
    with file_lock(state_file):
        now = _utc_now(now_ts)
        today = _utc_date(now)
        state = load_json_dict_strict(state_file)

        res = state.get("active_reservation") if isinstance(state.get("active_reservation"), dict) else None
        if res is None:
            if not allow_unreserved:
                raise ValueError("No active reservation to finalize (stale/duplicate finalize-run rejected)")
            captured_sha = head_sha
            should_mark_weekly = bool(mark_weekly) if mark_weekly is not None else False
        else:
            active_id = str(res.get("run_id") or "")
            if not run_id or run_id != active_id:
                raise ValueError(
                    f"Reservation ownership mismatch: active run_id={active_id!r}, got {run_id!r} (zero state mutated)"
                )
            res_sha = str(res.get("head_sha") or "")
            if not head_sha or (res_sha and head_sha != res_sha):
                raise ValueError(
                    f"Reservation head_sha required and must match reserved={res_sha!r}, got={head_sha!r} (zero state mutated)"
                )
            res_lenses = res.get("allowed_lenses")
            enhancement_allowed = True if not isinstance(res_lenses, list) else ("enhancement" in res_lenses)
            if mark_weekly is True and not enhancement_allowed:
                raise ValueError(
                    f"Cannot mark weekly enhancement sweep done: reservation {active_id!r} excluded 'enhancement' lens ({res_lenses})"
                )
            captured_sha = res_sha or head_sha
            should_mark_weekly = (
                bool(mark_weekly) if mark_weekly is not None else bool(res.get("weekly_due", False))
            ) and enhancement_allowed
            state.pop("active_reservation", None)

        daily_runs = state.get("daily_runs") if isinstance(state.get("daily_runs"), dict) else {}
        cutoff_date = _utc_date(now - 14 * 86400.0)
        pruned_daily = {k: int(v) for k, v in daily_runs.items() if isinstance(k, str) and k >= cutoff_date}
        pruned_daily[today] = pruned_daily.get(today, 0) + 1
        state["daily_runs"] = pruned_daily
        state["last_run_ts"] = now
        state["last_run_iso"] = _iso_utc(now)
        state["last_mode"] = mode
        state["last_outcome"] = outcome
        state["total_runs"] = int(state.get("total_runs", 0) or 0) + 1

        # Advance last_sha & last_weekly_ts only on completed runs (crashed runs still count toward daily cap & cooldown!).
        if outcome == "completed":
            if captured_sha:
                state["last_sha"] = captured_sha
            if should_mark_weekly:
                state["last_weekly_ts"] = now
                state["last_weekly_iso"] = _iso_utc(now)

        atomic_write_json(state_file, state)
        return state


def parse_matrix_slots(viewports_csv: str, themes_csv: str) -> List[Dict[str, Any]]:
    viewports: List[Dict[str, Any]] = []
    for raw in viewports_csv.split(","):
        item = raw.strip()
        if not item:
            continue
        name, dims = item.split(":", 1) if ":" in item else (item, item)
        w_str, _, h_str = dims.lower().partition("x")
        try:
            w, h = int(w_str), int(h_str)
        except ValueError as exc:
            raise ValueError(f"Invalid viewport spec '{item}'; expected name:WxH") from exc
        viewports.append({"name": name.strip(), "width": w, "height": h})

    themes = [t.strip() for t in themes_csv.split(",") if t.strip()]
    if not viewports or not themes:
        raise ValueError("Both --viewports and --themes must contain at least one entry")

    return [
        {"key": f"{vp['name']}:{th}", "viewport": vp["name"], "width": vp["width"], "height": vp["height"], "theme": th}
        for vp in viewports
        for th in themes
    ]


def select_next_slot(
    state_file: Path,
    *,
    viewports_csv: str,
    themes_csv: str,
    advance: bool = False,
) -> Dict[str, Any]:
    slots = parse_matrix_slots(viewports_csv, themes_csv)
    with file_lock(state_file):
        state = load_json_dict_strict(state_file)
        last_idx = int(state.get("rotation_cursor", -1))
        next_idx = (last_idx + 1) % len(slots)
        counts = dict(state.get("slot_visit_counts") or {})
        slot = dict(slots[next_idx])
        slot["index"] = next_idx
        slot["total_slots"] = len(slots)
        slot["visit_count"] = int(counts.get(slot["key"], 0) or 0)

        if advance:
            state["rotation_cursor"] = next_idx
            counts[slot["key"]] = slot["visit_count"] + 1
            state["slot_visit_counts"] = counts
            atomic_write_json(state_file, state)
            slot["visit_count"] = counts[slot["key"]]
            slot["advanced"] = True
        else:
            slot["advanced"] = False
        return slot


def parse_decisions_memory(decisions_file: Optional[Path]) -> Tuple[List[Dict[str, str]], int]:
    """Parse Taste Memory table, accepting bold/parenthesized statuses and resolving LATEST decision per key."""
    if not decisions_file or not decisions_file.exists():
        return [], 0

    latest_by_key: Dict[str, Dict[str, str]] = {}
    unparsed_rows = 0
    decision_re = re.compile(r"\b(REJECTED|DEFERRED|APPROVED)\b", re.IGNORECASE)

    for raw_ln in decisions_file.read_text(encoding="utf-8", errors="replace").splitlines():
        s = raw_ln.strip()
        if not s.startswith("|") or s.startswith("|---") or s.lower().startswith("| date"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if len(cells) < 5:
            unparsed_rows += 1
            continue
        date_s, topic_raw, issue_s, dec_raw, reason_s = cells[0], cells[1], cells[2], cells[3], cells[4]
        key = topic_raw.strip("`* ").strip()
        m_dec = decision_re.search(dec_raw)
        if not key or not m_dec:
            unparsed_rows += 1
            continue
        latest_by_key[key] = {
            "date": date_s,
            "key": key,
            "issue": issue_s,
            "decision": m_dec.group(1).upper(),
            "reason": reason_s,
        }

    # Suppress ONLY keys whose LATEST owner decision is REJECTED or DEFERRED (if later APPROVED, do NOT suppress!).
    suppressed = [v for v in latest_by_key.values() if v["decision"] in ("REJECTED", "DEFERRED")]
    return suppressed, unparsed_rows


def _append_jsonl_record(path: Path, record: Dict[str, Any]) -> None:
    """Append a single JSONL record safely even when existing file lacks a trailing newline."""
    path.parent.mkdir(parents=True, exist_ok=True)
    needs_nl = False
    if path.exists() and path.stat().st_size > 0:
        with path.open("rb") as rfh:
            rfh.seek(-1, os.SEEK_END)
            needs_nl = rfh.read(1) != b"\n"
    payload = ("\n" if needs_nl else "") + json.dumps(record, ensure_ascii=False) + "\n"
    with path.open("ab") as wfh:
        wfh.write(payload.encode("utf-8"))
        wfh.flush()
        os.fsync(wfh.fileno())


def summarize_untriaged(
    inbox_file: Path,
    *,
    decisions_file: Optional[Path] = None,
    max_enhancements_per_week: int = 3,
    recurrence_window_days: float = DEFAULT_HELD_EXPIRY_DAYS,
    ignore_reservation_id: str = "",
    now_ts: Optional[float] = None,
) -> Dict[str, Any]:
    now = _utc_now(now_ts)
    week_cutoff = now - 7.0 * 86400.0
    rec_cutoff = now - recurrence_window_days * 86400.0

    observations: List[Dict[str, Any]] = []
    seen_obs_ids: Set[str] = set()
    triaged_ids: Set[str] = set()
    enhancements_last_7d = 0
    reservations_by_id: Dict[str, Dict[str, Any]] = {}
    reconciled_res_ids: Set[str] = set()
    malformed_lines = 0
    invalid_timestamp_rows = 0

    if inbox_file.exists():
        for raw_ln in inbox_file.read_text(encoding="utf-8", errors="replace").splitlines():
            s = raw_ln.strip()
            if not s:
                continue
            try:
                row = json.loads(s)
            except ValueError:
                malformed_lines += 1
                continue
            if not isinstance(row, dict):
                malformed_lines += 1
                continue

            rtype = row.get("record_type")
            if rtype == "enhancement_reservation":
                rid = str(row.get("reservation_id") or "").strip()
                cnt = row.get("count")
                res_ts = _parse_iso_ts(row.get("ts"))
                if rid and isinstance(cnt, int) and not isinstance(cnt, bool) and cnt > 0 and res_ts is not None:
                    # Reservations stay durable for the full 7-day rolling window until explicitly reconciled or released!
                    reservations_by_id[rid] = {
                        "count": cnt,
                        "ts": res_ts,
                        "run_id": str(row.get("run_id") or "").strip(),
                    }
                continue

            if rtype == "enhancement_reservation_release":
                rid = str(row.get("reservation_id") or "").strip()
                if rid:
                    reconciled_res_ids.add(rid)
                continue

            if rtype == "triage_mark":
                for oid in row.get("triaged_obs_ids") or []:
                    if isinstance(oid, str) and oid:
                        triaged_ids.add(oid)
                res_id = str(row.get("reservation_id") or "").strip()
                if res_id:
                    reconciled_res_ids.add(res_id)
                mark_ts = _parse_iso_ts(row.get("ts"))
                if mark_ts is not None and mark_ts >= week_cutoff:
                    filed_enh = row.get("filed_enhancements") or []
                    if isinstance(filed_enh, list):
                        enhancements_last_7d += len(filed_enh)
                continue

            obs_id = str(row.get("obs_id") or "").strip()
            obs_ts = _parse_iso_ts(row.get("ts"))
            if not obs_id or obs_ts is None:
                invalid_timestamp_rows += 1
                continue
            if obs_id in seen_obs_ids:
                continue  # Deduplicate repeated obs_id rows!
            seen_obs_ids.add(obs_id)

            if row.get("triaged") is True:
                triaged_ids.add(obs_id)
                if row.get("category") == "enhancement" and row.get("filed_issue") and obs_ts >= week_cutoff:
                    enhancements_last_7d += 1
            observations.append(row)

    enhancements_reserved_active = sum(
        info["count"]
        for rid, info in reservations_by_id.items()
        if rid not in reconciled_res_ids and rid != ignore_reservation_id and info["ts"] >= week_cutoff
    )

    # Count distinct run_id (or distinct commit_sha+date fallback) per root_cause_key within window!
    runs_by_key: Dict[str, Set[str]] = {}
    for obs in observations:
        rkey = str(obs.get("root_cause_key") or "").strip()
        obs_ts = _parse_iso_ts(obs.get("ts"))
        if not rkey or obs_ts is None or obs_ts < rec_cutoff:
            continue
        run_token = str(obs.get("run_id") or "").strip() or f"{obs.get('commit_sha', 'unknown')}:{_utc_date(obs_ts)}"
        runs_by_key.setdefault(rkey, set()).add(run_token)

    untriaged: List[Dict[str, Any]] = []
    expired_held_count = 0
    for obs in observations:
        obs_id = str(obs["obs_id"])
        if obs_id in triaged_ids or obs.get("triaged") is True:
            continue
        obs_ts = _parse_iso_ts(obs.get("ts"))
        if obs_ts is not None and obs_ts < rec_cutoff:
            expired_held_count += 1
            continue  # Expire old held items so Judge input stays bounded forever!
        enriched = dict(obs)
        rkey = str(obs.get("root_cause_key") or "").strip()
        enriched["recurrence_count"] = len(runs_by_key.get(rkey, set())) if rkey else 1
        untriaged.append(enriched)

    suppressed_mem, unparsed_mem = parse_decisions_memory(decisions_file)
    remaining_enh = max(0, int(max_enhancements_per_week) - enhancements_last_7d - enhancements_reserved_active)
    return {
        "untriaged_count": len(untriaged),
        "expired_held_count": expired_held_count,
        "malformed_lines": malformed_lines,
        "invalid_timestamp_rows": invalid_timestamp_rows,
        "enhancements_filed_last_7d": enhancements_last_7d,
        "enhancements_reserved_active": enhancements_reserved_active,
        "max_enhancements_per_week": int(max_enhancements_per_week),
        "enhancements_remaining_this_week": remaining_enh,
        "rejected_or_deferred_memory": suppressed_mem,
        "unparsed_decision_rows": unparsed_mem,
        "untriaged": untriaged,
        "_reservations": reservations_by_id,
        "_reconciled_res_ids": sorted(reconciled_res_ids),
    }


def reserve_enhancements(
    inbox_file: Path,
    *,
    count: int,
    run_id: str = "",
    max_enhancements_per_week: int = 3,
    now_ts: Optional[float] = None,
) -> Dict[str, Any]:
    """Durably reserve weekly enhancement slots under lock BEFORE creating external GitHub issues."""
    if not isinstance(count, int) or isinstance(count, bool) or count < 1:
        raise ValueError("count must be an integer >= 1")
    with file_lock(inbox_file):
        now = _utc_now(now_ts)
        cur = summarize_untriaged(
            inbox_file, max_enhancements_per_week=max_enhancements_per_week, now_ts=now
        )
        rem = cur["enhancements_remaining_this_week"]
        if count > rem:
            raise ValueError(
                f"Weekly enhancement cap exceeded on reserve: requested {count}, "
                f"but only {rem} slot(s) remain this week (filed={cur['enhancements_filed_last_7d']}, "
                f"reserved={cur['enhancements_reserved_active']}, limit={max_enhancements_per_week})."
            )
        record = {
            "record_type": "enhancement_reservation",
            "reservation_id": re_env.make_run_id(),
            "run_id": run_id,
            "count": count,
            "ts": _iso_utc(now),
        }
        _append_jsonl_record(inbox_file, record)
        return record


def release_enhancement_reservation(
    inbox_file: Path,
    *,
    reservation_id: str,
    run_id: str = "",
    now_ts: Optional[float] = None,
) -> Dict[str, Any]:
    """Explicitly release an unused enhancement reservation when zero external issues were created."""
    if not reservation_id or not reservation_id.strip():
        raise ValueError("reservation_id is required")
    with file_lock(inbox_file):
        now = _utc_now(now_ts)
        cur = summarize_untriaged(inbox_file, now_ts=now)
        res_map = cur["_reservations"]
        reconciled = set(cur["_reconciled_res_ids"])
        if reservation_id not in res_map or reservation_id in reconciled:
            raise ValueError(f"Unknown or already reconciled enhancement reservation: {reservation_id!r}")
        expected_run = res_map[reservation_id].get("run_id") or ""
        if expected_run and run_id != expected_run:
            raise ValueError(f"Reservation {reservation_id!r} belongs to run_id={expected_run!r}, got {run_id!r}")
        record = {
            "record_type": "enhancement_reservation_release",
            "reservation_id": reservation_id,
            "run_id": run_id,
            "ts": _iso_utc(now),
        }
        _append_jsonl_record(inbox_file, record)
        return record


def append_triage_mark(
    inbox_file: Path,
    *,
    triaged_obs_ids: List[str],
    filed_enhancements: Optional[List[str]] = None,
    reservation_id: str = "",
    run_id: str = "",
    release_unused: bool = False,
    max_enhancements_per_week: int = 3,
    override_cap: bool = False,
    now_ts: Optional[float] = None,
) -> Dict[str, Any]:
    """Transactionally enforce weekly cap & reservation ownership under lock and append triage_mark."""
    enhs = [e for e in (filed_enhancements or []) if e]
    with file_lock(inbox_file):
        now = _utc_now(now_ts)
        cur_full = summarize_untriaged(
            inbox_file,
            max_enhancements_per_week=max_enhancements_per_week,
            ignore_reservation_id=reservation_id,
            now_ts=now,
        )
        if reservation_id:
            res_map = cur_full["_reservations"]
            reconciled = set(cur_full["_reconciled_res_ids"])
            if reservation_id not in res_map:
                raise ValueError(f"Unknown enhancement reservation_id: {reservation_id!r}")
            if reservation_id in reconciled:
                raise ValueError(f"Enhancement reservation {reservation_id!r} was already reconciled")
            res_info = res_map[reservation_id]
            expected_run = res_info.get("run_id") or ""
            if expected_run and run_id != expected_run:
                raise ValueError(f"Reservation {reservation_id!r} belongs to run_id={expected_run!r}, got {run_id!r}")
            if len(enhs) > res_info["count"] and not override_cap:
                raise ValueError(
                    f"Filed {len(enhs)} enhancement(s), exceeding reserved count {res_info['count']} for {reservation_id!r}"
                )
            if not enhs and not release_unused:
                raise ValueError(
                    f"Refusing to reconcile enhancement reservation {reservation_id!r} with 0 filed enhancements "
                    f"without explicit release_unused=True (prevents silent slot release after partial filing)."
                )
        if enhs and not override_cap:
            rem = cur_full["enhancements_remaining_this_week"]
            if len(enhs) > rem:
                raise ValueError(
                    f"Weekly enhancement cap exceeded: attempted to record {len(enhs)} enhancement(s), "
                    f"but only {rem} slot(s) remain this week (limit={max_enhancements_per_week})."
                )
        record: Dict[str, Any] = {
            "record_type": "triage_mark",
            "ts": _iso_utc(now),
            "triaged_obs_ids": [i for i in triaged_obs_ids if i],
            "filed_enhancements": enhs,
        }
        if reservation_id:
            record["reservation_id"] = reservation_id
        if run_id:
            record["run_id"] = run_id
        _append_jsonl_record(inbox_file, record)
        return record


def _add_gate_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--repo", type=Path, default=Path("."))
    p.add_argument("--state", type=Path, default=Path(".discovery/state/last_run.json"))
    p.add_argument("--watch-paths", default="")
    p.add_argument("--cooldown-hours", type=float, default=12.0)
    p.add_argument("--weekly-days", type=float, default=7.0)
    p.add_argument("--max-runs-per-day", type=int, default=3)
    p.add_argument("--quota-pct", default=None)
    p.add_argument("--no-quota-check", action="store_true", help="Explicit opt-out for local/unmetered runs")
    p.add_argument("--healthcheck-url", default=None)
    p.add_argument("--health-timeout", type=float, default=5.0)
    p.add_argument("--force", action="store_true")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Hardened Layer-0 gate, locked run reservation, and inbox CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_chk = sub.add_parser("check", help="Read-only Layer-0 zero-token gate check")
    _add_gate_args(p_chk)

    p_acq = sub.add_parser("acquire-run", help="Atomically check gate under lock and reserve a run_id")
    _add_gate_args(p_acq)
    p_acq.add_argument("--ttl-sec", type=float, default=DEFAULT_RESERVATION_TTL_SEC)

    p_rel = sub.add_parser("release-reservation", help="Release an active reservation without mutating schedule state")
    p_rel.add_argument("--state", type=Path, default=Path(".discovery/state/last_run.json"))
    p_rel.add_argument("--run-id", required=True)

    p_fin = sub.add_parser("finalize-run", help="Verify reservation ownership and record completion atomically")
    p_fin.add_argument("--state", type=Path, default=Path(".discovery/state/last_run.json"))
    p_fin.add_argument("--run-id", default="")
    p_fin.add_argument("--head-sha", default="")
    p_fin.add_argument("--mode", default="full")
    p_fin.add_argument("--outcome", choices=["completed", "failed"], default="completed")
    p_fin.add_argument("--mark-weekly", action="store_true")
    p_fin.add_argument("--allow-unreserved", action="store_true", help="Explicit standalone finalize when no reservation exists")

    p_slot = sub.add_parser("next-slot", help="Pick next rotated Viewport x Theme slot")
    p_slot.add_argument("--state", type=Path, default=Path(".discovery/state/last_run.json"))
    p_slot.add_argument("--viewports", default="desktop:1440x900,mobile:390x844")
    p_slot.add_argument("--themes", default="light,dark")
    p_slot.add_argument("--advance", action="store_true")

    p_unt = sub.add_parser("untriaged", help="List untriaged observations with distinct-run recurrence & weekly cap")
    p_unt.add_argument("--inbox", type=Path, default=Path(".discovery/state/observations.jsonl"))
    p_unt.add_argument("--decisions", type=Path, default=Path(".discovery/decisions.md"))
    p_unt.add_argument("--max-enhancements-per-week", type=int, default=3)

    p_res = sub.add_parser("reserve-enhancements", help="Durably reserve weekly enhancement slots under lock BEFORE gh issue create")
    p_res.add_argument("--inbox", type=Path, default=Path(".discovery/state/observations.jsonl"))
    p_res.add_argument("--count", type=int, required=True)
    p_res.add_argument("--run-id", default="")
    p_res.add_argument("--max-enhancements-per-week", type=int, default=3)

    p_rel_enh = sub.add_parser("release-enhancement-reservation", help="Release an unused enhancement reservation when 0 issues were filed")
    p_rel_enh.add_argument("--inbox", type=Path, default=Path(".discovery/state/observations.jsonl"))
    p_rel_enh.add_argument("--reservation-id", required=True)
    p_rel_enh.add_argument("--run-id", default="")

    p_mark = sub.add_parser("mark-triaged", help="Transactionally enforce weekly cap & append triage_mark")
    p_mark.add_argument("--inbox", type=Path, default=Path(".discovery/state/observations.jsonl"))
    p_mark.add_argument("--ids", required=True)
    p_mark.add_argument("--filed-enhancements", default="")
    p_mark.add_argument("--reservation-id", default="")
    p_mark.add_argument("--run-id", default="")
    p_mark.add_argument("--release-unused", action="store_true")
    p_mark.add_argument("--max-enhancements-per-week", type=int, default=3)
    p_mark.add_argument("--override-cap", action="store_true")

    args = parser.parse_args(argv)

    if args.cmd in ("check", "acquire-run"):
        watch = [p.strip() for p in args.watch_paths.split(",") if p.strip()]
        common = dict(
            repo=args.repo,
            state_file=args.state,
            watch_paths=watch,
            cooldown_hours=args.cooldown_hours,
            weekly_days=args.weekly_days,
            max_runs_per_day=args.max_runs_per_day,
            quota_raw=args.quota_pct,
            no_quota_check=args.no_quota_check,
            healthcheck_url=args.healthcheck_url,
            health_timeout=args.health_timeout,
            force=args.force,
        )
        if args.cmd == "check":
            code, payload = evaluate_gate(**common)
        else:
            code, payload = acquire_run(reservation_ttl_sec=args.ttl_sec, **common)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return code

    if args.cmd == "release-reservation":
        try:
            res = release_reservation(args.state, run_id=args.run_id)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        except (StateCorruptError, ValueError) as exc:
            print(json.dumps({"error": str(exc)}, indent=2), file=sys.stderr)
            return EXIT_FAIL_CLOSED

    if args.cmd == "finalize-run":
        try:
            state = finalize_run(
                args.state,
                run_id=args.run_id,
                head_sha=args.head_sha,
                mode=args.mode,
                outcome=args.outcome,
                mark_weekly=True if args.mark_weekly else None,
                allow_unreserved=args.allow_unreserved,
            )
            print(json.dumps(state, ensure_ascii=False, indent=2))
            return 0
        except (StateCorruptError, ValueError) as exc:
            print(json.dumps({"error": str(exc)}, indent=2), file=sys.stderr)
            return EXIT_FAIL_CLOSED

    if args.cmd == "next-slot":
        try:
            slot = select_next_slot(args.state, viewports_csv=args.viewports, themes_csv=args.themes, advance=args.advance)
            print(json.dumps(slot, ensure_ascii=False, indent=2))
            return 0
        except StateCorruptError as exc:
            print(json.dumps({"error": str(exc)}, indent=2), file=sys.stderr)
            return EXIT_FAIL_CLOSED

    if args.cmd == "untriaged":
        summary = summarize_untriaged(
            args.inbox,
            decisions_file=args.decisions,
            max_enhancements_per_week=args.max_enhancements_per_week,
        )
        summary.pop("_reservations", None)
        summary.pop("_reconciled_res_ids", None)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "reserve-enhancements":
        try:
            rec = reserve_enhancements(
                args.inbox,
                count=args.count,
                run_id=args.run_id,
                max_enhancements_per_week=args.max_enhancements_per_week,
            )
        except ValueError as exc:
            print(json.dumps({"error": str(exc)}, indent=2), file=sys.stderr)
            return 1
        print(json.dumps(rec, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "release-enhancement-reservation":
        try:
            rec = release_enhancement_reservation(
                args.inbox,
                reservation_id=args.reservation_id,
                run_id=args.run_id,
            )
        except ValueError as exc:
            print(json.dumps({"error": str(exc)}, indent=2), file=sys.stderr)
            return 1
        print(json.dumps(rec, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "mark-triaged":
        ids = [i.strip() for i in args.ids.split(",") if i.strip()]
        enhs = [e.strip() for e in args.filed_enhancements.split(",") if e.strip()]
        try:
            rec = append_triage_mark(
                args.inbox,
                triaged_obs_ids=ids,
                filed_enhancements=enhs,
                reservation_id=args.reservation_id,
                run_id=args.run_id,
                release_unused=args.release_unused,
                max_enhancements_per_week=args.max_enhancements_per_week,
                override_cap=args.override_cap,
            )
        except ValueError as exc:
            print(json.dumps({"error": str(exc)}, indent=2), file=sys.stderr)
            return 1
        print(json.dumps(rec, ensure_ascii=False, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
