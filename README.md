# AI Automation SDLC Skills Suite (`ai-automation-sdlc-skills`)

A composable, hardened, low-token Agent Skills suite for **Antigravity**, **Claude Code**, **Codex CLI**, and **AgentDesk** — using **Python 3.9+ stdlib only** (zero pip dependencies; automatically accelerates image decoding when Pillow is installed).

---

## Install Across Machines (macOS / Linux)

### Global Install (Available in Every Project — Recommended)

```bash
# Option 1: One-line remote install (clones to ~/.local/share/ai-automation-sdlc-skills & symlinks)
curl -fsSL https://raw.githubusercontent.com/tmthang86/ai-automation-sdlc-skills/main/install.sh | bash

# Option 2: Clone & symlink (recommended — update anytime via `git pull`)
git clone https://github.com/tmthang86/ai-automation-sdlc-skills.git ~/Projects/ai-automation-sdlc-skills
cd ~/Projects/ai-automation-sdlc-skills && ./install.sh

# Option 3: Agent Skills CLI (requires Node.js; pass `-g` for user-wide global install)
npx skills add tmthang86/ai-automation-sdlc-skills -g
```

By default, `./install.sh` links all 5 skills into:
- `~/.agents/skills/` (discovered by **Antigravity**, **Codex CLI**, and **AgentDesk**)
- `~/.claude/skills/` (discovered by **Claude Code**)

*(Note: omitting `-g` on `npx skills add` installs into the current project only.)*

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
| **`virtual-customer-lab`** | **Blind Buying Persona Council:** 2-phase blind testing (freeze score & `BUY_NOW / LEAN_BUY / WAIT_FOR_FIX / WONT_BUY` before verifying prior fixes) on real release artifacts in isolated Realistic Customer Worlds + deterministic `customer_lab_gate.py` roster/evidence gate | Before Release Candidate / milestones | **No** (blind GUI-only) |

---

## Installer Options & Verification

```bash
./install.sh --only sdlc-setup,lean-sdlc,product-discovery-loop
./install.sh --copy --targets agents,claude,codex,gemini
./install.sh --dry-run
./install.sh --uninstall
./install.sh --force   # explicitly allow replacing/removing an existing unowned directory

# Run full test suite (Python 3.9+ stdlib, zero external dependencies)
python3 -W error -m unittest discover -s tests -v
```

## License

MIT — see [LICENSE](./LICENSE).
