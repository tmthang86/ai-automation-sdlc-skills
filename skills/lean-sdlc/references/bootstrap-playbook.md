# `lean-sdlc` — Mode 1: Bootstrap Playbook

Use this playbook (via `sdlc-setup` or directly) to scaffold minimal Lean SDLC infrastructure in a repository.

---

## Step 1 — Survey Repository Essentials
1. Detect primary language(s), build/test commands, formatter/linter, CI workflows, and default branch (`main`).
2. Check existing `docs/`, `plans/`, `REGISTER.md`, `AGENTS.md`, `CLAUDE.md`, and `AGENTS.override.md`.

## Step 2 — Confirm Choices via Interactive Question Cards (Skip Already Answered in `sdlc-setup`)
When run standalone, use native interactive question cards (`ask_question` / `AskUserQuestion` / `ask_user`; numbered choices with `(Recommended)` fallback only on plain CLI):
1. **Reviewer model order:** Record preferred cross-model review order (default: `Codex high -> Gemini Neon high/xhigh -> Claude Opus high`, preferring a model family distinct from the author and tailored to CLIs detected on this host).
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
2. **Living Docs, Role Briefs & Reviewer Order:**
   - `docs/living/` (architecture, product design, PRDs — must always match code)
   - `docs/adr/` (immutable once Accepted; supersede, never edit)
   - `docs/how-to/role-briefs.md` (compact Task Brief & Reviewer Brief templates, **plus the recorded preferred cross-model reviewer order**)
   - `plans/roadmap.md` + `plans/amendments.md` (append-only)
3. **Fast Local Check Tier (`scripts/ci/local-checks.sh`):**
   - Runs fast deterministic checks on changed targets ONLY (formatter, linter/typecheck, static anti-drift checks, and targeted tests) and prints one closing summary line for PR bodies.
4. **Wave Batch CI Helper (ONLY if opted in at Step 2):**
   - `scripts/ci/batch.sh` (executable) to assemble a disjoint batch commit on a temporary ref, emit `batch-manifest.json` (`base_sha`, `batch_sha`, `batch_tree_sha`, `pr_heads`), and run full CI / batch QA before advancing `main`.
5. **Worktree Helper (if parallel threads or heavy builds):**
   - `scripts/worktree.sh new <branch>` creating sibling worktrees with isolated build dirs (e.g., unique `CARGO_TARGET_DIR` per worktree).
6. **Incremental Wiring (Standalone Only — Skip When Invoked via `sdlc-setup`):**
   When run standalone outside `sdlc-setup`, resolve `<SKILLS_ROOT>` from this skill's parent directory (never hardcode `~/.agents/skills/` — works across `~/.agents/skills/`, `~/.claude/skills/`, and project-local installs):
   ```bash
   python3 <SKILLS_ROOT>/sdlc-setup/scripts/wire_agents_md.py --repo . --add lean-sdlc
   ```
   *(When invoked through `sdlc-setup`, Step 4 wires all selected frameworks once atomically.)*

## Step 4 — Verification Checklist
- [ ] `REGISTER.md` exists with next `ADR` / `MIG` / `REG` counters, and `docs/how-to/role-briefs.md` records the cross-model reviewer order.
- [ ] `scripts/ci/local-checks.sh` (and `scripts/ci/batch.sh` if enabled) is executable (`chmod +x`), passes `bash -n`, and `local-checks.sh` exits `0` on `HEAD`.
- [ ] Exact-uppercase `AGENTS.md` + `CLAUDE.md` symlink updated cleanly (preserving all other enabled frameworks).
