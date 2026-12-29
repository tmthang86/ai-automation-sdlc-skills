#!/usr/bin/env python3
"""Fail-Closed Run/Commit-Pinned Merge Gate & Multi-Harness Hook Adapter (v2.1).

Verifies:
  1. Valid summary JSON with `status == "PASS"` and `passed is True`.
  2. Clean git working tree at start & end (unless `--allow-dirty`), no mid-run
     SHA drift, and `commit_sha == expected_sha` (or PR head SHA for `gh pr merge`).
  3. Refuses `--fast` summaries on merge gates (unless `--allow-fast`).
  4. All required layers executed uniquely with `status == "PASS"` AND `exit_code == 0`.
  5. Strict L4 auditor reconciliation: requires exact 1-to-1 valid schema-checked
     reports matching `run_id` AND `commit_sha` for every required auditor group
     (and fails when `--auditor-dir` is explicit but missing).

Hook adapter (`--hook-format antigravity|claude|codex`):
  - Tokenizes command safely (handles `git -C repo merge`, `gh pr -R a/b merge`,
    `gh api .../pulls/.../merge`).
  - Explicitly ALLOWS `git merge --ff-only` (required by `lean-sdlc` Round 2+
    Reviewer Takeover) and ignores `git merge-base` or commit messages.
  - Emits exact per-harness denial contract (including on internal errors):
      * antigravity: exit 0 + `{"decision": "deny", "reason": "..."}`
      * claude:      exit 2 + `{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "..."}}`
      * codex:       exit 2 + `{"decision": "deny", "reason": "..."}` on stderr
"""

from __future__ import annotations

import argparse
import json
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
DEFAULT_FAIL_SEVERITIES: Tuple[str, ...] = ("P0", "P1", "P2")
_GH_API_MERGE_RE = re.compile(r"(?:^|/)pulls/\d+/merge(?:$|\?)")


def resolve_git_sha(repo_root: Path) -> str:
    try:
        out = subprocess.check_output(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=10,
        )
        return out.strip()
    except Exception:
        return ""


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


