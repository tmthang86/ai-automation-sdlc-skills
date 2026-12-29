---
name: lean-sdlc
description: >-
  Project-agnostic Lean SDLC engineering workflow (Spec-First, 1 task per
  worktree, selective One Strong Design Pass, Acceptance-Test-First + REG-xxx
  Zero-Repeat-Bug discipline, risk-tiered clean-context cross-model review with
  control files classified as Sensitive, Round 2+ bounded Reviewer Takeover
  with stale-head recovery, solo-session mode, and Wave Batch CI).
---

# Lean SDLC — High-Throughput, Low-Defect Delivery Workflow (`lean-sdlc`)

Use this skill whenever implementing features or bug fixes, planning waves, reviewing PRs, or merging code. *(Role Guard: if this session was launched as a dedicated reviewer, QA auditor, or blind persona, follow ONLY your assigned brief.)*

## Mode & Phase Router (Progressive Disclosure — Read ONLY What You Need)

| Active Task | Read This Reference ONLY |
| :--- | :--- |
| Setting up Lean SDLC (`sdlc-setup` or direct) | [references/bootstrap-playbook.md](./references/bootstrap-playbook.md) |
| Executing a Task Thread (Analysis, One Strong Design Pass, Spec-First, Acceptance/`REG-xxx` Tests, Draft PR) | [references/task-and-design.md](./references/task-and-design.md) |
| Running Review, Ledger, Round 2+ Bounded Reviewer Takeover, Stale-Head Recovery, or Solo Mode | [references/review-and-takeover.md](./references/review-and-takeover.md) |
| Planning Waves (2–7 disjoint PRs), Wave Batch CI, Approval Carry-Over (`patch-id`), & Harness Adapters | [references/wave-batch-ci.md](./references/wave-batch-ci.md) |

## Four Lean Parts (Or Solo-Session Mode for Small Repos)

1. **Coordinator:** Holds the product goal, wave plan, and `REGISTER.md` (allocating monotonic `ADR`, `MIG`, and `REG` IDs). Gives each Task Thread **one independently verifiable outcome** in one isolated worktree/PR with disjoint files/schemas/wire types. Never opens separate PO/BA/SA/planner threads (designer only for new screens/redesigns) and never re-reads diffs a fresh reviewer audited.
2. **Task Thread (One Session, End-to-End):** Owns analysis, Spec-First commit, acceptance/unit/integration tests, implementation, fast local gate, and Draft PR in **one continuous session** (read once, preserve prompt cache).
3. **Fresh Independent Reviewer (Vendor-Agnostic):** Always starts in a **clean context** without the author's transcript, preferring a different model family at high reasoning effort when multiple providers are available — or a clean-context reviewer on your configured provider, local/OSS model, custom CLI, or human reviewer (zero lock-in to any single vendor). **Authors and implementers never approve their own work.**
4. **Clean-Context QC (Milestones / Pre-Release / `qc-check`):** Black-box verification on the real build (delegates to `zero-touch-qa` and/or `virtual-customer-lab` when installed).

*(In a 1-agent repo without a separate Coordinator, follow **Solo-Session Mode** in `review-and-takeover.md`: same Spec-First + `REG-xxx` + fast checks, and still invoke a separate clean-context reviewer — any configured CLI/subagent/model or human — for Normal/Sensitive PRs before merge.)*

## Core Invariants (Always Enforced)

1. **One Task = One Verifiable Outcome:** Split only to remove a real responsibility or when exceeding one context. Never split to downgrade a Sensitive risk label. Keep atomic invariants together and Sensitive scope apart.
2. **Spec-First & Zero-Improvisation:** Commit living doc, PRD, ADR, and UI board updates in **spec-only commits** before writing code. Never invent unspecified UI or shared contracts; escalate spec gaps immediately.
3. **One Strong Design Pass (Selective):** Run one strong design pass ONLY for a new state owner, trust boundary, shared protocol, persistence, or concurrent recovery path. Skip for routine changes; **zero plan-review loops**.
4. **Acceptance-Test-First + Zero-Repeat-Bug (`REG-xxx`):** Every changed behavior starts from its acceptance test (including sibling + inverse cases). Every escaped bug requires a failing regression test (`REG-xxx` allocated in `REGISTER.md`) before fixing.
5. **Risk Tier Re-Read on Every HEAD (Highest Applicable Wins):**
   - **Low:** Docs, plans, comments, formatting, or pure test additions (zero deleted/skipped tests, zero control files) -> fast local gate + green CI (no model review).
   - **Normal:** Feature/bug-fix behavior code -> 1 fresh high-effort cross-model reviewer.
   - **Sensitive:** Auth/credentials/keychain/secrets, permissions/guards, migrations, wire/protocol changes, crypto, relay, CLI/process spawning, **CI workflows, agent/process control files (`AGENTS.md`, `CLAUDE.md`, `AGENTS.override.md`, `SKILL.md`, `role-briefs.md`, `qa-engine.json`, `.sdlc/config.json`, hooks, gate scripts)**, deleted/skipped tests, loosened check thresholds, or `> ~800` non-generated logic lines -> 1 fresh top-tier high-effort reviewer (+ separate Security Review for crypto/auth/secrets/relay) + one whole-diff closing pass when the ledger clears.
6. **Round 2+ Bounded Reviewer Takeover:** Round 1 always returns to the Task Thread. From Round 2+, follow the unambiguous routing table in `review-and-takeover.md` (bounded `<= 3` findings & `< 2` relays -> Turn 2 fixer in own worktree + `--ff-only` fast-forward + fresh Round N+1; bounded-but-ineligible -> Task Thread; structural/non-converging -> re-cut/redesign; 10 rounds -> owner).
7. **Wave Batch CI & Exact-Tree Landing:** Land 2–7 disjoint approved PRs in one CI batch while `main` stands still, verify exact tested SHAs/batch tree (+ batch QA gate if installed), and sync living docs on every merge.
8. **Hard Safety Floor (Owner Explicit OK Required):** Public releases/tags, billing/money, accounts/credentials/secrets, deleting user data, weakening security/test gates without an approved ADR, or major scope shifts.
