#!/usr/bin/env python3
"""Fail-Closed Run/Commit-Pinned Merge Gate & Multi-Harness Hook Adapter (v2.2).

Hardening guarantees (Python 3.9+ stdlib, zero external deps):
  - Never trusts report self-exemptions (`allow_fast`, `require_clean_tree`):
    enforces authoritative gate-side policy (merge/release profile, `fast=False`,
    clean start & end tree) unless explicitly overridden via CLI flags.
  - Reconciles required layers and non-optional L4 auditor groups directly from
    the trusted `qa-engine.json` manifest when available, validates full
    `bug-report.schema.json` (including `additionalProperties: false`, required
    finding keys, and artifact membership in current run screenshots/sheets).
  - Real multi-harness PreToolUse hook contract:
      * Extracts Antigravity `toolCall.args.CommandLine` + `cwd`, Claude
        `tool_input.command`, and Codex `arguments.CommandLine` / `command`.
      * Fail-closed when non-empty stdin yields no extractable command or
        unparseable shell syntax containing a merge-like token.
      * Splits unquoted newlines, subshells `(...)`, wrappers (`env`, `command`,
        `sudo`, `bash -c`), shell keywords (`if/then/fi`), and inspects EVERY
        merge operation in the command.
      * For `git merge <ref>`, resolves the INCOMING ref commit SHA (not
        destination HEAD!), allows `--ff-only` takeover sync and `main` sync on
        non-protected branches, and supports `--batch-manifest` for Wave Batch CI.
      * For `gh pr merge`, parses `-R`/`--repo` & `--match-head-commit` before
        OR after positional PR refs, resolves PR head SHA, and blocks
        `gh api .../pulls/.../merge` & `gh api graphql` `mergePullRequest`.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

VALID_STATUSES = frozenset({"PASS", "FAIL"})
VALID_SEVERITIES = frozenset({"P0", "P1", "P2", "P3"})
VALID_CATEGORIES = frozenset(
    {"functional", "layout", "typography", "contrast", "i18n", "accessibility", "crash", "performance"}
)
AUDITOR_REQUIRED_KEYS = frozenset({"auditor", "run_id", "commit_sha", "status", "checked_artifacts", "findings"})
FINDING_REQUIRED_KEYS = frozenset(
    {"id", "severity", "category", "screen", "element_id", "description", "evidence_path", "repro_steps"}
)
DEFAULT_FAIL_SEVERITIES: Tuple[str, ...] = ("P0", "P1", "P2")
PROTECTED_BRANCHES = frozenset({"main", "master"})
SHELL_KEYWORDS = frozenset({"if", "then", "elif", "else", "fi", "do", "done", "while", "until", "for", "in", "!", "{", "}"})
CMD_WRAPPERS = frozenset({"env", "command", "sudo", "nohup", "time", "exec"})
SUBSHELL_BINS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})

_GH_API_MERGE_RE = re.compile(r"(?:^|/)pulls/\d+/merge(?:$|\?)")
_RAW_MERGE_HINT_RE = re.compile(r"\b(merge|mergePullRequest)\b")


def _git_out(repo_root: Path, args: List[str]) -> str:
    try:
        out = subprocess.check_output(
            ["git", "-C", str(repo_root), *args],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=10,
        )
        return out.strip()
    except Exception:
        return ""


def resolve_git_sha(repo_root: Path, ref: str = "HEAD") -> str:
    return _git_out(repo_root, ["rev-parse", "--verify", f"{ref}^{{commit}}"])


def git_is_ancestor(repo_root: Path, ancestor: str, descendant: str) -> bool:
    try:
        res = subprocess.run(
            ["git", "-C", str(repo_root), "merge-base", "--is-ancestor", ancestor, descendant],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        return res.returncode == 0
    except Exception:
        return False


def resolve_current_branch(repo_root: Path) -> str:
    return _git_out(repo_root, ["rev-parse", "--abbrev-ref", "HEAD"])


def resolve_pr_head_sha(pr_ref: str, *, gh_repo: Optional[str] = None, cwd: Path = Path(".")) -> str:
    cmd = ["gh", "pr", "view"]
    if pr_ref:
        cmd.append(pr_ref)
    if gh_repo:
        cmd.extend(["-R", gh_repo])
    cmd.extend(["--json", "headRefOid", "--jq", ".headRefOid"])
    try:
        out = subprocess.check_output(cmd, cwd=str(cwd), stderr=subprocess.DEVNULL, text=True, timeout=15)
        return out.strip()
    except Exception:
        return ""


def extract_hook_payload(raw_stdin: str) -> Tuple[str, Optional[str], bool]:
    """Return (command_str, cwd_opt, had_nonempty_input) for Antigravity, Claude Code, and Codex."""
    stripped = raw_stdin.strip()
    if not stripped:
        return "", None, False
    try:
        obj = json.loads(stripped)
    except ValueError:
        return stripped, None, True
    if isinstance(obj, str):
        return obj.strip(), None, True
    if not isinstance(obj, dict):
        return "", None, True

    tool_call = obj.get("toolCall") if isinstance(obj.get("toolCall"), dict) else {}
    tc_args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}
    tool_input = obj.get("tool_input") if isinstance(obj.get("tool_input"), dict) else {}
    arguments = obj.get("arguments") if isinstance(obj.get("arguments"), dict) else {}

    cmd = ""
    for cand in (
        tc_args.get("CommandLine"),
        tc_args.get("command"),
        tool_input.get("command"),
        tool_input.get("CommandLine"),
        arguments.get("CommandLine"),
        arguments.get("command"),
        obj.get("CommandLine"),
        obj.get("command"),
    ):
        if isinstance(cand, str) and cand.strip():
            cmd = cand.strip()
            break

    cwd: Optional[str] = None
    for cand_cwd in (
        tc_args.get("Cwd"),
        tc_args.get("cwd"),
        tool_input.get("cwd"),
        obj.get("cwd"),
        obj.get("workspaceRoot"),
    ):
        if isinstance(cand_cwd, str) and cand_cwd.strip():
            cwd = cand_cwd.strip()
            break

    return cmd, cwd, True


def _split_shell_segments(cmd: str) -> Tuple[List[List[str]], bool]:
    """Tokenize shell command splitting on unquoted newlines, ;, &&, ||, |, &, (, )."""
    try:
        lexer = shlex.shlex(cmd, posix=True, punctuation_chars=";&|()\n")
        lexer.whitespace = " \t\r"
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return [], False

    segments: List[List[str]] = []
    cur: List[str] = []
    for tok in tokens:
        if any(c in tok for c in (";", "&", "|", "(", ")", "\n")) and set(tok) <= set(";&|()\n"):
            if cur:
                segments.append(cur)
                cur = []
        else:
            cur.append(tok)
    if cur:
        segments.append(cur)
    return segments, True


def _unwrap_segment(seg: List[str]) -> List[str]:
    """Strip shell keywords, env vars, and command wrappers (`env`, `command`, `sudo`, etc.)."""
    out = list(seg)
    changed = True
    while out and changed:
        changed = False
        while out and out[0] in SHELL_KEYWORDS:
            out.pop(0)
            changed = True
        while out and "=" in out[0] and not out[0].startswith("-"):
            out.pop(0)
            changed = True
        if out and Path(out[0]).name in CMD_WRAPPERS:
            wrapper = Path(out.pop(0)).name
            changed = True
            # Skip wrapper flags (e.g. `env -u FOO`, `sudo -E`)
            while out and out[0].startswith("-"):
                flag = out.pop(0)
                if wrapper == "env" and flag in ("-u", "-C") and out:
                    out.pop(0)
                elif wrapper == "sudo" and flag in ("-u", "-g") and out:
                    out.pop(0)
            while out and "=" in out[0] and not out[0].startswith("-"):
                out.pop(0)
    return out


def inspect_merge_commands(cmd: str, *, _depth: int = 0) -> List[Dict[str, Any]]:
    """Return EVERY real merge operation found in `cmd` (or fail-closed marker on parse error)."""
    if _depth > 4:
        return [{"kind": "unparseable_merge", "reason": "Nested shell recursion depth exceeded"}]

    segments, ok = _split_shell_segments(cmd)
    if not ok:
        if _RAW_MERGE_HINT_RE.search(cmd):
            return [{"kind": "unparseable_merge", "reason": "Shell parse error on command containing merge token"}]
        return []

    merges: List[Dict[str, Any]] = []
    for raw_seg in segments:
        seg = _unwrap_segment(raw_seg)
        if not seg:
            continue
        exe = Path(seg[0]).name
        rest = seg[1:]

        # Unwrap `eval '...'` recursively!
        if exe == "eval" and rest:
            merges.extend(inspect_merge_commands(" ".join(rest), _depth=_depth + 1))
            continue

        # Unwrap `bash -c '...'` / `sh -lc '...'` recursively!
        if exe in SUBSHELL_BINS:
            i = 0
            while i < len(rest):
                tok = rest[i]
                if tok == "-c" or (tok.startswith("-") and not tok.startswith("--") and "c" in tok[1:]):
                    if i + 1 < len(rest):
                        merges.extend(inspect_merge_commands(rest[i + 1], _depth=_depth + 1))
                    break
                i += 1
            continue

        if exe == "git":
            target_dir: Optional[str] = None
            i = 0
            subcmd = ""
            sub_args: List[str] = []
            while i < len(rest):
                tok = rest[i]
                if tok == "-C" and i + 1 < len(rest):
                    target_dir = rest[i + 1]
                    i += 2
                elif tok in ("-c", "--git-dir", "--work-tree", "--namespace") and i + 1 < len(rest):
                    i += 2
                elif tok.startswith("-"):
                    i += 1
                else:
                    subcmd = tok
                    sub_args = rest[i + 1 :]
                    break

            if subcmd == "merge":
                ff_mode = "default"  # track LAST ff flag (`--ff-only --no-ff` -> `no-ff`!)
                refs: List[str] = []
                after_dashdash = False
                j = 0
                while j < len(sub_args):
                    a = sub_args[j]
                    if after_dashdash:
                        refs.append(a)
                        j += 1
                        continue
                    if a == "--":
                        after_dashdash = True
                        j += 1
                    elif a == "--ff-only":
                        ff_mode = "ff-only"
                        j += 1
                    elif a == "--no-ff":
                        ff_mode = "no-ff"
                        j += 1
                    elif a == "--ff":
                        ff_mode = "ff"
                        j += 1
                    elif a in ("-m", "-F", "-s", "-X", "--strategy", "--strategy-option", "--into-name", "--cleanup", "-S", "--gpg-sign") and j + 1 < len(sub_args):
                        j += 2
                    elif a.startswith("-"):
                        j += 1
                    else:
                        refs.append(a)
                        j += 1

                # `--abort` / `--continue` / `--quit` are not new branch merges.
                if any(f in sub_args for f in ("--abort", "--quit")):
                    continue
                merges.append(
                    {
                        "kind": "git_merge",
                        "repo_dir": target_dir,
                        "ff_mode": ff_mode,
                        "refs": refs,
                    }
                )

        elif exe == "gh":
            gh_repo: Optional[str] = None
            gh_idx = 0
            while gh_idx < len(rest) and rest[gh_idx].startswith("-"):
                tok = rest[gh_idx]
                if tok in ("-R", "--repo") and gh_idx + 1 < len(rest):
                    gh_repo = rest[gh_idx + 1]
                    gh_idx += 2
                elif tok.startswith("--repo="):
                    gh_repo = tok.split("=", 1)[1]
                    gh_idx += 1
                elif tok in ("--hostname",) and gh_idx + 1 < len(rest):
                    gh_idx += 2
                else:
                    gh_idx += 1
            gh_rest = rest[gh_idx:]
            if len(gh_rest) >= 2 and gh_rest[0] == "pr":
                pr_sub = ""
                pr_args: List[str] = []
                i = 1
                while i < len(gh_rest):
                    tok = gh_rest[i]
                    if tok in ("-R", "--repo") and i + 1 < len(gh_rest):
                        gh_repo = gh_rest[i + 1]
                        i += 2
                    elif tok.startswith("--repo="):
                        gh_repo = tok.split("=", 1)[1]
                        i += 1
                    elif tok.startswith("-"):
                        i += 1
                    else:
                        pr_sub = tok
                        pr_args = gh_rest[i + 1 :]
                        break
                if pr_sub == "merge":
                    pr_ref = ""
                    match_head = ""
                    j = 0
                    while j < len(pr_args):
                        a = pr_args[j]
                        if a in ("-R", "--repo") and j + 1 < len(pr_args):
                            gh_repo = pr_args[j + 1]
                            j += 2
                        elif a.startswith("--repo="):
                            gh_repo = a.split("=", 1)[1]
                            j += 1
                        elif a == "--match-head-commit" and j + 1 < len(pr_args):
                            match_head = pr_args[j + 1]
                            j += 2
                        elif a.startswith("--match-head-commit="):
                            match_head = a.split("=", 1)[1]
                            j += 1
                        elif a in ("-t", "--subject", "-b", "--body", "-F", "--body-file", "--author-email") and j + 1 < len(pr_args):
                            j += 2
                        elif a.startswith("-"):
                            j += 1
                        else:
                            if not pr_ref:
                                pr_ref = a
                            j += 1
                    merges.append(
                        {
                            "kind": "gh_pr_merge",
                            "gh_repo": gh_repo,
                            "pr_ref": pr_ref,
                            "match_head_commit": match_head,
                        }
                    )

            elif len(gh_rest) >= 2 and gh_rest[0] == "api":
                joined_api = " ".join(gh_rest[1:])
                if any(_GH_API_MERGE_RE.search(t) for t in gh_rest[1:]) or "mergePullRequest" in joined_api:
                    merges.append({"kind": "gh_api_merge", "raw": joined_api[:120]})

    return merges


def _collect_valid_run_artifacts(report: Dict[str, Any]) -> Set[str]:
    valid: Set[str] = set()
    for rel in report.get("screenshots_discovered") or []:
        s = str(rel)
        valid.add(s)
        valid.add(Path(s).name)
    sheets_map = report.get("contact_sheets") if isinstance(report.get("contact_sheets"), dict) else {}
    for slist in sheets_map.values():
        if not isinstance(slist, list):
            continue
        for item in slist:
            if not isinstance(item, dict):
                continue
            for key in ("out_path", "rel_path"):
                val = item.get(key)
                if isinstance(val, str) and val:
                    valid.add(val)
                    valid.add(Path(val).name)
    return valid


def validate_auditor_report(
    aud: Any,
    *,
    filename: str,
    expected_run_id: str,
    expected_sha: str,
    valid_artifacts: Set[str],
    blocking_severities: Set[str],
) -> Tuple[List[str], List[Dict[str, Any]], Optional[str]]:
    """Strict full bug-report.schema.json + provenance + artifact membership validator."""
    errs: List[str] = []
    blocking: List[Dict[str, Any]] = []
    if not isinstance(aud, dict):
        return [f"Auditor report {filename} must be a JSON object"], [], None

    missing = sorted(AUDITOR_REQUIRED_KEYS - set(aud.keys()))
    extra = sorted(set(aud.keys()) - AUDITOR_REQUIRED_KEYS)
    if missing:
        errs.append(f"Auditor report {filename} missing required field(s): {missing}")
    if extra:
        errs.append(f"Auditor report {filename} has unknown extra field(s): {extra}")
    if missing:
        return errs, [], None

    aud_id = aud["auditor"]
    if not isinstance(aud_id, str) or not aud_id.strip():
        errs.append(f"Auditor report {filename} has invalid 'auditor' id")
        return errs, [], None

    if aud["run_id"] != expected_run_id:
        errs.append(f"Auditor '{aud_id}' stale run_id={aud['run_id']!r} != {expected_run_id!r}")
    if aud["commit_sha"] != expected_sha:
        errs.append(f"Auditor '{aud_id}' stale commit_sha={aud['commit_sha']!r} != {expected_sha!r}")

    status = aud["status"]
    if status not in VALID_STATUSES:
        errs.append(f"Auditor '{aud_id}' invalid status={status!r}")
    elif status == "FAIL":
        errs.append(f"Auditor '{aud_id}' reported status=FAIL")

    checked = aud["checked_artifacts"]
    if not isinstance(checked, list) or not checked or not all(isinstance(x, str) and x.strip() for x in checked):
        errs.append(f"Auditor '{aud_id}' must list at least one non-empty checked_artifacts entry")
    elif not valid_artifacts:
        errs.append(f"Run {expected_run_id} recorded no verifiable visual artifacts for auditor '{aud_id}'")
    else:
        unknown_arts = [a for a in checked if a not in valid_artifacts and Path(a).name not in valid_artifacts]
        if unknown_arts:
            errs.append(f"Auditor '{aud_id}' cites artifact(s) not belonging to run {expected_run_id}: {unknown_arts}")

    findings = aud["findings"]
    if not isinstance(findings, list):
        errs.append(f"Auditor '{aud_id}' findings must be a list")
    else:
        for idx, f in enumerate(findings):
            if not isinstance(f, dict):
                errs.append(f"Auditor '{aud_id}' finding[{idx}] must be an object")
                continue
            f_missing = sorted(FINDING_REQUIRED_KEYS - set(f.keys()))
            f_extra = sorted(set(f.keys()) - FINDING_REQUIRED_KEYS)
            if f_missing:
                errs.append(f"Auditor '{aud_id}' finding[{idx}] missing required field(s): {f_missing}")
                continue
            if f_extra:
                errs.append(f"Auditor '{aud_id}' finding[{idx}] has unknown extra field(s): {f_extra}")
            sev = f["severity"]
            cat = f["category"]
            if sev not in VALID_SEVERITIES:
                errs.append(f"Auditor '{aud_id}' finding[{idx}] invalid severity={sev!r}")
                continue
            if cat not in VALID_CATEGORIES:
                errs.append(f"Auditor '{aud_id}' finding[{idx}] invalid category={cat!r}")
                continue
            if not isinstance(f["id"], str) or not f["id"].strip():
                errs.append(f"Auditor '{aud_id}' finding[{idx}] invalid 'id'")
            if not isinstance(f["screen"], str) or not f["screen"].strip():
                errs.append(f"Auditor '{aud_id}' finding[{idx}] invalid 'screen'")
            if not isinstance(f["description"], str) or not f["description"].strip():
                errs.append(f"Auditor '{aud_id}' finding[{idx}] invalid 'description'")
            if f["element_id"] is not None and not isinstance(f["element_id"], str):
                errs.append(f"Auditor '{aud_id}' finding[{idx}] element_id must be string or null")
            if f["evidence_path"] is not None and not isinstance(f["evidence_path"], str):
                errs.append(f"Auditor '{aud_id}' finding[{idx}] evidence_path must be string or null")
            elif isinstance(f["evidence_path"], str) and f["evidence_path"].strip():
                ev_p = f["evidence_path"].strip()
                if valid_artifacts and ev_p not in valid_artifacts and Path(ev_p).name not in valid_artifacts:
                    errs.append(
                        f"Auditor '{aud_id}' finding[{idx}] evidence_path {ev_p!r} does not belong to run {expected_run_id}"
                    )
            if not isinstance(f["repro_steps"], list) or not all(isinstance(s, str) for s in f["repro_steps"]):
                errs.append(f"Auditor '{aud_id}' finding[{idx}] repro_steps must be array of strings")
            if sev in blocking_severities:
                blocking.append(
                    {
                        "auditor": aud_id,
                        "id": f["id"],
                        "severity": sev,
                        "screen": f["screen"],
                        "description": f["description"][:160],
                    }
                )

    return errs, blocking, aud_id


def _load_trusted_manifest_expectations(
    manifest_path: Optional[Path],
    profile: str,
) -> Tuple[List[str], List[str], List[str], Optional[bool], Optional[str]]:
    """Derive required_layers, non-optional groups, all declared groups, and require_auditors from manifest."""
    if manifest_path is None or not manifest_path.is_file():
        return [], [], [], None, None
    try:
        m = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [], [], [], None, f"Trusted manifest unreadable JSON ({manifest_path}): {exc}"
    if not isinstance(m, dict):
        return [], [], [], None, f"Trusted manifest root must be a JSON object ({manifest_path})"

    profiles = m.get("profiles") if isinstance(m.get("profiles"), dict) else {}
    p_cfg = profiles.get(profile) if isinstance(profiles.get(profile), dict) else {}
    req_layers = [str(x) for x in (p_cfg.get("layers") or [])]
    req_aud_flag = p_cfg.get("require_auditors") if isinstance(p_cfg.get("require_auditors"), bool) else None
    groups = m.get("auditor_groups") if isinstance(m.get("auditor_groups"), list) else []
    all_groups = [str(g["id"]) for g in groups if isinstance(g, dict) and g.get("id")]
    non_opt_groups = [str(g["id"]) for g in groups if isinstance(g, dict) and g.get("id") and not g.get("optional", False)]
    return req_layers, non_opt_groups, all_groups, req_aud_flag, None


def evaluate_merge_gate(
    report_path: Path,
    *,
    repo_root: Path = Path("."),
    manifest_path: Optional[Path] = None,
    expected_sha: Optional[str] = None,
    batch_manifest_path: Optional[Path] = None,
    auditor_dir: Optional[Path] = None,
    explicit_auditor_dir: bool = False,
    require_layers: Optional[List[str]] = None,
    fail_severities: Optional[Set[str]] = None,
    allowed_profiles: Optional[Set[str]] = None,
    allow_fast: bool = False,
    allow_dirty: bool = False,
) -> Tuple[bool, Dict[str, Any]]:
    reasons: List[str] = []
    if not report_path.is_file():
        return False, {"passed": False, "reasons": [f"QA report missing: {report_path}"]}

    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return False, {"passed": False, "reasons": [f"QA report unreadable JSON: {exc}"]}

    if not isinstance(report, dict):
        return False, {"passed": False, "reasons": ["QA report must be a JSON object"]}

    target_sha = expected_sha if expected_sha is not None else resolve_git_sha(repo_root)
    report_sha = str(report.get("commit_sha") or "")
    report_sha_end = str(report.get("commit_sha_end") or report_sha)
    run_id = str(report.get("run_id") or "")
    profile = str(report.get("profile") or "")

    # Check optional verified batch manifest (allows landing constituent PRs tested together at batch_sha).
    batch_ok_sha = False
    if batch_manifest_path is not None and batch_manifest_path.is_file() and target_sha:
        try:
            bm = json.loads(batch_manifest_path.read_text(encoding="utf-8"))
            pr_shas = {str(x.get("sha") or "") for x in (bm.get("pr_heads") or []) if isinstance(x, dict)}
            if bm.get("batch_sha") == report_sha and target_sha in pr_shas:
                batch_ok_sha = True
        except Exception as exc:
            reasons.append(f"Batch manifest unreadable: {exc}")

    if not target_sha:
        reasons.append("Unable to resolve target commit SHA (fail-closed)")
    elif report_sha != target_sha and not batch_ok_sha:
        reasons.append(f"Stale QA report: report commit_sha={report_sha!r} != expected={target_sha!r}")
    if report_sha and report_sha_end != report_sha:
        reasons.append(f"HEAD changed mid-QA-run: start={report_sha!r} != end={report_sha_end!r}")
    if not run_id:
        reasons.append("QA report missing run_id")

    if report.get("status") != "PASS" or report.get("passed") is not True:
        reasons.append(f"QA summary did not pass (status={report.get('status')!r}, passed={report.get('passed')!r})")

    # Gate-side policy enforcement (NEVER trust report's own `allow_fast` or `require_clean_tree`!).
    valid_profiles = allowed_profiles if allowed_profiles is not None else {"merge", "release"}
    if profile not in valid_profiles:
        reasons.append(f"Report profile {profile!r} is not authorized for merge gate (allowed: {sorted(valid_profiles)})")

    if not allow_fast and report.get("fast") is True:
        reasons.append("Fast-mode QA report cannot authorize merge gate (re-run without --fast)")

    if not allow_dirty:
        if report.get("tree_clean_start") is not True or report.get("tree_clean_end") is not True:
            reasons.append(
                f"QA ran on a dirty working tree (start={report.get('tree_clean_start')!r}, end={report.get('tree_clean_end')!r})"
            )

    # Reconcile trusted manifest expectations if manifest exists.
    resolved_manifest = manifest_path if manifest_path is not None else (repo_root / "qa-engine.json")
    if manifest_path is not None and not manifest_path.is_file():
        reasons.append(f"Specified manifest missing: {manifest_path}")
    m_layers, m_req_groups, m_all_groups, m_req_aud, m_err = _load_trusted_manifest_expectations(resolved_manifest, profile)
    if m_err:
        reasons.append(m_err)

    expected_layers = list(require_layers) if require_layers else (m_layers or list(report.get("required_layers") or []))
    layers = report.get("layers_executed")
    if not isinstance(layers, list) or not layers:
        reasons.append("No QA layers executed in report")
    else:
        seen_layers: Dict[str, Dict[str, Any]] = {}
        for idx, item in enumerate(layers):
            if not isinstance(item, dict):
                reasons.append(f"Malformed layer entry at index {idx}")
                continue
            lname = item.get("layer")
            if not isinstance(lname, str) or not lname.strip():
                reasons.append(f"Layer entry at index {idx} missing valid 'layer' name")
                continue
            if lname in seen_layers:
                reasons.append(f"Duplicate layer entry: '{lname}'")
                continue
            seen_layers[lname] = item
            if item.get("status") != "PASS" or item.get("exit_code") != 0:
                reasons.append(
                    f"Layer failed: {lname} (status={item.get('status')!r}, exit_code={item.get('exit_code')!r})"
                )
        for req in expected_layers:
            if req not in seen_layers:
                reasons.append(f"Required layer not executed: '{req}'")

    if fail_severities is not None:
        blocking_sevs = {s.upper() for s in fail_severities}
    else:
        conv = report.get("convergence") if isinstance(report.get("convergence"), dict) else {}
        raw_sevs = conv.get("fail_on_severities") or DEFAULT_FAIL_SEVERITIES
        blocking_sevs = {str(s).upper() for s in raw_sevs}

    require_auditors = m_req_aud if m_req_aud is not None else bool(report.get("require_auditors"))
    report_all_groups = [
        str(g["id"]) for g in (report.get("auditor_groups") or []) if isinstance(g, dict) and g.get("id")
    ]
    required_groups = (
        m_req_groups if (require_auditors and m_req_groups) else [str(g) for g in (report.get("required_auditor_groups") or [])]
    )
    allowed_groups = m_all_groups or report_all_groups or required_groups
    must_check_auditors = require_auditors or bool(required_groups) or explicit_auditor_dir

    resolved_aud_dir = auditor_dir
    if resolved_aud_dir is None and report.get("auditor_dir"):
        resolved_aud_dir = Path(str(report["auditor_dir"]))
    if resolved_aud_dir is None:
        resolved_aud_dir = report_path.parent / "auditors"

    valid_artifacts = _collect_valid_run_artifacts(report)
    blocking_findings: List[Dict[str, Any]] = []
    auditors_seen: Set[str] = set()
    auditor_files_checked = 0

    if must_check_auditors:
        if require_auditors and not allowed_groups:
            reasons.append("require_auditors=true but no auditor_groups are declared")
        if not resolved_aud_dir.is_dir():
            reasons.append(f"Required auditor directory missing: {resolved_aud_dir}")
        else:
            aud_files = sorted(resolved_aud_dir.glob("*.json"))
            if not aud_files and (required_groups or require_auditors):
                reasons.append(f"No L4 auditor reports found in {resolved_aud_dir}")
            for af in aud_files:
                auditor_files_checked += 1
                try:
                    aud_obj = json.loads(af.read_text(encoding="utf-8"))
                except Exception as exc:
                    reasons.append(f"Auditor report unreadable ({af.name}): {exc}")
                    continue
                a_errs, a_block, a_id = validate_auditor_report(
                    aud_obj,
                    filename=af.name,
                    expected_run_id=run_id,
                    expected_sha=report_sha,
                    valid_artifacts=valid_artifacts,
                    blocking_severities=blocking_sevs,
                )
                reasons.extend(a_errs)
                blocking_findings.extend(a_block)
                if a_id:
                    if a_id in auditors_seen:
                        reasons.append(f"Duplicate auditor report for group '{a_id}'")
                    auditors_seen.add(a_id)

            for req_g in required_groups:
                if req_g not in auditors_seen:
                    reasons.append(f"Missing L4 auditor report for required group '{req_g}'")
            extras = sorted(auditors_seen - set(allowed_groups))
            if extras:
                reasons.append(f"Unexpected auditor group report(s): {extras}")

        if blocking_findings:
            reasons.append(f"{len(blocking_findings)} unresolved blocking auditor finding(s) in {sorted(blocking_sevs)}")

    ok = len(reasons) == 0
    return ok, {
        "passed": ok,
        "run_id": run_id,
        "profile": profile,
        "expected_sha": target_sha,
        "report_sha": report_sha,
        "auditor_files_checked": auditor_files_checked,
        "blocking_findings": blocking_findings,
        "reasons": reasons,
    }


def _emit_hook_deny(hook_format: str, reason: str) -> int:
    if hook_format == "antigravity":
        print(json.dumps({"decision": "deny", "reason": reason}, ensure_ascii=False))
        return 0
    if hook_format == "claude":
        payload = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }
        print(json.dumps(payload, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps({"decision": "deny", "reason": reason}, ensure_ascii=False), file=sys.stderr)
    return 2


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Fail-closed run/commit-pinned merge gate for Zero-Touch QA (v2.2)")
    parser.add_argument("--report", type=Path, default=Path("dist/qa-reports/latest-merge-summary.json"))
    parser.add_argument("--repo", type=Path, default=Path("."))
    parser.add_argument("--manifest", type=Path, default=None, help="Optional trusted qa-engine.json manifest")
    parser.add_argument("--batch-manifest", type=Path, default=None, help="Optional verified Wave Batch manifest JSON")
    parser.add_argument("--expected-sha", default=None, help="Explicit commit SHA to verify against")
    parser.add_argument("--auditor-dir", type=Path, default=None)
    parser.add_argument("--require-layers", default="", help="Comma-separated required layer names")
    parser.add_argument("--allow-profile", default="", help="Comma-separated allowed profiles (default: merge,release)")
    parser.add_argument("--fail-on", default="", help="Comma-separated blocking severities (default: P0,P1,P2)")
    parser.add_argument("--allow-fast", action="store_true")
    parser.add_argument("--allow-dirty", action="store_true")
    parser.add_argument("--hook-stdin", action="store_true", help="PreToolUse hook mode: gate real merge commands")
    parser.add_argument("--hook-format", choices=["antigravity", "claude", "codex"], default="antigravity")
    args = parser.parse_args(argv)

    try:
        repo_root = args.repo
        report_path = args.report
        manifest_path = args.manifest
        req_layers = [s.strip() for s in args.require_layers.split(",") if s.strip()]
        fail_sevs = {s.strip().upper() for s in args.fail_on.split(",") if s.strip()} or None
        allowed_profiles = {s.strip() for s in args.allow_profile.split(",") if s.strip()} or None

        if args.hook_stdin:
            cmd_str, payload_cwd, had_input = extract_hook_payload(sys.stdin.read())
            if had_input and not cmd_str:
                return _emit_hook_deny(
                    args.hook_format,
                    "QA merge gate fail-closed: unable to extract command from non-empty hook payload.",
                )
            if not cmd_str:
                return 0

            # Resolve relative --repo / --report against payload cwd when provided (Antigravity resolves from .agents/).
            if payload_cwd:
                base_cwd = Path(payload_cwd)
                if not repo_root.is_absolute():
                    repo_root = (base_cwd / repo_root).resolve()
                if not report_path.is_absolute():
                    report_path = (base_cwd / report_path).resolve()
                if manifest_path is not None and not manifest_path.is_absolute():
                    manifest_path = (base_cwd / manifest_path).resolve()

            merges = inspect_merge_commands(cmd_str)
            if not merges:
                return 0

            # Verify EVERY merge operation found in the command!
            for m in merges:
                kind = m["kind"]
                if kind == "unparseable_merge":
                    return _emit_hook_deny(args.hook_format, f"QA merge gate fail-closed: {m['reason']}")
                if kind == "gh_api_merge":
                    return _emit_hook_deny(
                        args.hook_format,
                        "QA merge gate blocked: raw `gh api` merge/mergePullRequest bypasses PR SHA verification.",
                    )

                m_repo = Path(m["repo_dir"]) if m.get("repo_dir") else repo_root
                if not m_repo.is_absolute() and payload_cwd:
                    m_repo = (Path(payload_cwd) / m_repo).resolve()
                m_report = report_path if report_path.is_absolute() else (m_repo / report_path)

                target_sha: Optional[str] = args.expected_sha
                if kind == "git_merge":
                    cur_branch = resolve_current_branch(m_repo)
                    refs = m.get("refs") or []
                    ff_mode = m.get("ff_mode", "default")
                    # Allow Lean SDLC Round 2+ Takeover `--ff-only` ONLY on non-protected branches!
                    if ff_mode == "ff-only" and cur_branch and cur_branch not in PROTECTED_BRANCHES:
                        continue
                    # Allow Lean SDLC post-wave sync merging main/master into a non-protected feature branch!
                    if (
                        len(refs) == 1
                        and cur_branch
                        and cur_branch not in PROTECTED_BRANCHES
                        and refs[0] in ("main", "master", "origin/main", "origin/master")
                    ):
                        continue
                    if len(refs) != 1:
                        return _emit_hook_deny(
                            args.hook_format,
                            f"QA merge gate fail-closed: git merge must specify exactly 1 incoming ref (got {refs!r}).",
                        )
                    if target_sha is None:
                        target_sha = resolve_git_sha(m_repo, refs[0])
                        if not target_sha:
                            return _emit_hook_deny(
                                args.hook_format,
                                f"QA merge gate fail-closed: unable to resolve incoming merge ref {refs[0]!r}.",
                            )
                        # Without a verified batch manifest, ensure HEAD is an ancestor of incoming ref
                        # so merging does not synthesize an untested 3-way merge tree!
                        if args.batch_manifest is None and not git_is_ancestor(m_repo, "HEAD", target_sha):
                            cur_head = resolve_git_sha(m_repo, "HEAD")
                            return _emit_hook_deny(
                                args.hook_format,
                                f"QA merge gate blocked: current HEAD ({cur_head[:12]}) is not an ancestor of incoming ref {refs[0]!r} ({target_sha[:12]}); sync/rebase and re-run QA on the combined tree (or pass --batch-manifest).",
                            )

                elif kind == "gh_pr_merge":
                    if target_sha is None:
                        resolved_pr_sha = resolve_pr_head_sha(
                            m.get("pr_ref", ""), gh_repo=m.get("gh_repo"), cwd=m_repo
                        )
                        if not resolved_pr_sha:
                            return _emit_hook_deny(
                                args.hook_format,
                                "QA merge gate fail-closed: unable to resolve PR head SHA for gh pr merge.",
                            )
                        pinned = m.get("match_head_commit") or ""
                        if not pinned:
                            return _emit_hook_deny(
                                args.hook_format,
                                f"QA merge gate fail-closed: gh pr merge must include --match-head-commit {resolved_pr_sha} to prevent TOCTOU pushes.",
                            )
                        if pinned != resolved_pr_sha:
                            return _emit_hook_deny(
                                args.hook_format,
                                f"QA merge gate blocked: --match-head-commit {pinned!r} != PR head {resolved_pr_sha!r}.",
                            )
                        target_sha = resolved_pr_sha

                ok, detail = evaluate_merge_gate(
                    m_report,
                    repo_root=m_repo,
                    manifest_path=manifest_path,
                    expected_sha=target_sha,
                    batch_manifest_path=args.batch_manifest,
                    auditor_dir=args.auditor_dir,
                    explicit_auditor_dir=args.auditor_dir is not None,
                    require_layers=req_layers or None,
                    fail_severities=fail_sevs,
                    allowed_profiles=allowed_profiles,
                    allow_fast=args.allow_fast,
                    allow_dirty=args.allow_dirty,
                )
                if not ok:
                    summary_msg = "QA merge gate blocked: " + "; ".join(detail.get("reasons") or ["unknown failure"])
                    return _emit_hook_deny(args.hook_format, summary_msg)
            return 0

        ok, detail = evaluate_merge_gate(
            report_path,
            repo_root=repo_root,
            manifest_path=manifest_path,
            expected_sha=args.expected_sha,
            batch_manifest_path=args.batch_manifest,
            auditor_dir=args.auditor_dir,
            explicit_auditor_dir=args.auditor_dir is not None,
            require_layers=req_layers or None,
            fail_severities=fail_sevs,
            allowed_profiles=allowed_profiles,
            allow_fast=args.allow_fast,
            allow_dirty=args.allow_dirty,
        )
        print(json.dumps(detail, ensure_ascii=False, indent=2))
        return 0 if ok else 1
    except Exception as exc:
        if args.hook_stdin:
            return _emit_hook_deny(args.hook_format, f"QA merge gate internal error (fail-closed): {exc}")
        print(json.dumps({"passed": False, "reasons": [f"Internal error: {exc}"]}, indent=2), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
