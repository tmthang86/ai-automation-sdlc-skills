# AI Automation SDLC Skills Suite (`ai-automation-sdlc-skills`)

A composable, hardened, low-token Agent Skills suite for **any language, framework, model provider, or AI coding agent** (Antigravity, Claude Code, Codex CLI, Cursor, Windsurf, OpenCode, AgentDesk, local/custom CLIs — zero vendor lock-in) — using **Python 3.9+ stdlib only** (zero pip dependencies; automatically accelerates image decoding when Pillow is installed).

---

## Install & Upgrade (macOS / Linux)

Use the **single global install & upgrade command** on every machine (clones/updates `~/.local/share/ai-automation-sdlc-skills` via `git pull --ff-only` and symlinks all 5 skills):

```bash
curl -fsSL https://raw.githubusercontent.com/tmthang86/ai-automation-sdlc-skills/main/install.sh | bash
```

- **Install (first time):** Clones the repo into `${XDG_DATA_HOME:-$HOME/.local/share}/ai-automation-sdlc-skills` and symlinks all 5 skills into:
  - `~/.agents/skills/` (discovered by **Antigravity**, **Codex CLI**, and **AgentDesk**)
  - `~/.claude/skills/` (discovered by **Claude Code**)
- **Upgrade (anytime):** Re-run the **exact same `curl ... | bash` command** (or run `git -C "${XDG_DATA_HOME:-$HOME/.local/share}/ai-automation-sdlc-skills" pull --ff-only`). All symlinked harnesses pick up updates immediately on the next session.
- **Migrating from an older manual clone or `npx skills add` install (one-time):** Pass `--force` once to replace old symlinks/copies safely:
  ```bash
  curl -fsSL https://raw.githubusercontent.com/tmthang86/ai-automation-sdlc-skills/main/install.sh | bash -s -- --force
  ```

---

## One-Sentence Project Setup

Open **any** project repository in Antigravity, Claude Code, Codex CLI, or AgentDesk and say:

> **"Run `sdlc-setup` for this project"**

`sdlc-setup` will:
1. Run read-only `--preflight` to survey your repository and host harnesses (stack, installed Claude/Codex/Antigravity/`gh`, exact-case `AGENTS.md`/`CLAUDE.md`/`AGENTS.override.md`, git HEAD, tests, CI).
2. Present interactive **question cards** (`ask_question` / `AskUserQuestion` / `ask_user`, across as many focused rounds as needed) to choose frameworks, tailoring options, and optional PreToolUse merge hooks.
3. Bootstrap minimal project configs (`.sdlc/config.json`, `qa-engine.json`, `.discovery/surface-map.json`, `.customer-lab/`, etc.) with zero duplication.
4. Wire a compact (`< 1.8 KB`), exact-case, symlink-safe managed block (`<!-- SDLC-SKILLS:START ... -->`) into **`AGENTS.md` + `CLAUDE.md` symlink** (always created by default so Claude Code & other harnesses stay synced) with a **Role Guard**, then run 0-token verification across every enabled framework.

---

## The 5 Composable Skills

| Skill | Role | Runs When | Modifies Product Code? |
| :--- | :--- | :--- | :---: |
| **`sdlc-setup`** | Interactive project installer, `.sdlc/config.json` manager & safe `AGENTS.md`/`CLAUDE.md` wirer | Once per repo (or `--add` / `--remove-framework`) | Config & `AGENTS.md` |
| **`lean-sdlc`** | **Build & Merge Code:** 1 task = 1 outcome/worktree, Spec-First, selective One Strong Design Pass, `REG-xxx` Zero-Repeat-Bug, Risk-Tiered Clean-Context Cross-Model Review (control files = Sensitive), **Round 2+ Bounded Reviewer Takeover**, **Wave Batch CI** with `patch-id` carry-over | Every feature, fix, PR, review, wave | **Yes** (worktree + PR) |
| **`zero-touch-qa`** | **Hard Technical QA Gate:** `qa-engine.json` profiles (`starter/fast/merge/release`), L1 UI/API invariants, L2 seeded monkey fuzzer, NFR leak/CWV/CPU gate, L3 isolated E2E, L4 Specialist Vision Auditors with exact-dedup area-averaged Contact Sheets, strict Codex schemas, commit/run-pinned Merge Gate & per-harness PreToolUse hooks | Pre-merge, nightly, pre-release | **Yes** (or `audit-only`) |
| **`product-discovery-loop`** | **Continuous Discovery & Proposals:** Layer-0 fail-closed gate with flock lock & run reservation, 3-phase Visual Explorer + multilingual EN/VI code-enforced `discovery_policy.py` (host allowlist + non-GET guard + nameless-control deny), clean-context Anti-Spam Judge (distinct-run recurrence `>= 2`, max 3 enhancements/week) + Owner Taste Memory | Daily / post-staging / weekly | **No** (read-only proposals) |
| **`virtual-customer-lab`** | **Low-Token Blind Buying Persona Council (v2.2):** Fail-closed Layer-0 0-token preflight (`lab_preflight.py`), State-Compressed Observation Loop + Contact Sheets + dead-click sensor, code-locked 2-phase blindness (freeze score & `BUY_NOW / LEAN_BUY / WAIT_FOR_FIX / WONT_BUY` before Phase B fix verification), explicit `full` vs `delta` RC modes & deterministic `customer_lab_gate.py` | Before Release Candidate / milestones | **No** (blind user-surface only) |

---

## Installer Options & Verification

Pass any flag to the same `curl` installer via `bash -s -- <flags>`:

```bash
# Preview actions without touching the filesystem
curl -fsSL https://raw.githubusercontent.com/tmthang86/ai-automation-sdlc-skills/main/install.sh | bash -s -- --dry-run

# Install/upgrade a subset of skills, extra presets, or any custom IDE/project skills directory
curl -fsSL https://raw.githubusercontent.com/tmthang86/ai-automation-sdlc-skills/main/install.sh | bash -s -- --only sdlc-setup,lean-sdlc,product-discovery-loop
curl -fsSL https://raw.githubusercontent.com/tmthang86/ai-automation-sdlc-skills/main/install.sh | bash -s -- --targets agents,claude,codex,gemini
curl -fsSL https://raw.githubusercontent.com/tmthang86/ai-automation-sdlc-skills/main/install.sh | bash -s -- --target-dir ~/.cursor/skills --target-dir ./.skills

# Uninstall owned skills cleanly
curl -fsSL https://raw.githubusercontent.com/tmthang86/ai-automation-sdlc-skills/main/install.sh | bash -s -- --uninstall

# Run full test suite from a local checkout (Python 3.9+ stdlib, zero external dependencies)
python3 -W error -m unittest discover -s tests -v
```

## License

MIT — see [LICENSE](./LICENSE).
