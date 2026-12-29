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

import datetime as dt
import hashlib
import json
import os
import secrets
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional, Tuple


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
