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

### Generic / Custom Harness, Git Wrapper, or Codex CLI (`--hook-format generic` or `codex` — exit `2` + JSON denial on stderr)
Use `--hook-format generic` (or `codex`) for **any** custom agent harness, IDE hook, shell wrapper, or CI guard (reads `{"command": "..."}`, `{"CommandLine": "..."}`, `{"arguments": {"CommandLine": "..."}}`, or `{"tool_input": {"command": "..."}}` on stdin, emits `{"decision":"deny","reason":"..."}` on stderr, and exits `2` on block):
```bash
printf '{"command":"git merge feature/x"}\n' | \
  python3 <SKILL_DIR>/scripts/qa_merge_gate.py \
    --hook-stdin --hook-format generic \
    --report dist/qa-reports/latest-merge-summary.json
```

### Merge Flow Interoperability Rules
- **`gh pr merge` (GitHub) / `git merge <ref>` (any Git host — GitHub, GitLab, Bitbucket, Gitea, self-hosted):** For `gh pr merge`, pass `--match-head-commit <exact_sha>`. For `git merge <ref>`, `qa_merge_gate.py` resolves the incoming `<ref>` commit SHA and requires `HEAD` to be an ancestor of `<ref>` unless `--batch-manifest` is provided.
- **Lean SDLC allowances:** On non-protected feature branches, standalone `git merge --ff-only` (Round 2+ Reviewer Takeover), `git merge --continue` (finishing a conflicted feature-branch sync), and `git merge main` / `origin/main` (post-wave sync) pass without blocking.
- **`git pull` on protected branches:** `git pull` (including `git pull --ff-only origin main`) on `main`/`master` is blocked by default because it merges unverified remote commits directly; run `git fetch` first, then merge a QA-verified commit SHA.
- **Wave Batch CI & Low-risk PRs:** Pass `--batch-manifest batch-manifest.json` when landing PRs tested together on `batch_sha`. For docs-only (`Low`) PRs (never control files like `AGENTS.md`/`SKILL.md`), either define a lightweight `docs` profile in `qa-engine.json` (`--allow-profile docs`) or land via protected-branch CI.
- **Standalone merges & defense-in-depth scope:** Only standalone merges/`git pull` commands (or those preceded strictly by read-only allowlisted commands: `echo`, `printf`, `true`, `:`, and `git status`/`diff`/`log`/`rev-parse`/`show`/`ls-files`/`merge-base`) are eligible for feature-branch exemptions; chained state-changing prefixes fail closed. Local PreToolUse hooks are defense-in-depth; protected-branch CI remains the authoritative server-side merge gate.

## 3. Running Layer 4 Parallel Specialist Auditors (Vendor-Agnostic, GUI Apps Only)
Any vision-capable model, IDE subagent, local multimodal model, or custom CLI can run L4 as long as it inspects each group's Contact Sheet PNG(s) (+ raw zoom when needed) and writes strict JSON matching `<SKILL_DIR>/schemas/bug-report.schema.json` (standard JSON Schema Draft 2020-12) to `<report_dir>/runs/<run_id>/auditors/<group_id>.json`:
- **Any Generic Harness / Custom CLI / IDE:** Launch 1 clean subagent/invocation per `required_auditor_groups` entry with that group's Contact Sheet PNG(s) + `run_id` + `commit_sha`.
- **Antigravity:** `run_workflow` (`parallel()`) or parallel `invoke_subagent` calls.
- **Claude Code:** Parallel `Agent` subagents writing `<report_dir>/runs/<run_id>/auditors/<group_id>.json`.
- **Codex CLI:** `codex exec --sandbox read-only --output-schema <SKILL_DIR>/schemas/bug-report.schema.json`.
- **AgentDesk:** Run from Task Thread or dedicated `role: qc` thread on its isolated worktree/VM and paste `qa_merge_gate.py` verbatim output into the PR body.
