#!/usr/bin/env python3
"""Fail-Closed Run/Commit-Pinned Merge Gate & Multi-Harness Hook Adapter (v2.3).

Hardening guarantees (Python 3.9+ stdlib, zero external deps):
  - Never trusts report self-exemptions (`allow_fast`, `require_clean_tree`,
    `convergence.fail_on_severities`, or loose `fast` truthiness): derives
    authoritative layers (with shared `LAYER_ALIASES`), auditor requirements,
    and blocking severities directly from the validated `qa-engine.json` manifest
    (requiring manifest presence unless explicit `--no-manifest`).
  - Enforces exact run artifact provenance (`checked_artifacts` & `evidence_path`):
    paths with directories must match normalized run artifacts exactly; bare
    filenames are accepted ONLY when uniquely matching one artifact in THIS run.
  - Real multi-harness PreToolUse hook contract:
      * Requires valid JSON object on `--hook-stdin` (malformed/truncated JSON
        fails closed; extracts Antigravity `toolCall.args.CommandLine` + `Cwd`,
        Claude `tool_input.command`, Codex `arguments.CommandLine` / `command`).
      * Resolves repo root via `git rev-parse --show-toplevel` from payload `cwd`
        and resolves relative `--report`, `--manifest`, `--batch-manifest`, and
        `--auditor-dir` against payload `cwd` / repo root.
      * Quote-aware shell pre-scanner strips POSIX `\\<newline>` continuations,
        preserves unquoted `#` comment boundaries up to `\\n` without mangling
        mid-word `#` (e.g., `echo issue#12`), extracts executable `` `...` `` and
        `$(...)` substitutions (even inside double quotes!), strips redirections
        (`2>&1`, `2>/dev/null`), unwraps `env`/`command`/`sudo`/`timeout`/`nice`/
        `xargs`/`eval`/`bash -c`, tracks cross-segment `cd`/`pushd`/`git checkout`/
        `git switch` state, and inspects EVERY merge operation.
      * Validates `--batch-manifest` strictly (missing/malformed fails closed;
        only bypasses ancestry when `batch_sha == report_sha`, `target_sha` is in
        `pr_heads`, and destination is on the verified `base_sha..batch_sha` chain).
      * Always resolves actual merge target in hook mode (treats `--expected-sha`
        as an additional equality assertion, never an override) and requires
        `--match-head-commit <exact_sha>` on `gh pr merge`.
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

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import qa_runner as qr  # noqa: E402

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
CMD_WRAPPERS = frozenset({"env", "command", "sudo", "nohup", "time", "exec", "nice", "timeout", "xargs", "stdbuf"})
SUBSHELL_BINS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})

_GH_API_MERGE_RE = re.compile(r"(?:^|/)(?:pulls/[^/?]+/merge|merges)(?:$|\?)")
_RAW_MERGE_HINT_RE = re.compile(r"\b(merge|pull|mergePullRequest)\b|/merges\b|/merge\b")
_FULL_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_GIT_MERGE_ARG_OPTS = frozenset({"-m", "-F", "-s", "-X", "--strategy", "--strategy-option", "--into-name", "--cleanup"})
_READONLY_CMDS = frozenset({"echo", "printf", "true", ":"})
_GIT_READONLY_SUBCMDS = frozenset({"status", "diff", "log", "rev-parse", "show", "ls-files", "merge-base"})
_GIT_ENV_TAINT_PREFIXES = ("GIT_DIR=", "GIT_WORK_TREE=", "GIT_INDEX_FILE=", "GIT_COMMON_DIR=")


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


def resolve_git_toplevel(path: Path) -> Optional[Path]:
    top = _git_out(path, ["rev-parse", "--show-toplevel"])
    return Path(top).resolve() if top else None


def resolve_git_sha(repo_root: Path, ref: str = "HEAD") -> str:
    return _git_out(repo_root, ["rev-parse", "--verify", f"{ref}^{{commit}}"])


def git_is_ancestor(repo_root: Path, ancestor: str, descendant: str) -> bool:
    if not ancestor or not descendant:
        return False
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


def extract_hook_payload(raw_stdin: str) -> Tuple[str, Optional[str], bool, Optional[str]]:
    """Return (command_str, cwd_opt, had_nonempty_input, parse_error).

    Fail-closed on malformed JSON (never falls back to treating truncated JSON as shell text).
    """
    stripped = raw_stdin.strip()
    if not stripped:
        return "", None, False, None
    try:
        obj = json.loads(stripped)
    except ValueError as exc:
        return "", None, True, f"Malformed JSON hook payload (fail-closed): {exc}"
    if not isinstance(obj, dict):
        return "", None, True, "Hook payload must be a JSON object (fail-closed)"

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

    if not cmd:
        return "", cwd, True, "Unable to extract command from non-empty hook payload (fail-closed)"
    return cmd, cwd, True, None


def _preprocess_shell_cmd(cmd: str) -> Tuple[str, List[str], bool]:
    """Quote-aware POSIX preprocessor:
    - Removes `\\<newline>` line continuations outside single quotes.
    - Strips unquoted `#` comments at word start up to (preserving!) `\\n`.
    - Extracts executable `$(...)` and `` `...` `` command substitutions (including inside double quotes!).
    """
    out: List[str] = []
    embedded: List[str] = []
    n = len(cmd)
    i = 0
    in_single = False
    in_double = False
    word_start = True

    while i < n:
        ch = cmd[i]

        if in_single:
            out.append(ch)
            if ch == "'":
                in_single = False
                word_start = False
            i += 1
            continue

        # Backslash escapes & POSIX line continuations outside single quotes
        if ch == "\\":
            if i + 1 < n and cmd[i + 1] == "\n":
                i += 2
                continue
            if i + 2 < n and cmd[i + 1] == "\r" and cmd[i + 2] == "\n":
                i += 3
                continue
            if i + 1 < n:
                out.append(ch)
                out.append(cmd[i + 1])
                word_start = False
                i += 2
                continue
            out.append(ch)
            i += 1
            continue

        # Executable $(...) or process substitution <(...) / >(...)
        if (ch == "$" or (not in_double and ch in ("<", ">"))) and i + 1 < n and cmd[i + 1] == "(":
            depth = 1
            j = i + 2
            sub_s = False
            sub_d = False
            while j < n and depth > 0:
                c2 = cmd[j]
                if sub_s:
                    if c2 == "'":
                        sub_s = False
                elif c2 == "\\" and j + 1 < n:
                    j += 2
                    continue
                elif sub_d:
                    if c2 == '"':
                        sub_d = False
                else:
                    if c2 == "'":
                        sub_s = True
                    elif c2 == '"':
                        sub_d = True
                    elif c2 == "(":
                        depth += 1
                    elif c2 == ")":
                        depth -= 1
                j += 1
            if depth != 0:
                return "", embedded, False  # Unclosed $(...) / <(...) -> fail closed!
            inner = cmd[i + 2 : j - 1]
            if inner.strip():
                embedded.append(inner)
            out.append("__CMD_SUB__")
            word_start = False
            i = j
            continue

        # Executable backtick `...` command substitution (active unquoted AND inside double quotes!)
        if ch == "`":
            j = i + 1
            buf: List[str] = []
            closed = False
            while j < n:
                c2 = cmd[j]
                if c2 == "\\" and j + 1 < n:
                    buf.append(cmd[j + 1])
                    j += 2
                    continue
                if c2 == "`":
                    closed = True
                    j += 1
                    break
                buf.append(c2)
                j += 1
            if not closed:
                return "", embedded, False  # Unclosed backtick -> fail closed!
            inner = "".join(buf)
            if inner.strip():
                embedded.append(inner)
            out.append("__CMD_SUB__")
            word_start = False
            i = j
            continue

        if in_double:
            out.append(ch)
            if ch == '"':
                in_double = False
                word_start = False
            i += 1
            continue

        # Unquoted state
        if ch == "'":
            in_single = True
            word_start = False
            out.append(ch)
            i += 1
            continue
        if ch == '"':
            in_double = True
            word_start = False
            out.append(ch)
            i += 1
            continue

        # Unquoted `#` at word start begins a shell comment through end of line (preserving `\n`!)
        if ch == "#" and word_start:
            while i < n and cmd[i] != "\n":
                i += 1
            continue

        out.append(ch)
        word_start = ch in (" ", "\t", "\r", "\n", ";", "&", "|", "(", ")")
        i += 1

    if in_single or in_double:
        return "", embedded, False
    return "".join(out), embedded, True


def _split_shell_segments(cleaned: str) -> Tuple[List[Tuple[str, List[str]]], bool, bool]:
    """Tokenize preprocessed shell command; returns ([(prev_sep, tokens), ...], ok, saw_subshell_parens)."""
    try:
        lexer = shlex.shlex(cleaned, posix=True, punctuation_chars=";&|()<>\n")
        lexer.commenters = ""
        lexer.whitespace = " \t\r"
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return [], False, False

    segments: List[Tuple[str, List[str]]] = []
    cur: List[str] = []
    prev_sep = ""
    saw_subshell = False
    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        # Pure command separator (no `<` or `>`)
        if tok and set(tok) <= set(";&|()\n"):
            if "(" in tok or ")" in tok:
                saw_subshell = True
            if cur:
                segments.append((prev_sep, cur))
                cur = []
                prev_sep = tok
            else:
                prev_sep += tok
            i += 1
            continue
        # Redirection operator (`>`, `>>`, `<`, `<<`, `<<<`, `>&`, `<&`, `&>`, `&>>`, `<>`)
        if tok and set(tok) <= set("<>&") and ("<" in tok or ">" in tok):
            if cur and cur[-1].isdigit():
                cur.pop()
            # Keep herestring `<<<` payload visible on shell binaries (`bash <<< "git merge X"`)
            if tok == "<<<" and i + 1 < n:
                cur.append("__HERESTRING__")
                cur.append(tokens[i + 1])
                i += 2
                continue
            # Skip the redirect target token if present and not itself a separator
            if i + 1 < n and not (set(tokens[i + 1]) <= set(";&|()\n")):
                i += 2
            else:
                i += 1
            continue
        cur.append(tok)
        i += 1
    if cur:
        segments.append((prev_sep, cur))
    return segments, True, saw_subshell


def _unwrap_segment(seg: List[str]) -> Tuple[List[str], bool, bool]:
    """Strip shell keywords, env vars, and wrappers.

    Returns (unwrapped_tokens, ctx_tainted, unrecognised_wrapper_opt).
    """
    out = list(seg)
    tainted = False
    unrecognised_opt = False
    changed = True
    while out and changed:
        changed = False
        while out and out[0] in SHELL_KEYWORDS:
            out.pop(0)
            changed = True
        while out and "=" in out[0] and not out[0].startswith("-"):
            assign = out.pop(0)
            if assign.startswith(_GIT_ENV_TAINT_PREFIXES):
                tainted = True
            changed = True
        if out and Path(out[0]).name in CMD_WRAPPERS:
            wrapper = Path(out.pop(0)).name
            changed = True
            if wrapper == "timeout":
                while out and out[0].startswith("-"):
                    flag = out.pop(0)
                    if flag == "--":
                        break
                    if flag in ("-k", "-s", "--kill-after", "--signal") and out:
                        out.pop(0)
                    elif (
                        flag.startswith(("-k", "-s", "--kill-after=", "--signal="))
                        or flag in ("--preserve-status", "--foreground", "-v", "--verbose")
                    ):
                        pass
                    else:
                        unrecognised_opt = True
                if out:
                    out.pop(0)  # DURATION argument
            elif wrapper == "nice":
                while out and out[0].startswith("-"):
                    flag = out.pop(0)
                    if flag == "--":
                        break
                    if flag in ("-n", "--adjustment") and out:
                        out.pop(0)
                    elif (
                        flag.startswith(("-n", "--adjustment="))
                        or (len(flag) > 1 and flag[1:].isdigit())
                    ):
                        pass
                    else:
                        unrecognised_opt = True
            elif wrapper == "xargs":
                while out and out[0].startswith("-"):
                    flag = out.pop(0)
                    if flag == "--":
                        break
                    if flag in ("-I", "-L", "-n", "-P", "-s", "-E", "-d", "-a", "-J", "-R") and out:
                        out.pop(0)
                    elif (
                        (len(flag) > 2 and flag[:2] in ("-I", "-L", "-n", "-P", "-s", "-E", "-d", "-a", "-J", "-R"))
                        or flag.startswith(("--max-args=", "--max-procs=", "--replace=", "--delimiter=", "--arg-file="))
                        or flag in ("--no-run-if-empty", "--null", "--verbose", "--interactive")
                        or (flag.startswith("-") and not flag.startswith("--") and set(flag[1:]) <= set("0rtpxo"))
                    ):
                        pass
                    else:
                        unrecognised_opt = True
            elif wrapper == "stdbuf":
                while out and out[0].startswith("-"):
                    flag = out.pop(0)
                    if flag in ("-i", "-o", "-e", "--input", "--output", "--error") and out:
                        out.pop(0)
                    elif flag.startswith(("-i", "-o", "-e", "--input=", "--output=", "--error=")):
                        pass
                    else:
                        unrecognised_opt = True
            elif wrapper == "exec":
                while out and out[0].startswith("-"):
                    flag = out.pop(0)
                    if flag == "--":
                        break
                    if flag == "-a" and out:
                        out.pop(0)
                    elif flag.startswith("-") and not flag.startswith("--") and set(flag[1:]) <= set("cla"):
                        if "a" in flag[1:] and out:
                            out.pop(0)
                    else:
                        unrecognised_opt = True
            elif wrapper == "env":
                while out and out[0].startswith("-"):
                    flag = out.pop(0)
                    if flag == "--":
                        break
                    if flag in ("-C", "--chdir") and out:
                        out.pop(0)
                        tainted = True
                    elif flag.startswith("--chdir="):
                        tainted = True
                    elif flag in ("-u", "--unset") and out:
                        out.pop(0)
                    elif flag.startswith("--unset=") or flag in ("-i", "--ignore-environment", "-0", "--null", "-v", "--debug"):
                        pass
                    elif flag in ("-S", "--split-string") and out:
                        raw_s = out.pop(0)
                        try:
                            out = shlex.split(raw_s) + out
                        except ValueError:
                            unrecognised_opt = True
                    elif flag.startswith("--split-string="):
                        raw_s = flag.split("=", 1)[1]
                        try:
                            out = shlex.split(raw_s) + out
                        except ValueError:
                            unrecognised_opt = True
                    elif flag.startswith("-S") and len(flag) > 2:
                        try:
                            out = shlex.split(flag[2:]) + out
                        except ValueError:
                            unrecognised_opt = True
                    elif flag.startswith("-") and not flag.startswith("--") and flag.endswith("S") and set(flag[1:-1]) <= set("iv0") and out:
                        raw_s = out.pop(0)
                        try:
                            out = shlex.split(raw_s) + out
                        except ValueError:
                            unrecognised_opt = True
                    else:
                        unrecognised_opt = True
                while out and "=" in out[0] and not out[0].startswith("-"):
                    assign = out.pop(0)
                    if assign.startswith(_GIT_ENV_TAINT_PREFIXES):
                        tainted = True
            elif wrapper == "sudo":
                while out and out[0].startswith("-"):
                    flag = out.pop(0)
                    if flag == "--":
                        break
                    if flag in ("-u", "-g", "-C", "-D") and out:
                        if flag == "-D":
                            tainted = True
                        out.pop(0)
                    elif (
                        (len(flag) > 2 and flag[:2] in ("-u", "-g", "-C", "-D"))
                        or (flag.startswith("-") and not flag.startswith("--") and set(flag[1:]) <= set("EnHPSkKv"))
                    ):
                        if flag.startswith("-D"):
                            tainted = True
                    else:
                        unrecognised_opt = True
                while out and "=" in out[0] and not out[0].startswith("-"):
                    assign = out.pop(0)
                    if assign.startswith(_GIT_ENV_TAINT_PREFIXES):
                        tainted = True
            else:
                # command / nohup / time
                while out and out[0].startswith("-"):
                    flag = out.pop(0)
                    if flag == "--":
                        break
                    if flag not in ("-p", "-v", "-V"):
                        unrecognised_opt = True
                while out and "=" in out[0] and not out[0].startswith("-"):
                    assign = out.pop(0)
                    if assign.startswith(_GIT_ENV_TAINT_PREFIXES):
                        tainted = True
    return out, tainted, unrecognised_opt


def _parse_git_prefix(rest: List[str]) -> Tuple[Optional[str], str, List[str], bool]:
    """Parse `git [global opts] <subcmd> [args...]`; accumulates repeated `-C` dirs in order."""
    target_dir: Optional[str] = None
    dynamic_ctx = False
    i = 0
    while i < len(rest):
        tok = rest[i]
        if tok == "-C" and i + 1 < len(rest):
            d = rest[i + 1]
            if target_dir is None or os.path.isabs(d):
                target_dir = d
            else:
                target_dir = os.path.join(target_dir, d)
            i += 2
        elif tok in ("--git-dir", "--work-tree", "--namespace") and i + 1 < len(rest):
            dynamic_ctx = True
            i += 2
        elif tok.startswith(("--git-dir=", "--work-tree=")):
            dynamic_ctx = True
            i += 1
        elif tok == "-c" and i + 1 < len(rest):
            i += 2
        elif tok.startswith("-"):
            i += 1
        else:
            return target_dir, tok, rest[i + 1 :], dynamic_ctx
    return target_dir, "", [], dynamic_ctx


def inspect_merge_commands(cmd: str, *, _depth: int = 0) -> List[Dict[str, Any]]:
    """Return EVERY real merge operation found in `cmd` with strict allowlist cross-segment tainting."""
    if _depth > 4:
        return [{"kind": "unparseable_merge", "reason": "Nested shell recursion depth exceeded"}]

    cleaned, embedded_cmds, pre_ok = _preprocess_shell_cmd(cmd)
    if not pre_ok:
        if _RAW_MERGE_HINT_RE.search(cmd):
            return [{"kind": "unparseable_merge", "reason": "Unclosed quote or command substitution containing merge token"}]
        return []

    merges: List[Dict[str, Any]] = []
    # First inspect every extracted `$(...)`, `<(...)`, and backtick substitution — never allow exemptions!
    for sub in embedded_cmds:
        for sub_m in inspect_merge_commands(sub, _depth=_depth + 1):
            sub_m["context_tainted"] = True
            merges.append(sub_m)

    segments, ok, saw_subshell = _split_shell_segments(cleaned)
    if not ok:
        if _RAW_MERGE_HINT_RE.search(cmd):
            merges.append({"kind": "unparseable_merge", "reason": "Shell parse error on command containing merge token"})
        return merges

    # Strict allowlist rule (Opus R5 P2-2 / P2-3):
    # ONLY read-only commands (`echo`, `printf`, `true`, `:`, `git status/diff/log/rev-parse/...`) leave
    # context untainted; `git fetch` sets `prior_fetch_only` (allowing pinned 40-char SHAs ONLY);
    # EVERY OTHER preceding segment (including `git co`, `git commit`, `git rebase`, `git pull`, `builtin cd`,
    # `export GIT_DIR=...`, subshells, etc.) taints subsequent merges fail-closed!
    context_tainted = saw_subshell
    prior_fetch_only = False

    for prev_sep, raw_seg in segments:
        seg, wrap_tainted, unrec_opt = _unwrap_segment(raw_seg)
        if unrec_opt:
            seg_text = " ".join(raw_seg)
            feeds_shell = ("|" in prev_sep.replace("||", "")) and (
                any(Path(t).name in SUBSHELL_BINS for t in raw_seg)
                or (
                    any(Path(t).name == "sudo" for t in raw_seg)
                    and any(re.match(r"^(?:-[ABbEHKkNnPSv]*[si].*|--(?:shell|login))$", t) for t in raw_seg)
                )
            )
            if _RAW_MERGE_HINT_RE.search(cmd if feeds_shell else seg_text):
                merges.append(
                    {
                        "kind": "unparseable_merge",
                        "reason": "Unrecognised wrapper option on command segment containing merge-like token (fail-closed)",
                    }
                )
            context_tainted = True
            continue
        if not seg:
            if wrap_tainted:
                context_tainted = True
            continue
        exe = Path(seg[0]).name
        rest = seg[1:]

        # Unwrap `eval '...'` recursively AND taint subsequent segments!
        if exe == "eval" and rest:
            sub_m = inspect_merge_commands(" ".join(rest), _depth=_depth + 1)
            for m in sub_m:
                m["context_tainted"] = True
            merges.extend(sub_m)
            context_tainted = True
            continue

        # Unwrap `bash -c '...'`, `bash <<< '...'`, or ONLY genuinely piped `... | bash`!
        if exe in SUBSHELL_BINS:
            unwrapped_any = False
            i = 0
            while i < len(rest):
                tok = rest[i]
                if tok == "__HERESTRING__" and i + 1 < len(rest):
                    sub_m = inspect_merge_commands(rest[i + 1], _depth=_depth + 1)
                    for m in sub_m:
                        m["context_tainted"] = True
                    merges.extend(sub_m)
                    unwrapped_any = True
                    i += 2
                    continue
                if tok == "-c" or (tok.startswith("-") and not tok.startswith("--") and "c" in tok[1:]):
                    if i + 1 < len(rest):
                        sub_m = inspect_merge_commands(rest[i + 1], _depth=_depth + 1)
                        for m in sub_m:
                            m["context_tainted"] = True
                        merges.extend(sub_m)
                        unwrapped_any = True
                    break
                i += 1
            if not unwrapped_any and ("|" in prev_sep.replace("||", "")) and _RAW_MERGE_HINT_RE.search(cmd):
                merges.append(
                    {
                        "kind": "unparseable_merge",
                        "reason": f"Piped shell invocation (| {exe}) with merge-like command cannot be statically verified",
                    }
                )
            context_tainted = True
            continue

        if exe == "git":
            target_dir, subcmd, sub_args, dyn_ctx = _parse_git_prefix(rest)
            seg_tainted = context_tainted or wrap_tainted or dyn_ctx

            if subcmd in _GIT_READONLY_SUBCMDS:
                if wrap_tainted or dyn_ctx:
                    context_tainted = True
                continue

            if subcmd == "fetch":
                prior_fetch_only = True
                if wrap_tainted or dyn_ctx:
                    context_tainted = True
                continue

            if subcmd == "pull":
                merges.append(
                    {
                        "kind": "git_pull",
                        "repo_dir": target_dir,
                        "context_tainted": seg_tainted,
                        "args": sub_args,
                    }
                )
                context_tainted = True
                continue

            if subcmd == "merge":
                ff_mode = "default"  # track LAST ff flag (`--ff-only --no-ff` -> `no-ff`!)
                refs: List[str] = []
                after_dashdash = False
                is_abort_or_quit = False
                is_continue = False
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
                    elif a in ("--abort", "--quit"):
                        is_abort_or_quit = True
                        j += 1
                    elif a == "--continue":
                        is_continue = True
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
                    elif a in _GIT_MERGE_ARG_OPTS and j + 1 < len(sub_args):
                        j += 2
                    elif a.startswith("-"):
                        j += 1
                    else:
                        refs.append(a)
                        j += 1

                if is_abort_or_quit:
                    continue
                # Pinned 40-char SHA exemption applies ONLY to `git fetch` (NEVER to `git commit` or arbitrary commands!)
                ref_tainted = prior_fetch_only and not (len(refs) == 1 and bool(_FULL_SHA_RE.match(refs[0])))
                merges.append(
                    {
                        "kind": "git_merge",
                        "repo_dir": target_dir,
                        "context_tainted": seg_tainted or ref_tainted,
                        "ref_tainted": ref_tainted and not seg_tainted,
                        "is_continue": is_continue,
                        "ff_mode": ff_mode,
                        "refs": refs,
                    }
                )
                context_tainted = True
                continue

            # ANY other git subcommand (`checkout`, `switch`, `co`, `commit`, `rebase`, `cherry-pick`, etc.) taints!
            context_tainted = True
            continue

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
                            "repo_dir": None,
                            "context_tainted": context_tainted or wrap_tainted,
                            "gh_repo": gh_repo,
                            "pr_ref": pr_ref,
                            "match_head_commit": match_head,
                        }
                    )
                    context_tainted = True
                    continue

            elif len(gh_rest) >= 2 and gh_rest[0] == "api":
                joined_api = " ".join(gh_rest[1:])
                if any(_GH_API_MERGE_RE.search(t) for t in gh_rest[1:]) or "mergePullRequest" in joined_api:
                    merges.append({"kind": "gh_api_merge", "raw": joined_api[:120]})
                    context_tainted = True
                    continue

            context_tainted = True
            continue

        # Read-only harmless prefixes leave context clean; everything else taints subsequent merges!
        if exe not in _READONLY_CMDS or wrap_tainted:
            context_tainted = True

    return merges


def _norm_artifact_path(p: str) -> str:
    return os.path.normpath(p.replace("\\", "/"))


def _collect_valid_run_artifacts(report: Dict[str, Any]) -> Tuple[Set[str], Dict[str, int]]:
    """Build exact normalized artifact paths and per-run basename uniqueness counts."""
    exact: Set[str] = set()
    unique_items: List[str] = []

    for rel in report.get("screenshots_discovered") or []:
        if isinstance(rel, str) and rel.strip():
            norm = _norm_artifact_path(rel.strip())
            exact.add(norm)
            unique_items.append(norm)

    sheets_map = report.get("contact_sheets") if isinstance(report.get("contact_sheets"), dict) else {}
    for slist in sheets_map.values():
        if not isinstance(slist, list):
            continue
        for item in slist:
            if not isinstance(item, dict):
                continue
            canon_for_count: Optional[str] = None
            for key in ("rel_path", "out_path"):
                val = item.get(key)
                if isinstance(val, str) and val.strip():
                    norm = _norm_artifact_path(val.strip())
                    exact.add(norm)
                    if canon_for_count is None:
                        canon_for_count = norm
            if canon_for_count is not None:
                unique_items.append(canon_for_count)

    basename_counts: Dict[str, int] = {}
    for item in set(unique_items):
        bn = Path(item).name
        basename_counts[bn] = basename_counts.get(bn, 0) + 1
    return exact, basename_counts


def _is_valid_run_artifact(cited: str, exact_paths: Set[str], basename_counts: Dict[str, int]) -> bool:
    """Require exact normalized path whenever directory components are given; bare basename ONLY if unique in run."""
    raw = cited.strip()
    if not raw or not exact_paths:
        return False
    if "/" in raw or "\\" in raw:
        return _norm_artifact_path(raw) in exact_paths
    return basename_counts.get(raw, 0) == 1


def validate_auditor_report(
    aud: Any,
    *,
    filename: str,
    expected_run_id: str,
    expected_sha: str,
    valid_exact_paths: Set[str],
    valid_basename_counts: Dict[str, int],
    blocking_severities: Set[str],
) -> Tuple[List[str], List[Dict[str, Any]], Optional[str]]:
    """Strict full bug-report.schema.json + provenance + exact artifact membership validator."""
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
    if not isinstance(status, str) or status not in VALID_STATUSES:
        errs.append(f"Auditor '{aud_id}' invalid status={status!r}")
    elif status == "FAIL":
        errs.append(f"Auditor '{aud_id}' reported status=FAIL")

    checked = aud["checked_artifacts"]
    if not isinstance(checked, list) or not checked or not all(isinstance(x, str) and x.strip() for x in checked):
        errs.append(f"Auditor '{aud_id}' must list at least one non-empty checked_artifacts entry")
    elif not valid_exact_paths:
        errs.append(f"Run {expected_run_id} recorded no verifiable visual artifacts for auditor '{aud_id}'")
    else:
        unknown_arts = [
            a for a in checked if not _is_valid_run_artifact(a, valid_exact_paths, valid_basename_counts)
        ]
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
            if not isinstance(sev, str) or sev not in VALID_SEVERITIES:
                errs.append(f"Auditor '{aud_id}' finding[{idx}] invalid severity={sev!r}")
                continue
            if not isinstance(cat, str) or cat not in VALID_CATEGORIES:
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
                if not _is_valid_run_artifact(ev_p, valid_exact_paths, valid_basename_counts):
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


def load_batch_manifest(batch_manifest_path: Path) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Strictly load and validate a Wave Batch manifest JSON."""
    if not batch_manifest_path.is_file():
        return None, f"Batch manifest missing: {batch_manifest_path}"
    try:
        bm = json.loads(batch_manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return None, f"Batch manifest unreadable JSON ({batch_manifest_path}): {exc}"
    if not isinstance(bm, dict):
        return None, f"Batch manifest root must be a JSON object ({batch_manifest_path})"

    base_sha = bm.get("base_sha")
    batch_sha = bm.get("batch_sha")
    pr_heads = bm.get("pr_heads")
    if not isinstance(base_sha, str) or len(base_sha.strip()) < 7:
        return None, "Batch manifest missing valid 'base_sha'"
    if not isinstance(batch_sha, str) or len(batch_sha.strip()) < 7:
        return None, "Batch manifest missing valid 'batch_sha'"
    if not isinstance(pr_heads, list) or not pr_heads:
        return None, "Batch manifest missing non-empty 'pr_heads' array"
    shas: Set[str] = set()
    for idx, item in enumerate(pr_heads):
        if not isinstance(item, dict) or not isinstance(item.get("sha"), str) or len(item["sha"].strip()) < 7:
            return None, f"Batch manifest pr_heads[{idx}] missing valid 'sha'"
        shas.add(item["sha"].strip())
    return {"base_sha": base_sha.strip(), "batch_sha": batch_sha.strip(), "pr_shas": shas, "raw": bm}, None


def _load_trusted_manifest_policy(
    manifest_path: Path,
    repo_root: Path,
    profile: str,
) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """Validate manifest via shared `qa_runner` resolver so gate and runner ALWAYS agree."""
    if not manifest_path.is_file():
        return None, [f"Trusted manifest missing: {manifest_path} (pass --no-manifest only for explicit opt-out)"]
    try:
        m = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return None, [f"Trusted manifest unreadable JSON ({manifest_path}): {exc}"]

    val_errs = qr.validate_manifest(m, repo_root)
    if val_errs:
        return None, [f"Trusted manifest invalid ({manifest_path}): {val_errs[0]}"]

    try:
        _, req_layers, p_cfg = qr.resolve_profile_and_layers(m, profile=profile or "merge", raw_layers=None)
    except ValueError as exc:
        return None, [f"Profile '{profile}' not valid in trusted manifest: {exc}"]

    groups = m.get("auditor_groups") if isinstance(m.get("auditor_groups"), list) else []
    all_groups = [str(g["id"]) for g in groups if isinstance(g, dict) and g.get("id")]
    non_opt_groups = [str(g["id"]) for g in groups if isinstance(g, dict) and g.get("id") and not g.get("optional", False)]
    conv = m.get("convergence") if isinstance(m.get("convergence"), dict) else {}
    raw_sevs = conv.get("fail_on_severities") or DEFAULT_FAIL_SEVERITIES
    blocking_sevs = {str(s).upper() for s in raw_sevs}

    return {
        "required_layers": req_layers,
        "require_auditors": bool(p_cfg.get("require_auditors", False)),
        "required_groups": non_opt_groups,
        "allowed_groups": all_groups,
        "blocking_severities": blocking_sevs,
    }, []


def evaluate_merge_gate(
    report_path: Path,
    *,
    repo_root: Path = Path("."),
    manifest_path: Optional[Path] = None,
    no_manifest: bool = False,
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

    # Strictly validate --batch-manifest whenever supplied!
    batch_ok_sha = False
    if batch_manifest_path is not None:
        bm, bm_err = load_batch_manifest(batch_manifest_path)
        if bm_err:
            reasons.append(bm_err)
        elif bm is not None and target_sha:
            if (
                bm["batch_sha"] == report_sha
                and target_sha in bm["pr_shas"]
                and git_is_ancestor(repo_root, bm["base_sha"], bm["batch_sha"])
                and git_is_ancestor(repo_root, target_sha, bm["batch_sha"])
            ):
                batch_ok_sha = True
            else:
                reasons.append(
                    f"Batch manifest mismatch or uncontained commit: report_sha={report_sha!r} vs batch_sha={bm['batch_sha']!r}, "
                    f"target_sha={target_sha!r} contained_in_batch={git_is_ancestor(repo_root, target_sha, bm['batch_sha'])}"
                )

    if not target_sha:
        reasons.append("Unable to resolve target commit SHA (fail-closed)")
    elif batch_manifest_path is None and report_sha != target_sha:
        reasons.append(f"Stale QA report: report commit_sha={report_sha!r} != expected={target_sha!r}")
    elif batch_manifest_path is not None and not batch_ok_sha and report_sha != target_sha:
        reasons.append(f"Stale QA report: report commit_sha={report_sha!r} != expected={target_sha!r}")

    if report_sha and report_sha_end != report_sha:
        reasons.append(f"HEAD changed mid-QA-run: start={report_sha!r} != end={report_sha_end!r}")
    if not run_id:
        reasons.append("QA report missing run_id")

    if report.get("status") != "PASS" or report.get("passed") is not True:
        reasons.append(f"QA summary did not pass (status={report.get('status')!r}, passed={report.get('passed')!r})")

    # Gate-side policy enforcement (NEVER trust report's self-exemptions or non-boolean `fast`!).
    valid_profiles = allowed_profiles if allowed_profiles is not None else {"merge", "release"}
    if profile not in valid_profiles:
        reasons.append(f"Report profile {profile!r} is not authorized for merge gate (allowed: {sorted(valid_profiles)})")

    if not isinstance(report.get("fast"), bool):
        reasons.append(f"Report 'fast' must be a boolean, got {report.get('fast')!r}")
    elif not allow_fast and report.get("fast") is not False:
        reasons.append("Fast-mode QA report cannot authorize merge gate (re-run without --fast)")

    if report.get("allow_stale_screenshots") is True:
        reasons.append("Report used --allow-stale-screenshots and cannot authorize merge gate")

    if not allow_dirty:
        if report.get("tree_clean_start") is not True or report.get("tree_clean_end") is not True:
            reasons.append(
                f"QA ran on a dirty working tree (start={report.get('tree_clean_start')!r}, end={report.get('tree_clean_end')!r})"
            )

    # Reconcile trusted manifest policy via shared qa_runner resolver!
    trusted_policy: Optional[Dict[str, Any]] = None
    if not no_manifest:
        resolved_manifest = manifest_path if manifest_path is not None else (repo_root / "qa-engine.json")
        trusted_policy, m_errs = _load_trusted_manifest_policy(resolved_manifest, repo_root, profile)
        reasons.extend(m_errs)

    if require_layers:
        expected_layers = [qr.LAYER_ALIASES.get(x.lower(), x) for x in require_layers]
    elif trusted_policy is not None:
        expected_layers = list(trusted_policy["required_layers"])
    else:
        expected_layers = [qr.LAYER_ALIASES.get(str(x).lower(), str(x)) for x in (report.get("required_layers") or [])]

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

    # Authoritative blocking severities come ONLY from CLI --fail-on or trusted manifest (NEVER from report!).
    if fail_severities is not None:
        blocking_sevs = {s.upper() for s in fail_severities}
    elif trusted_policy is not None:
        blocking_sevs = set(trusted_policy["blocking_severities"])
    else:
        blocking_sevs = set(DEFAULT_FAIL_SEVERITIES)

    if trusted_policy is not None:
        require_auditors = bool(trusted_policy["require_auditors"])
        required_groups = list(trusted_policy["required_groups"]) if require_auditors else []
        allowed_groups = list(trusted_policy["allowed_groups"])
    else:
        require_auditors = bool(report.get("require_auditors"))
        report_all_groups = [
            str(g["id"]) for g in (report.get("auditor_groups") or []) if isinstance(g, dict) and g.get("id")
        ]
        required_groups = [str(g) for g in (report.get("required_auditor_groups") or [])] if require_auditors else []
        allowed_groups = report_all_groups or required_groups

    must_check_auditors = require_auditors or bool(required_groups) or explicit_auditor_dir

    resolved_aud_dir = auditor_dir
    if resolved_aud_dir is None and report.get("auditor_dir"):
        resolved_aud_dir = Path(str(report["auditor_dir"]))
    if resolved_aud_dir is None:
        resolved_aud_dir = report_path.parent / "auditors"

    valid_exact_paths, valid_basename_counts = _collect_valid_run_artifacts(report)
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
                    valid_exact_paths=valid_exact_paths,
                    valid_basename_counts=valid_basename_counts,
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


def _resolve_rel(path: Optional[Path], base: Path) -> Optional[Path]:
    if path is None:
        return None
    return path if path.is_absolute() else (base / path).resolve()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Fail-closed run/commit-pinned merge gate for Zero-Touch QA (v2.3)")
    parser.add_argument("--report", type=Path, default=Path("dist/qa-reports/latest-merge-summary.json"))
    parser.add_argument("--repo", type=Path, default=Path("."))
    parser.add_argument("--manifest", type=Path, default=None, help="Optional trusted qa-engine.json manifest")
    parser.add_argument("--no-manifest", action="store_true", help="Explicit opt-out when validating standalone reports without qa-engine.json")
    parser.add_argument("--batch-manifest", type=Path, default=None, help="Verified Wave Batch manifest JSON")
    parser.add_argument("--expected-sha", default=None, help="Commit SHA assertion to verify against")
    parser.add_argument("--auditor-dir", type=Path, default=None)
    parser.add_argument("--require-layers", default="", help="Comma-separated required layer names")
    parser.add_argument("--allow-profile", default="", help="Comma-separated allowed profiles (default: merge,release)")
    parser.add_argument("--fail-on", default="", help="Comma-separated blocking severities (default from manifest or P0,P1,P2)")
    parser.add_argument("--allow-fast", action="store_true")
    parser.add_argument("--allow-dirty", action="store_true")
    parser.add_argument("--hook-stdin", action="store_true", help="PreToolUse hook mode: gate real merge commands")
    parser.add_argument(
        "--hook-format",
        choices=["antigravity", "claude", "codex", "generic"],
        default="antigravity",
        help="Hook denial output format (`generic` emits JSON on stderr and exits 2 for any custom harness/CI/git wrapper)",
    )
    args = parser.parse_args(argv)

    try:
        repo_root = args.repo
        report_path = args.report
        manifest_path = args.manifest
        batch_manifest_path = args.batch_manifest
        auditor_dir = args.auditor_dir
        req_layers = [s.strip() for s in args.require_layers.split(",") if s.strip()]
        fail_sevs = {s.strip().upper() for s in args.fail_on.split(",") if s.strip()} or None
        allowed_profiles = {s.strip() for s in args.allow_profile.split(",") if s.strip()} or None

        if args.hook_stdin:
            cmd_str, payload_cwd, had_input, parse_err = extract_hook_payload(sys.stdin.read())
            if parse_err:
                return _emit_hook_deny(args.hook_format, f"QA merge gate fail-closed: {parse_err}")
            if not had_input or not cmd_str:
                return 0

            base_cwd = Path(payload_cwd).resolve() if payload_cwd else Path.cwd().resolve()
            # Resolve relative --repo / --batch-manifest / --auditor-dir / --manifest against payload cwd!
            if not repo_root.is_absolute():
                if str(repo_root) == ".":
                    top = resolve_git_toplevel(base_cwd)
                    repo_root = top if top is not None else base_cwd
                else:
                    repo_root = (base_cwd / repo_root).resolve()
            else:
                repo_root = repo_root.resolve()

            # Resolve relative --report / --manifest / --batch-manifest / --auditor-dir with repo_root fallback (Opus P3-1)!
            if not report_path.is_absolute():
                cand_cwd = (base_cwd / report_path).resolve()
                report_path = cand_cwd if cand_cwd.is_file() else (repo_root / report_path).resolve()
            if manifest_path is not None and not manifest_path.is_absolute():
                cand_m = (base_cwd / manifest_path).resolve()
                manifest_path = cand_m if cand_m.is_file() else (repo_root / manifest_path).resolve()
            if batch_manifest_path is not None and not batch_manifest_path.is_absolute():
                cand_bm = (base_cwd / batch_manifest_path).resolve()
                batch_manifest_path = cand_bm if cand_bm.is_file() else (repo_root / batch_manifest_path).resolve()
            if auditor_dir is not None and not auditor_dir.is_absolute():
                cand_ad = (base_cwd / auditor_dir).resolve()
                auditor_dir = cand_ad if cand_ad.is_dir() else (repo_root / auditor_dir).resolve()

            merges = inspect_merge_commands(cmd_str)
            if not merges:
                return 0

            # Pre-validate explicit batch manifest once before granting ANY batch exception!
            validated_bm: Optional[Dict[str, Any]] = None
            if batch_manifest_path is not None:
                validated_bm, bm_err = load_batch_manifest(batch_manifest_path)
                if bm_err:
                    return _emit_hook_deny(args.hook_format, f"QA merge gate fail-closed: {bm_err}")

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
                if m.get("context_tainted"):
                    if m.get("ref_tainted"):
                        return _emit_hook_deny(
                            args.hook_format,
                            "QA merge gate fail-closed: ref-mutating command (e.g. git fetch) precedes merge without a pinned 40-char commit SHA; run fetch and merge separately or pass the exact commit SHA.",
                        )
                    return _emit_hook_deny(
                        args.hook_format,
                        "QA merge gate fail-closed: command combines branch/directory/subshell state changes with merge; run the merge as a standalone command.",
                    )

                # Resolve per-merge repo dir (honouring standalone `git -C <dir>`)
                if m.get("repo_dir"):
                    raw_dir = Path(m["repo_dir"])
                    cand_dir = raw_dir if raw_dir.is_absolute() else (base_cwd / raw_dir).resolve()
                    top_m = resolve_git_toplevel(cand_dir)
                    m_repo = top_m if top_m is not None else cand_dir
                else:
                    m_repo = repo_root

                # Re-anchor default relative report/manifest to m_repo if `git -C` switched repos!
                m_report = args.report if args.report.is_absolute() else (m_repo / args.report).resolve()
                if m_repo == repo_root:
                    m_report = report_path
                m_manifest = manifest_path if manifest_path is not None else None

                if kind == "git_pull":
                    cur_branch = resolve_current_branch(m_repo)
                    if cur_branch and cur_branch not in PROTECTED_BRANCHES:
                        continue
                    return _emit_hook_deny(
                        args.hook_format,
                        f"QA merge gate blocked: `git pull` on protected branch {cur_branch!r} merges unverified remote commits; run `git fetch` then merge a QA-verified commit SHA.",
                    )

                resolved_target_sha = ""
                if kind == "git_merge":
                    cur_branch = resolve_current_branch(m_repo)
                    dest_ref = "HEAD"
                    refs = m.get("refs") or []
                    ff_mode = m.get("ff_mode", "default")

                    # Allow Lean SDLC Round 2+ Takeover `--ff-only` and `--continue` ONLY on non-protected branches!
                    if (ff_mode == "ff-only" or m.get("is_continue")) and cur_branch and cur_branch not in PROTECTED_BRANCHES:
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
                    resolved_target_sha = resolve_git_sha(m_repo, refs[0])
                    if not resolved_target_sha:
                        return _emit_hook_deny(
                            args.hook_format,
                            f"QA merge gate fail-closed: unable to resolve incoming merge ref {refs[0]!r}.",
                        )

                    dest_sha = resolve_git_sha(m_repo, dest_ref)
                    if not dest_sha:
                        return _emit_hook_deny(
                            args.hook_format,
                            f"QA merge gate fail-closed: unable to resolve destination ref {dest_ref!r}.",
                        )

                    # Check ancestry unless a VALIDATED batch manifest proves BOTH:
                    #   (a) bm_base AND resolved_target_sha are real ancestors of bm_batch (Opus P3-2!), AND
                    #   (b) dest_sha is strictly on the bm_base..bm_batch landing chain!
                    batch_covers_ancestry = False
                    if validated_bm is not None and resolved_target_sha in validated_bm["pr_shas"]:
                        bm_base = validated_bm["base_sha"]
                        bm_batch = validated_bm["batch_sha"]
                        if (
                            git_is_ancestor(m_repo, bm_base, bm_batch)
                            and git_is_ancestor(m_repo, resolved_target_sha, bm_batch)
                            and (
                                dest_sha == bm_base
                                or (git_is_ancestor(m_repo, bm_base, dest_sha) and git_is_ancestor(m_repo, dest_sha, bm_batch))
                            )
                        ):
                            batch_covers_ancestry = True

                    if not batch_covers_ancestry and not git_is_ancestor(m_repo, dest_sha, resolved_target_sha):
                        return _emit_hook_deny(
                            args.hook_format,
                            f"QA merge gate blocked: destination {dest_ref} ({dest_sha[:12]}) is not an ancestor of incoming ref {refs[0]!r} ({resolved_target_sha[:12]}); sync/rebase and re-run QA on the combined tree (or pass a valid --batch-manifest).",
                        )

                elif kind == "gh_pr_merge":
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
                    resolved_target_sha = resolved_pr_sha

                # In hook mode, --expected-sha is an ADDITIONAL equality assertion (never bypasses target resolution!).
                if args.expected_sha and resolved_target_sha != args.expected_sha:
                    return _emit_hook_deny(
                        args.hook_format,
                        f"QA merge gate blocked: resolved merge target {resolved_target_sha!r} != --expected-sha {args.expected_sha!r}.",
                    )

                ok, detail = evaluate_merge_gate(
                    m_report,
                    repo_root=m_repo,
                    manifest_path=m_manifest,
                    no_manifest=args.no_manifest,
                    expected_sha=resolved_target_sha,
                    batch_manifest_path=batch_manifest_path,
                    auditor_dir=auditor_dir,
                    explicit_auditor_dir=auditor_dir is not None,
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
            no_manifest=args.no_manifest,
            expected_sha=args.expected_sha,
            batch_manifest_path=batch_manifest_path,
            auditor_dir=auditor_dir,
            explicit_auditor_dir=auditor_dir is not None,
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
