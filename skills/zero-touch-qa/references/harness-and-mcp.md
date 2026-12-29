# `zero-touch-qa` — Multi-Harness Adapters, Merge Hooks & MCP Boundary

## 1. Skill + Trusted Manifest + CLI vs. Optional MCP Sensors
- **Core QA is ALWAYS CLI + Manifest** (`qa_runner.py` + `qa_merge_gate.py`): deterministic exit codes, seeded replays, CI parity, zero context bloat.
- **Optional MCP Sensors ONLY for ad-hoc live UI exploration:** Playwright/Chrome DevTools MCP (Web), `Peekaboo` / `AXUIElement` MCP inside isolated VM (macOS), Device/Simulator MCP (Mobile).

## 2. Per-Harness PreToolUse Merge Hook Contracts
Use protected-branch CI as the authoritative server-side gate. For local PreToolUse safety hooks, ALWAYS pass the matching `--hook-format` so denials actually block:

### Antigravity (`.agents/hooks.json` — exit `0` + `{"decision":"deny"}`)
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

*(Note: `qa_merge_gate.py` explicitly allows `git merge --ff-only` required by `lean-sdlc` Round 2+ Reviewer Takeover and resolves PR head SHAs for `gh pr merge`.)*

## 3. Running Layer 4 Parallel Specialist Auditors
- **Antigravity:** `run_workflow` (`parallel()` over `required_auditor_groups`) or parallel `invoke_subagent` calls inspecting each group's Contact Sheet PNG(s) + raw zoom when needed.
- **Claude Code:** Parallel `Agent` subagents reading each group's Contact Sheet PNG(s) and writing `<report_dir>/runs/<run_id>/auditors/<group_id>.json`.
- **Codex CLI:** `codex exec --sandbox read-only --output-schema <SKILL_DIR>/schemas/bug-report.schema.json` (schema is 100% strict-mode compliant: `additionalProperties: false` and all keys required).
- **AgentDesk:** Run from Task Thread or dedicated `role: qc` thread on its isolated worktree/VM and paste `qa_merge_gate.py` verbatim output into the PR body.
