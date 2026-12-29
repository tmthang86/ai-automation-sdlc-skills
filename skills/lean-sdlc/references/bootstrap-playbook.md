# `lean-sdlc` — Mode 1: Bootstrap Playbook

Use this playbook (via `sdlc-setup` or directly) to scaffold minimal Lean SDLC infrastructure in a repository.

---

## Step 1 — Survey Repository Essentials
1. Detect primary language(s), build/test commands, formatter/linter, CI workflows, and default branch (`main`).
2. Check existing `docs/`, `plans/`, `REGISTER.md`, `AGENTS.md`, `CLAUDE.md`, and `AGENTS.override.md`.

## Step 2 — Ask 2–3 Quick Questions (Skip Already Answered in `sdlc-setup`)
1. **Reviewer model order:** Record preferred cross-model review order (default: `Codex high -> Gemini Neon high/xhigh -> Claude Opus high`, preferring a model family distinct from the author).
2. **CI batching:** Enable Wave Batch CI (`scripts/ci/batch.sh`) for slow CI (>5 min), or use solo PR CI?
3. **Living docs layout:** Keep existing `docs/` structure or create minimal `docs/living/`, `docs/adr/`, `plans/roadmap.md`?

## Step 3 — Generate Minimal Lean SDLC Scaffold

Create ONLY what is missing:

1. **`REGISTER.md` (Monotonic ID Allocator — Prevents Parallel Worktree Collisions):**
   ```markdown
   # Project Number Register

   Coordinator allocates IDs from here before opening parallel threads (never guess IDs inside a worktree).

   - **Next ADR:** `0001`
   - **Next Migration:** `0001`
   - **Next Regression Test (`REG`):** `REG-001`

   | ID | Kind | Issue / PR | Summary |
   | :--- | :--- | :--- | :--- |
   ```
2. **Living Docs vs. Immutable Records:**
   - `docs/living/` (architecture, product design, PRDs — must always match code)
   - `docs/adr/` (immutable once Accepted; supersede, never edit)
   - `docs/how-to/role-briefs.md` (compact Task Brief & Reviewer Brief templates)
   - `plans/roadmap.md` + `plans/amendments.md` (append-only)
3. **Fast Local Check Tier (`scripts/ci/local-checks.sh`):**
   - Runs fast deterministic checks on changed targets ONLY (formatter, linter/typecheck, static anti-drift checks, and targeted tests) and prints one closing summary line for PR bodies.
4. **Worktree Helper (if parallel threads or heavy builds):**
   - `scripts/worktree.sh new <branch>` creating sibling worktrees with isolated build dirs (e.g., unique `CARGO_TARGET_DIR` per worktree).
5. **Incremental Wiring (NEVER Unwires Other Frameworks!):**
   Point to the installed `sdlc-setup` skill directory (e.g., `~/.agents/skills/sdlc-setup` or `~/.claude/skills/sdlc-setup`):
   ```bash
   python3 ~/.agents/skills/sdlc-setup/scripts/wire_agents_md.py --repo . --add lean-sdlc
   ```
   *(If run standalone without `sdlc-setup`, note the `AGENTS.md` routing block manually.)*

## Step 4 — Verification Checklist
- [ ] `REGISTER.md` exists with next `ADR` / `MIG` / `REG` counters.
- [ ] `scripts/ci/local-checks.sh` is executable (`chmod +x`), passes `bash -n`, and exits `0` on `HEAD`.
- [ ] `AGENTS.md` (and `CLAUDE.md` symlink) updated cleanly via `--add lean-sdlc` (preserving all other enabled frameworks).
