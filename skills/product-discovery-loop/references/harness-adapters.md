# `product-discovery-loop` — Multi-Harness Adapters & Zero-Burn Scheduling

Use the **shipped, tested wrapper** [scripts/run_discovery.sh](../scripts/run_discovery.sh) instead of hand-writing shell glue. It dynamically resolves its own `SKILL_DIR`, creates `.discovery/state/`, loads `.discovery/surface-map.json`, holds an `flock` run reservation, treats ONLY exit `10` as a clean 0-token skip, verifies zero product file mutations, and ALWAYS runs `finalize-run` in an exit `trap`.

## Model Tiering & Session Hygiene
- **0 tokens (code):** `run_discovery.sh`, `gate_common.py`, `discovery_policy.py`, `.discovery/runner.*`, `contact_sheet.py`, E2E harvest.
- **Fast / Vision model:** Explorer Phase 1 & Phase 3 (fresh session, 2–3 turns).
- **Strong reasoning model (<= 1x/day):** Judge Mode 2B (clean context, never resumed across days).

## 1. Claude Code (`claude`)
```bash
~/.claude/skills/product-discovery-loop/scripts/run_discovery.sh \
  --repo /path/to/repo --harness claude --quota-pct "${QUOTA_PCT}"
# (Use `--no-quota-check` only for explicit local/unmetered runs.)
```
Passes scoped `--allowedTools` (`Read,Glob,Grep,Write,Bash(python3 *),Bash(node *),Bash(npx playwright *)` for Explorer; `Bash(python3 *),Bash(gh issue *)` for Judge) and `--max-budget-usd` caps; fails loudly if any file outside `.discovery/state/` is modified.

## 2. Codex CLI (`codex`)
```bash
~/.agents/skills/product-discovery-loop/scripts/run_discovery.sh \
  --repo /path/to/repo --harness codex --quota-pct "${QUOTA_PCT}"
```
Runs Explorer and Judge in two separate `codex exec --sandbox workspace-write` sessions (recommended inside a disposable worktree) with post-run `git status` enforcement.

## 3. Antigravity (`agy`)
- On-demand or `/schedule`: run `run_discovery.sh --repo . --harness antigravity --no-quota-check` (or run `gate_common.py acquire-run` -> Mode 2A Explorer -> clean `invoke_subagent` for Mode 2B Judge -> `finalize-run`).

## 4. AgentDesk
- Run a dedicated **Product Sentinel** thread on a read-only/isolated worktree using `run_discovery.sh` / `gate_common.py acquire-run`, then surface top 1–3 proposals via AgentDesk **`ask_user` Decision Cards** on Phone/Web. Tapping **Approve** spawns a `lean-sdlc` Task Thread; tapping **Reject** appends to `.discovery/decisions.md`.

## 5. Ephemeral CI (GitHub Actions) & macOS `launchd`
- **macOS `launchd`:** Invoke `run_discovery.sh` daily; idle days exit cleanly in `<1s` at **0 tokens**.
- **GitHub Actions (Ephemeral Runners):** Cache or persist `.discovery/state/` (via Actions Cache or a dedicated orphan state branch) across runs so `last_sha`, cooldowns, distinct-run recurrence, and weekly enhancement budgets survive between ephemeral runner executions!
