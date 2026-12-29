# `zero-touch-qa` — Multi-Harness Adapters, Merge Hooks & MCP Boundary

## 1. Skill + Trusted Manifest + CLI vs. Optional MCP Sensors
- **Core QA is ALWAYS CLI + Manifest** (`qa_runner.py` + `qa_merge_gate.py`): deterministic exit codes, seeded replays, CI parity, zero context bloat.
- **Optional MCP Sensors ONLY for ad-hoc live UI exploration:** Playwright/Chrome DevTools MCP (Web), `Peekaboo` / `AXUIElement` MCP inside isolated VM (macOS), Device/Simulator MCP (Mobile).

## 2. Per-Harness PreToolUse Merge Hook Contracts
Use protected-branch CI as the authoritative server-side gate. For local PreToolUse safety hooks, ALWAYS pass the matching `--hook-format` so denials actually block:

### Antigravity (`.agents/hooks.json` — exit `0` + `{"decision":"deny"}`)
Antigravity sends `{"toolCall": {"args": {"CommandLine": "...", "Cwd": "..."}}}` (or top-level `cwd`) and resolves relative hook paths from `.agents/`. `qa_merge_gate.py` extracts `toolCall.args.CommandLine` and resolves relative `--repo` / `--report` paths against payload `cwd`:
```json
{
  "qa-merge-guard": {
    "PreToolUse": [
      {
        "matcher": "run_command",
        "hooks": [
          {
            "type": "command",
            "command": "python3 ~/.agents/skills/zero-touch-qa/scripts/qa_merge_gate.py --hook-stdin --hook-format antigravity --report dist/qa-reports/latest-merge-summary.json"
          }
        ]
      }
    ]
  }
}
```

### Claude Code (`.claude/settings.json` — exit `2` blocks PreToolUse)
```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash",
        "hooks": [
          {
            "type": "command",
            "command": "python3 ~/.claude/skills/zero-touch-qa/scripts/qa_merge_gate.py --hook-stdin --hook-format claude --report dist/qa-reports/latest-merge-summary.json"
          }
        ]
      }
    ]
  }
}
```

### Codex CLI / Wrapper Pre-Merge Guard (`--hook-format codex` — exit `2` + JSON denial on stderr)
Codex CLI does not share Claude's `.claude/settings.json` schema; invoke `--hook-format codex` from a Codex pre-merge wrapper or shell guard (reads `{"arguments": {"CommandLine": "..."}}` or `{"command": "..."}` on stdin, emits `{"decision":"deny","reason":"..."}` on stderr, and exits `2` on block):
```bash
printf '{"command":"gh pr merge 42 --squash --match-head-commit %s"}\n' "$HEAD_SHA" | \
  python3 ~/.agents/skills/zero-touch-qa/scripts/qa_merge_gate.py \
    --hook-stdin --hook-format codex \
    --report dist/qa-reports/latest-merge-summary.json
```

### Merge Flow Interoperability Rules
- **`gh pr merge`:** Always pass `--match-head-commit <exact_sha>` so GitHub refuses merges if a commit lands between hook check and execution.
- **`git merge <ref>`:** Resolves the incoming `<ref>` commit SHA (not destination HEAD!) and requires `HEAD` to be an ancestor of `<ref>` (so no untested 3-way tree is synthesized) unless `--batch-manifest` is provided.
- **Lean SDLC allowances:** On non-protected feature branches, standalone `git merge --ff-only` (Round 2+ Reviewer Takeover), `git merge --continue` (finishing a conflicted feature-branch sync), and `git merge main` / `origin/main` (post-wave sync) pass without blocking.
- **`git pull` on protected branches:** `git pull` (including `git pull --ff-only origin main`) on `main`/`master` is blocked by default because it merges unverified remote commits directly; run `git fetch` first, then merge a QA-verified commit SHA.
- **Wave Batch CI & Low-risk PRs:** Pass `--batch-manifest batch-manifest.json` when landing PRs tested together on `batch_sha`. For docs-only (`Low`) PRs (never control files like `AGENTS.md`/`SKILL.md`), either define a lightweight `docs` profile in `qa-engine.json` (`--allow-profile docs`) or land via protected-branch CI.
- **Standalone merges & defense-in-depth scope:** Only standalone merges/`git pull` commands (or those preceded strictly by read-only allowlisted commands: `echo`, `printf`, `true`, `:`, and `git status`/`diff`/`log`/`rev-parse`/`show`/`ls-files`/`merge-base`) are eligible for feature-branch exemptions; chained state-changing prefixes (e.g. `git checkout ... && git merge ...`, `cd ... && git pull`, `git fetch && git merge ...`) fail closed so each merge or pull runs as an unambiguous standalone command. Local PreToolUse hooks are defense-in-depth for standard CLI invocations; protected-branch CI remains the authoritative server-side merge gate against arbitrary scripts/APIs.

## 3. Running Layer 4 Parallel Specialist Auditors
- **Antigravity:** `run_workflow` (`parallel()` over `required_auditor_groups`) or parallel `invoke_subagent` calls inspecting each group's Contact Sheet PNG(s) + raw zoom when needed.
- **Claude Code:** Parallel `Agent` subagents reading each group's Contact Sheet PNG(s) and writing `<report_dir>/runs/<run_id>/auditors/<group_id>.json`.
- **Codex CLI:** `codex exec --sandbox read-only --output-schema <SKILL_DIR>/schemas/bug-report.schema.json` (schema is 100% strict-mode compliant: `additionalProperties: false` and all keys required).
- **AgentDesk:** Run from Task Thread or dedicated `role: qc` thread on its isolated worktree/VM and paste `qa_merge_gate.py` verbatim output into the PR body.
