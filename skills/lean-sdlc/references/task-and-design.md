# `lean-sdlc` — Task Thread, Spec-First & Selective Design Pass

A Task Thread executes **one independently verifiable outcome** inside **one isolated branch and worktree**, keeping analysis, design, tests, code, and self-check inside one session (read once, keep prompt cache).

---

## Task Brief Contract (Coordinator -> Task Thread)

- **Outcome & Criteria:** Issue `#N` and acceptance criteria verbatim.
- **Goal / Why:** User/product value of shipping this slice now.
- **Targeted Read Ranges:** Exact living-doc/PRD/ADR sections and code entry points (never crawl whole repo).
- **Scope Boundaries:** Disjoint files/modules in scope and out of scope.
- **Expected Risk & Reserved IDs:** `Low | Normal | Sensitive`; reserved `ADR` / `MIG` / `REG-xxx` IDs from `REGISTER.md`.
- **Check Commands & Report Limit:** Fast local check command + concise report (`<= 300 words`, `path:line`, verbatim check lines, anything undone).

---

## Phase 1 — Analysis, Spec-First & Selective Design Pass

1. **Read narrowly:** Read only the cited living-doc sections, ADRs, UI boards/specs, and relevant code.
2. **One Strong Design Pass (Selective — ONLY when triggered):**
   - Triggered ONLY for a new/changed **state owner, trust boundary, shared protocol, persistence format, or concurrent recovery path**.
   - Held once by the task lead (or one read-only strong consult). **Zero plan-review loops.**
   - Answer 5 questions once in the spec or PR: (1) state owner, (2) valid transitions, (3) failure/cancel/restart behavior, (4) all agreeing paths, (5) **smallest test that would disprove** this design.
   - Routine work skips this pass.
3. **Spec-First Commit (Before Any Code):**
   - Commit updates to living docs, PRDs, ADRs, or UI boards in **spec-only commit(s)** before editing product code.
   - **Zero-Improvisation:** Never invent unspecified UI controls, wire fields, or ownership boundaries. Escalate spec gaps (`blocker` / `spec_ambiguous`); owner UX decisions land immediately in a spec-only PR marked *pending code (#N)*.

---

## Phase 2 — Acceptance-First Implementation & Zero-Repeat-Bug (`REG-xxx`)

1. **Start every changed behavior from its acceptance test** (reuse adequate tests when they already exist).
2. **Sibling & Inverse Coverage:** For any shared rule, list every affected entry point and test **sibling paths** and **inverse cases** (rejection, boundary off-by-one, empty/corrupt input, restart, cancellation, failed I/O, races) together.
3. **Zero-Repeat-Bug (`REG-xxx`):** Every escaped bug MUST start with a failing regression test (`RED`) using its allocated `REG-xxx` ID from `REGISTER.md` before writing the fix (`GREEN`).
4. **Live State Transitions (UI tasks):** Cover runtime transitions while open (Light ↔ Dark, theme/locale switch, resize, empty/error states, IME composition), not just static initial render.
5. **Pre-Review Trace:** Trace every modified rule across all call sites and read your own `git diff` end-to-end before pushing.

---

## Phase 3 — Fast Gate & Draft PR

1. Run `scripts/ci/local-checks.sh` (+ targeted tests & scoped E2E for UI/flow changes).
2. Open a **Draft PR** containing:
   - Verbatim criteria with **test name + verbatim pass line** beside each criterion
   - Concise design summary & **"Decisions"** (defaults chosen + rejected options with reasons)
   - **`Docs:`** line listing synced living docs (or `none: <reason>`)
   - **`e2e_impact:`** scripts/scenarios updated or verified
   - Exact check commands + verbatim closing result lines
   - *(If Sensitive)* Explicit security invariants + property/fuzz test names
3. Keep in Draft until review + merge bar pass.
