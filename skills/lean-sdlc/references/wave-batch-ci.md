# `lean-sdlc` — Wave Batch CI, Exact-Tree Landing & Multi-Harness Adapters

## 1. Wave Planning & Exact-Tree Batched CI Protocol

1. **Plan Disjoint Waves Up Front:** Group **2–7 tasks** cut from the same `main` SHA (`base_sha`) whose files, schemas, and wire types do **not** overlap. Overlapping tasks wait for the next wave.
2. **Draft Until Batch Lands:** Code PRs stay in Draft during review (fast local tier only; no redundant full CI run per PR unless running solo).
3. **Pin & Test the Exact Batch Tree:** Once every PR in the wave has a clean `APPROVE` verdict on its exact `HEAD` SHA:
   - Record immutable batch manifest: `{ base_sha, pr_heads: [{pr, sha}, ...], batch_tree_sha }`.
   - Freeze `main` while the batch runs.
   - Run full CI **and** (when `qa-engine.json` is installed) the **`zero-touch-qa` merge profile on the combined batch SHA** to catch cross-PR integration regressions!
4. **Green vs. Red Batch:**
   - **Green:** Verify `origin/main == base_sha` and every PR still equals its recorded `pr_heads` SHA (if any PR moved mid-CI, **do not land** — rebuild batch!). Land in exact recorded order (or fast-forward `main` to the verified batch commit).
   - **Red:** Pull ONLY the failing PR back to its Task Thread, rebuild the batch with the remaining clean PRs immediately, and re-run. Never retry or skip flakes.
5. **Approval Carry-Over Rule (Clean `main` Sync):**
   - After a wave lands, open branches merge `main` once.
   - An existing `APPROVE` verdict **carries over without re-review** ONLY when ALL 3 hold: (a) clean conflict-free merge, (b) `git patch-id` of the PR's net diff vs `main` is **identical** before and after the merge, and (c) no newly landed `main` file overlaps the PR's touched files or invariants. Fresh CI (and QA gate if applicable) still runs on the new merged SHA (or in the next wave's batch).
6. **What Runs Alone (Never Batched):** Docs-only PRs, helper-script PRs, and PRs touching CI workflows (`ci.yml`) or batch/gate scripts run solo with their own CI.
7. **Once-Per-Wave Plan & Board Sync:** Update shared plan rows (`plans/roadmap.md`) and status boards once per wave in a single post-landing docs PR.

---

## 2. Merge Bar (Exact-SHA or Verified-Carry-Over)

- [ ] Fast local gate results pasted verbatim in PR body
- [ ] Clean review verdict (`APPROVE`) on exact `HEAD` (or verified `patch-id` carry-over) for `Normal`/`Sensitive` (+ clean Security Review when triggered)
- [ ] `zero-touch-qa` commit-pinned merge gate `PASS` on exact `HEAD` / batch SHA (when `qa-engine.json` is present and risk != Low)
- [ ] Green CI on exact `HEAD` or verified batch commit
- [ ] Living docs synced (`Docs:` line verified)
- [ ] Hard Safety Floor respected

---

## 3. Multi-Harness Execution Mapping

| Concept | Antigravity (`agy`) | Claude Code (`claude`) | Codex CLI (`codex`) | AgentDesk |
| :--- | :--- | :--- | :--- | :--- |
| **Task Thread** | Dedicated branch/worktree or `invoke_subagent` (`Workspace: "branch"`) | Isolated `git worktree` + `claude` session | Isolated `git worktree` + `codex` session | Native `thread_start` (`role: dev`, auto-worktree) |
| **Fresh Reviewer** | Clean subagent or external `codex exec` / `claude -p` (no author transcript) | `claude -p --permission-mode plan` or `codex exec --sandbox read-only` | `codex exec --sandbox read-only` or `claude -p` | Native `role: reviewer` + `review_verdict` |
| **Round 2+ Takeover** | Resume reviewer on its own worktree -> Task Thread `--ff-only` | Resume reviewer CLI -> Task Thread `--ff-only` | Resume reviewer -> Task Thread `--ff-only` | Message Round N reviewer (Turn 2) -> Task Thread `--ff-only` -> resolve -> fresh Round N+1 |
| **Safety Floor** | `ask_question` / blocking user prompt | Blocking prompt | Blocking prompt | Native `ask_user` card (Phone/Web) |
