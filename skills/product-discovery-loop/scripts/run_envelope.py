#!/usr/bin/env python3
"""Shared Run Envelope & Git Provenance helpers (Python 3.9+ stdlib, zero deps).

Provides a single consistent provenance record across `zero-touch-qa`,
`product-discovery-loop`, and `virtual-customer-lab`:
  - `run_id` (`YYYYMMDDTHHMMSSZ-<8hex>`)
  - `commit_sha`, `tree_clean_start`, `tree_clean_end`
  - `artifact_sha256` (optional)
  - `status` (`INCOMPLETE` -> `PASS` | `FAIL` | `ERROR`)
  - Atomic JSON writes (`tmp + fsync + os.replace`)
"""

from __future__ import annotations

import contextlib
import datetime as dt
import fnmatch
import hashlib
import json
import math
import os
import secrets
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_run_id() -> str:
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{secrets.token_hex(4)}"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def sha256_path(path: Path) -> str:
    """Compute a deterministic SHA-256 for either a single file or a directory bundle (.app, dist/, build/)."""
    if not path.exists():
        raise ValueError(f"Artifact path does not exist: {path}")
    if path.is_file():
        return sha256_file(path)
    if not path.is_dir():
        raise ValueError(f"Artifact path must be a regular file or directory: {path}")

    entries: List[Tuple[str, Path]] = []
    for root, dirs, files in os.walk(path, followlinks=False):
        dirs.sort()
        files.sort()
        root_p = Path(root)
        # Keep directory symlinks deterministic without traversing outside bundle
        keep_dirs: List[str] = []
        for d in dirs:
            dp = root_p / d
            if dp.is_symlink():
                rel = dp.relative_to(path).as_posix()
                entries.append((rel, dp))
            else:
                keep_dirs.append(d)
        dirs[:] = keep_dirs
        for fname in files:
            if fname == ".DS_Store":
                continue
            fp = root_p / fname
            rel = fp.relative_to(path).as_posix()
            entries.append((rel, fp))

    if not entries:
        raise ValueError(f"Artifact directory is empty: {path}")

    entries.sort(key=lambda pair: pair[0])
    h = hashlib.sha256()
    for rel, fp in entries:
        h.update(rel.encode("utf-8", errors="surrogateescape") + b"\0")
        if fp.is_symlink():
            h.update(b"L:" + str(os.readlink(fp)).encode("utf-8", errors="surrogateescape") + b"\0")
        elif fp.is_file():
            h.update(b"F:" + sha256_file(fp).encode("ascii") + b"\0")
    return h.hexdigest()


def atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def load_json_dict_strict(path: Path) -> Dict[str, Any]:
    """Return {} only when path does not exist; raise ValueError on corrupt/non-object JSON."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ValueError(f"Corrupt JSON in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return data


@contextlib.contextmanager
def file_lock(target_file: Path) -> Iterator[None]:
    """Exclusive cross-process advisory lock around a state file (POSIX flock)."""
    target_file.parent.mkdir(parents=True, exist_ok=True)
    lock_path = target_file.parent / f".{target_file.name}.lock"
    with lock_path.open("a+", encoding="utf-8") as lfh:
        if fcntl is not None:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)


def parse_quota_pct(
    quota_raw: Optional[Any],
    *,
    no_quota_check: bool = False,
    hard_stop_pct: float = 95.0,
) -> Tuple[bool, Optional[float], str]:
    """Fail-closed quota usage check: returns (allowed, parsed_pct, reason)."""
    if no_quota_check:
        return True, None, "quota_check_disabled"
    if quota_raw is None or (isinstance(quota_raw, str) and not quota_raw.strip()):
        return False, None, "quota_missing_fail_closed"
    if isinstance(quota_raw, bool):
        return False, None, "quota_unknown_fail_closed"

    if isinstance(quota_raw, str):
        low = quota_raw.strip().lower()
        if low in ("unknown", "err", "error", "unavailable", "nan", "inf", "-inf"):
            return False, None, "quota_unknown_fail_closed"
        try:
            q = float(low.rstrip("%"))
        except ValueError:
            return False, None, "quota_unknown_fail_closed"
    elif isinstance(quota_raw, (int, float)):
        q = float(quota_raw)
    else:
        return False, None, "quota_unknown_fail_closed"

    if not math.isfinite(q) or q < 0.0:
        return False, None, "quota_unknown_fail_closed"
    if q >= hard_stop_pct:
        return False, q, "quota_hard_stop"
    return True, q, "quota_healthy"


def check_health_url(
    url: str,
    *,
    timeout_sec: float = 5.0,
    user_agent: str = "ai-automation-sdlc-skills/2.2",
) -> Tuple[bool, str]:
    """Verify an HTTP(S) staging/preview endpoint responds with 2xx/3xx."""
    raw = str(url or "").strip()
    if not raw.startswith(("http://", "https://")):
        return False, "invalid_scheme"
    req = urllib.request.Request(raw, method="GET", headers={"User-Agent": user_agent})
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            code = int(getattr(resp, "status", 200))
            return (200 <= code < 400), f"http_{code}"
    except urllib.error.HTTPError as exc:
        code = int(exc.code)
        exc.close()
        return False, f"http_{code}"
    except Exception as exc:
        return False, f"unreachable:{type(exc).__name__}"


def _norm_rel_path(raw: str) -> str:
    p = str(raw or "").strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p.rstrip("/")


def matches_path_patterns(rel_path: str, patterns: Sequence[str]) -> bool:
    """Match a repo-relative path against directory prefixes (e.g. `src/`, `.`) OR glob patterns (`**/auth*`)."""
    norm_file = _norm_rel_path(rel_path)
    if not norm_file:
        return False
    for raw_pat in patterns:
        pat = _norm_rel_path(raw_pat)
        if not raw_pat or not str(raw_pat).strip():
            continue
        if pat in ("", "."):
            return True
        if any(ch in pat for ch in ("*", "?", "[")):
            if fnmatch.fnmatch(norm_file, pat):
                return True
            if pat.startswith("**/") and fnmatch.fnmatch(norm_file, pat[3:]):
                return True
            if fnmatch.fnmatch(Path(norm_file).name, pat):
                return True
        else:
            if norm_file == pat or norm_file.startswith(pat + "/"):
                return True
    return False


def inspect_git_delta(
    repo_root: Path,
    *,
    base_sha: str,
    head_ref: str = "HEAD",
) -> Dict[str, Any]:
    """Return changed file paths between base_sha and head_ref using git diff -z."""
    try:
        r_head = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--verify", f"{head_ref}^{{commit}}"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except Exception:
        return {"git_available": False, "diff_available": False, "head_sha": "", "changed_files": []}

    if r_head.returncode != 0 or not r_head.stdout.strip():
        return {"git_available": False, "diff_available": False, "head_sha": "", "changed_files": []}

    head_sha = r_head.stdout.strip()
    if not base_sha:
        return {"git_available": True, "diff_available": False, "head_sha": head_sha, "changed_files": []}
    if base_sha == head_sha:
        return {"git_available": True, "diff_available": True, "head_sha": head_sha, "changed_files": []}

    try:
        r_diff = subprocess.run(
            ["git", "-C", str(repo_root), "diff", "--name-only", "-z", f"{base_sha}..{head_sha}"],
            capture_output=True,
            timeout=10,
        )
    except Exception:
        return {"git_available": True, "diff_available": False, "head_sha": head_sha, "changed_files": []}

    if r_diff.returncode != 0:
        return {"git_available": True, "diff_available": False, "head_sha": head_sha, "changed_files": []}

    changed = [item.decode("utf-8", errors="replace") for item in r_diff.stdout.split(b"\x00") if item]
    return {"git_available": True, "diff_available": True, "head_sha": head_sha, "changed_files": changed}


def inspect_git_state(repo_root: Path) -> Tuple[bool, str, bool, str]:
    """Return (git_ok, head_sha, tree_clean, detail). Fails closed when git is unavailable."""
    try:
        r_head = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if r_head.returncode != 0 or not r_head.stdout.strip():
            return False, "", False, f"git rev-parse failed: {r_head.stderr.strip()}"
        head_sha = r_head.stdout.strip()

        r_st = subprocess.run(
            ["git", "-C", str(repo_root), "--no-optional-locks", "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if r_st.returncode != 0:
            return False, head_sha, False, f"git status failed: {r_st.stderr.strip()}"
        dirty_lines = [ln for ln in r_st.stdout.splitlines() if ln.strip()]
        return True, head_sha, len(dirty_lines) == 0, ("clean" if not dirty_lines else f"dirty:{len(dirty_lines)}")
    except Exception as exc:
        return False, "", False, f"git_error:{type(exc).__name__}"


def init_envelope(
    *,
    tool: str,
    project: str,
    commit_sha: str,
    tree_clean_start: bool,
    run_id: Optional[str] = None,
    artifact_sha256: Optional[str] = None,
) -> Dict[str, Any]:
    return {
        "envelope_version": "1.0",
        "run_id": run_id or make_run_id(),
        "tool": tool,
        "project": project,
        "commit_sha": commit_sha,
        "tree_clean_start": bool(tree_clean_start),
        "tree_clean_end": False,
        "artifact_sha256": artifact_sha256,
        "status": "INCOMPLETE",
        "started_at": utc_now_iso(),
        "finished_at": None,
    }


def finalize_envelope(
    envelope: Dict[str, Any],
    *,
    status: str,
    tree_clean_end: bool,
    commit_sha_end: Optional[str] = None,
) -> Dict[str, Any]:
    out = dict(envelope)
    out["tree_clean_end"] = bool(tree_clean_end)
    if commit_sha_end is not None:
        out["commit_sha_end"] = commit_sha_end
        if out.get("commit_sha") and commit_sha_end != out["commit_sha"]:
            status = "FAIL"
            out["sha_changed_mid_run"] = True
    out["status"] = status
    out["finished_at"] = utc_now_iso()
    return out