def _extract_command_from_hook_payload(raw_stdin: str) -> str:
    stripped = raw_stdin.strip()
    if not stripped:
        return ""
    try:
        obj = json.loads(stripped)
    except ValueError:
        return stripped
    if isinstance(obj, str):
        return obj
    if not isinstance(obj, dict):
        return ""
    for candidate in (
        obj.get("command"),
        obj.get("CommandLine"),
        (obj.get("tool_input") or {}).get("command") if isinstance(obj.get("tool_input"), dict) else None,
        (obj.get("tool_input") or {}).get("CommandLine") if isinstance(obj.get("tool_input"), dict) else None,
        (obj.get("arguments") or {}).get("command") if isinstance(obj.get("arguments"), dict) else None,
        (obj.get("arguments") or {}).get("CommandLine") if isinstance(obj.get("arguments"), dict) else None,
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return ""


def _split_shell_segments(cmd: str) -> List[List[str]]:
    """Split a shell command line into simple command token lists without regex false positives."""
    try:
        lexer = shlex.shlex(cmd, posix=True, punctuation_chars=";&|")
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return []

    segments: List[List[str]] = []
    cur: List[str] = []
    for tok in tokens:
        if tok in (";", "&&", "||", "|", "&"):
            if cur:
                segments.append(cur)
                cur = []
        else:
            cur.append(tok)
    if cur:
        segments.append(cur)
    return segments


def inspect_merge_command(cmd: str) -> Optional[Dict[str, Any]]:
    """Detect real merge commands while ignoring `git merge --ff-only` and `git merge-base`."""
    for seg in _split_shell_segments(cmd):
        # Strip leading env var assignments like GH_TOKEN=...
        idx = 0
        while idx < len(seg) and "=" in seg[idx] and not seg[idx].startswith("-"):
            idx += 1
        if idx >= len(seg):
            continue
        exe = Path(seg[idx]).name
        rest = seg[idx + 1 :]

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
                # Explicitly allow fast-forward takeover sync required by lean-sdlc Round 2+!
                if "--ff-only" in sub_args:
                    continue
                return {"kind": "git_merge", "repo_dir": target_dir}

        elif exe == "gh":
            if len(rest) >= 2 and rest[0] == "pr":
                gh_repo: Optional[str] = None
                pr_sub = ""
                pr_args: List[str] = []
                i = 1
                while i < len(rest):
                    tok = rest[i]
                    if tok in ("-R", "--repo") and i + 1 < len(rest):
                        gh_repo = rest[i + 1]
                        i += 2
                    elif tok.startswith("--repo="):
                        gh_repo = tok.split("=", 1)[1]
                        i += 1
                    elif tok.startswith("-"):
                        i += 1
                    else:
                        pr_sub = tok
                        pr_args = rest[i + 1 :]
                        break
                if pr_sub == "merge":
                    pr_ref = ""
                    j = 0
                    while j < len(pr_args):
                        a = pr_args[j]
                        if a in ("-R", "--repo") and j + 1 < len(pr_args):
                            gh_repo = pr_args[j + 1]
                            j += 2
                        elif a.startswith("--repo="):
                            gh_repo = a.split("=", 1)[1]
                            j += 1
                        elif a in ("-t", "--subject", "-b", "--body", "-F", "--body-file", "--match-head-commit") and j + 1 < len(pr_args):
                            j += 2
                        elif a.startswith("-"):
                            j += 1
                        else:
                            pr_ref = a
                            break
                    return {"kind": "gh_pr_merge", "gh_repo": gh_repo, "pr_ref": pr_ref}

            if len(rest) >= 2 and rest[0] == "api":
                for tok in rest[1:]:
                    if _GH_API_MERGE_RE.search(tok):
                        return {"kind": "gh_api_merge", "endpoint": tok}

    return None


def validate_auditor_report(
    aud: Any,
    *,
    filename: str,
    expected_run_id: str,
    expected_sha: str,
    blocking_severities: Set[str],
) -> Tuple[List[str], List[Dict[str, Any]], Optional[str]]:
    """Strictly validate one L4 auditor JSON against bug-report.schema.json + run/commit binding."""
    errs: List[str] = []
    blocking: List[Dict[str, Any]] = []
    if not isinstance(aud, dict):
        return [f"Auditor report {filename} must be a JSON object"], [], None

    for req in ("auditor", "run_id", "commit_sha", "status", "checked_artifacts", "findings"):
        if req not in aud:
            errs.append(f"Auditor report {filename} missing required field '{req}'")
    if errs:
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
        errs.append(f"Auditor '{aud_id}' invalid status={status!r} (allowed: PASS, FAIL)")
    elif status == "FAIL":
        errs.append(f"Auditor '{aud_id}' reported status=FAIL")

    checked = aud["checked_artifacts"]
    if not isinstance(checked, list) or not checked or not all(isinstance(x, str) and x.strip() for x in checked):
        errs.append(f"Auditor '{aud_id}' must list at least one non-empty checked_artifacts entry")

    findings = aud["findings"]
    if not isinstance(findings, list):
        errs.append(f"Auditor '{aud_id}' findings must be a list")
    else:
        for idx, f in enumerate(findings):
            if not isinstance(f, dict):
                errs.append(f"Auditor '{aud_id}' finding[{idx}] must be an object")
                continue
            sev = f.get("severity")
            cat = f.get("category")
            if sev not in VALID_SEVERITIES:
                errs.append(f"Auditor '{aud_id}' finding[{idx}] invalid severity={sev!r}")
                continue
            if cat not in VALID_CATEGORIES:
                errs.append(f"Auditor '{aud_id}' finding[{idx}] invalid category={cat!r}")
                continue
            if not isinstance(f.get("description"), str) or not f["description"].strip():
                errs.append(f"Auditor '{aud_id}' finding[{idx}] missing description")
            if sev in blocking_severities:
                blocking.append(
                    {
                        "auditor": aud_id,
                        "id": f.get("id", ""),
                        "severity": sev,
                        "screen": f.get("screen", ""),
                        "description": str(f.get("description") or "")[:160],
                    }
                )

    return errs, blocking, aud_id


def evaluate_merge_gate(
    report_path: Path,
    *,
    repo_root: Path = Path("."),
    expected_sha: Optional[str] = None,
    auditor_dir: Optional[Path] = None,
    explicit_auditor_dir: bool = False,
    require_layers: Optional[List[str]] = None,
    fail_severities: Optional[Set[str]] = None,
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

    if not target_sha:
        reasons.append("Unable to resolve target commit SHA (fail-closed)")
    elif report_sha != target_sha:
        reasons.append(f"Stale QA report: report commit_sha={report_sha!r} != expected={target_sha!r}")
    if report_sha and report_sha_end != report_sha:
        reasons.append(f"HEAD changed mid-QA-run: start={report_sha!r} != end={report_sha_end!r}")
    if not run_id:
        reasons.append("QA report missing run_id")

    if report.get("status") != "PASS" or report.get("passed") is not True:
        reasons.append(f"QA summary did not pass (status={report.get('status')!r}, passed={report.get('passed')!r})")

    if not allow_dirty and report.get("require_clean_tree", True):
        if report.get("tree_clean_start") is not True or report.get("tree_clean_end") is not True:
            reasons.append(
                f"QA ran on a dirty working tree (start={report.get('tree_clean_start')!r}, end={report.get('tree_clean_end')!r})"
            )

    if not allow_fast and report.get("fast") is True and not report.get("allow_fast", False):
        reasons.append("Fast-mode QA report cannot satisfy merge gate (re-run without --fast)")

    layers = report.get("layers_executed")
    expected_layers = list(require_layers) if require_layers else list(report.get("required_layers") or [])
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

    required_groups = [str(g) for g in (report.get("required_auditor_groups") or [])]
    must_check_auditors = bool(report.get("require_auditors")) or bool(required_groups) or explicit_auditor_dir

    resolved_aud_dir = auditor_dir
    if resolved_aud_dir is None and report.get("auditor_dir"):
        resolved_aud_dir = Path(str(report["auditor_dir"]))
    if resolved_aud_dir is None:
        resolved_aud_dir = report_path.parent / "auditors"

    blocking_findings: List[Dict[str, Any]] = []
    auditors_seen: Set[str] = set()
    auditor_files_checked = 0

    if must_check_auditors:
        if not resolved_aud_dir.is_dir():
            reasons.append(f"Required auditor directory missing: {resolved_aud_dir}")
        else:
            aud_files = sorted(resolved_aud_dir.glob("*.json"))
            if not aud_files and (required_groups or report.get("require_auditors")):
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
            if required_groups:
                extras = sorted(auditors_seen - set(required_groups))
                if extras:
                    reasons.append(f"Unexpected auditor group report(s): {extras}")

        if blocking_findings:
            reasons.append(f"{len(blocking_findings)} unresolved blocking auditor finding(s) in {sorted(blocking_sevs)}")

    ok = len(reasons) == 0
    return ok, {
        "passed": ok,
        "run_id": run_id,
        "expected_sha": target_sha,
        "report_sha": report_sha,
        "auditor_files_checked": auditor_files_checked,
        "blocking_findings": blocking_findings,
        "reasons": reasons,
    }


def _emit_hook_deny(hook_format: str, reason: str) -> int:
    if hook_format == "antigravity":
        # Antigravity hook contract: exit 0 with JSON {"decision": "deny", "reason": "..."}.
        print(json.dumps({"decision": "deny", "reason": reason}, ensure_ascii=False))
        return 0
    if hook_format == "claude":
        # Claude Code PreToolUse hook contract: exit 2 blocks tool execution.
        payload = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }
        print(json.dumps(payload, ensure_ascii=False), file=sys.stderr)
        return 2
    # Codex / generic CLI hook: exit 2 with deny JSON on stderr.
    print(json.dumps({"decision": "deny", "reason": reason}, ensure_ascii=False), file=sys.stderr)
    return 2


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Fail-closed run/commit-pinned merge gate for Zero-Touch QA (v2.1)")
    parser.add_argument("--report", type=Path, default=Path("dist/qa-reports/latest-merge-summary.json"))
    parser.add_argument("--repo", type=Path, default=Path("."))
    parser.add_argument("--expected-sha", default=None, help="Explicit commit SHA to verify against")
    parser.add_argument("--auditor-dir", type=Path, default=None)
    parser.add_argument("--require-layers", default="", help="Comma-separated required layer names")
    parser.add_argument("--fail-on", default="", help="Comma-separated blocking severities (default: P0,P1,P2)")
    parser.add_argument("--allow-fast", action="store_true")
    parser.add_argument("--allow-dirty", action="store_true")
    parser.add_argument("--hook-stdin", action="store_true", help="PreToolUse hook mode: gate only real merge commands")
    parser.add_argument("--hook-format", choices=["antigravity", "claude", "codex"], default="antigravity")
    args = parser.parse_args(argv)

    try:
        repo_root = args.repo
        expected_sha = args.expected_sha

        if args.hook_stdin:
            cmd_str = _extract_command_from_hook_payload(sys.stdin.read())
            merge_info = inspect_merge_command(cmd_str)
            if merge_info is None:
                return 0
            if merge_info["kind"] == "git_merge" and merge_info.get("repo_dir"):
                repo_root = Path(merge_info["repo_dir"])
            elif merge_info["kind"] == "gh_pr_merge" and expected_sha is None:
                expected_sha = resolve_pr_head_sha(
                    merge_info.get("pr_ref", ""), gh_repo=merge_info.get("gh_repo"), cwd=repo_root
                )
                if not expected_sha:
                    return _emit_hook_deny(
                        args.hook_format,
                        "QA merge gate blocked: unable to resolve PR head SHA for gh pr merge (fail-closed).",
                    )
            elif merge_info["kind"] == "gh_api_merge" and expected_sha is None:
                return _emit_hook_deny(
                    args.hook_format,
                    "QA merge gate blocked: raw `gh api .../pulls/.../merge` bypasses PR SHA verification.",
                )

        req_layers = [s.strip() for s in args.require_layers.split(",") if s.strip()]
        fail_sevs = {s.strip().upper() for s in args.fail_on.split(",") if s.strip()} or None

        ok, detail = evaluate_merge_gate(
            args.report,
            repo_root=repo_root,
            expected_sha=expected_sha,
            auditor_dir=args.auditor_dir,
            explicit_auditor_dir=args.auditor_dir is not None,
            require_layers=req_layers or None,
            fail_severities=fail_sevs,
            allow_fast=args.allow_fast,
            allow_dirty=args.allow_dirty,
        )
        if args.hook_stdin:
            if ok:
                return 0
            summary_msg = "QA merge gate blocked: " + "; ".join(detail.get("reasons") or ["unknown failure"])
            return _emit_hook_deny(args.hook_format, summary_msg)

        print(json.dumps(detail, ensure_ascii=False, indent=2))
        return 0 if ok else 1
    except Exception as exc:
        if args.hook_stdin:
            return _emit_hook_deny(args.hook_format, f"QA merge gate internal error (fail-closed): {exc}")
        print(json.dumps({"passed": False, "reasons": [f"Internal error: {exc}"]}, indent=2), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
