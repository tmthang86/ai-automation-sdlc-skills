# `lean-sdlc` — Risk-Tiered Review, Round 2+ Takeover & Solo Mode

## 1. Risk Matrix (Re-Evaluate on EVERY Commit Head — Highest Applicable Wins)

| Risk Level | Trigger (Read From the Diff — Including Control Files) | Required Verification |
| :--- | :--- | :--- |
| **Low** | Pure docs, plans, comments, formatting, or pure test additions (with **zero** deleted/skipped tests and **zero** control/config files) | Fast local gate + green CI (no LLM review) |
| **Normal** | Feature or bug-fix behavior code | 1 fresh high-effort cross-model reviewer |
| **Sensitive** | Auth/credentials/keychain/secrets, guards/permissions, authorizations, migrations, wire/protocol changes, crypto, relay, CLI/process spawning, **CI workflows, agent/process control files (`AGENTS.md`, `CLAUDE.md`, `AGENTS.override.md`, `SKILL.md`, `role-briefs.md`, `qa-engine.json`, `.sdlc/config.json`, hooks, gate scripts)**, **deleted/skipped tests**, **loosened check thresholds**, or `> ~800` non-generated logic lines | 1 fresh top-tier high-effort reviewer (+ threat model, fail-closed, bypass routes, property/fuzz tests, and one **whole-diff closing pass** when the ledger clears). **Crypto, auth, secrets/keychain, and relay** also require a separate Security Review first (re-run on security-relevant deltas). |

**Absolute Independence:** Authors and implementers NEVER approve their own work. Every review runs in a clean context without the author's transcript.

---

## 2. Turn 1 (Strictly Read-Only Audit & Ledger)

1. Turn 1 NEVER edits files and NEVER decides on its own to fix (prevents self-censorship).
2. Flag ONLY broken correctness, unmet criteria, contradicted living docs, `spec_ambiguous`, stale *pending code* marks, or unspecced UI. **No style nitpicks.**
3. Round 1 lists EVERY finding uncapped (`R1-F1`, `R1-F2`, ...): `path:line`, failing scenario, general **class rule**, acceptance test (+ sibling & inverse cases), and ordered fix steps across every affected call site (no raw patch).
4. Post the verdict verbatim naming the exact reviewed `HEAD` SHA (`VERDICT: APPROVE` or `VERDICT: REQUEST_CHANGES`).
5. **Re-reviews (Round 2+):** Open with the ledger (`ID | Rule | open/closed/withdrawn`), check open rules + acceptance tests + delta regressions; never rewrite a passing prior reviewer's Turn-2 fix for style. When a Sensitive ledger first clears to 0 open findings, run one **whole-diff closing pass** and state explicitly in the verdict that it ran.

---

## 3. Unambiguous Fix Routing & Convergence Table

| Situation on `REQUEST_CHANGES` | Route To | Required Action |
| :--- | :--- | :--- |
| **Round 1** (any findings) | **Task Thread** | Failing tests first -> fix all sibling paths -> push -> post `## Round 1 author answer` by ID. |
| **Round 2+ Bounded & Eligible:** `<= 3` open/new findings, ALL bounded (local logic, sibling/inverse, test proof, delta regression, living-doc sync), NO `spec_ambiguous`/migration/schema/shared-interface/UI-board redesign, `< 2` consecutive relays, fix `<= ~100` lines (or capable fixer quota OK) | **Round N Reviewer Takeover (Turn 2)** | Single-writer Turn 2 fix protocol below -> fresh Round N+1 reviewer. |
| **Round 2+ Bounded but Ineligible** (e.g., `4+` minor bounded findings, `> ~100` lines, or fixer model quota tight) AND **still converging** (open count dropped) | **Task Thread** | Normal author repair round -> push -> fresh Round N+1 reviewer (do NOT force redesign when still converging!). |
| **`spec_ambiguous` or UI board redesign** | **Task Thread / Coordinator** | Escalate spec gap -> land spec-only fix first -> resume implementation. |
| **Non-Converging / Structural:** `>= 2` consecutive failed takeover relays, OR open count failed to drop across 2 consecutive re-reviews, OR same rule fails a 2nd re-review, OR migration/schema/shared-interface redesign needed | **Stop Patching -> Re-Cut / Redesign** | Coordinator re-cuts task or requests redesign steps from next reviewer; link PRs and carry open rules & tests into successor brief. |
| **10 failed review rounds** | **Escalate to Owner** | Stop automatically and ask owner. |

---

## 4. Turn 2 Single-Writer Takeover & Stale-Head Recovery Protocol

1. **Pre-Start Guard:** Coordinator confirms PR is in Draft, Task Thread is **idle**, and remote PR `HEAD == <reviewed_sha>`. (If remote `HEAD` already moved -> **cancel Takeover**, keep ownership with Task Thread.)
2. **Turn 2 Execution (Reviewer's Own Worktree):**
   - `git fetch origin`, `git reset --hard <reviewed_sha>` on reviewer's own branch.
   - Write failing tests first, apply bounded fixes without scope growth, run fast local checks, commit, push reviewer branch, and report `<fix_sha>`, `<reviewer_branch>`, and red-to-green proof per finding ID.
3. **Idle Task Thread Fast-Forward (Zero Code Edits):**
   - Verify remote PR `HEAD == <reviewed_sha>` still holds.
   - Run as **two standalone commands** (required by `qa_merge_gate.py`'s no-chained-fetch rule):
     1. `git fetch origin`
     2. `git merge --ff-only origin/<reviewer_branch>` *(explicitly allowed on non-protected feature branches by `qa_merge_gate.py`)*
   - Verify local `HEAD == <fix_sha>` -> push PR branch -> post red-to-green answers by ID.
4. **Stale-Head / Handoff Failure Recovery:** If remote PR `HEAD` diverged, fetch fails, or `--ff-only` fails -> **STOP immediately** (no merge commit, no force push), delete/orphan the Turn-2 branch, keep ownership with Task Thread, and notify Coordinator to re-sync from latest `HEAD`.
5. **Cleanup & Independence:** Only after confirming the PR branch points to `<fix_sha>`, Coordinator cleans up the Round N reviewer worktree and spawns a **brand-new clean-context reviewer** for Round N+1. **A Turn-2 fixer NEVER approves its own commit.**

---

## 5. Solo-Session Mode (Single-Agent Repos Without a Coordinator)

When working directly in a small repo without a separate Coordinator:
- Keep the exact same Spec-First commits, `REG-xxx` acceptance tests, and fast local gate in one branch/worktree.
- For **Normal** or **Sensitive** PRs, NEVER self-approve — invoke **any** clean-context reviewer without your author transcript (a fresh subagent, another provider/model CLI such as `claude -p --permission-mode plan`, `codex exec --sandbox read-only`, `agy`, OpenCode/Aider/local model CLI, or a human reviewer — never locked to a single vendor) before merging!
- Apply Round 2+ Takeover only if you spawn a separate isolated worktree for the reviewer; otherwise fix findings in your own branch and invoke a fresh clean-context reviewer for Round N+1.
