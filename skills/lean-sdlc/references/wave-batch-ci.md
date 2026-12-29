# `lean-sdlc` — Wave Batch CI, Exact-Tree Landing & Multi-Harness Adapters

## 1. Wave Planning & Exact-Tree Batched CI Protocol

1. **Plan Disjoint Waves Up Front:** Group **2–7 tasks** cut from the same `main` SHA (`base_sha`) whose files, schemas, and wire types do **not** overlap. Overlapping tasks wait for the next wave.
2. **Draft Until Batch Lands:** Code PRs stay in Draft during review (fast local tier only; no redundant full CI run per PR unless running solo).
3. **Pin & Test the Exact Batch Tree:** Once every PR in the wave has a clean `APPROVE` verdict on its exact `HEAD` SHA:
   - Record an immutable batch manifest (`batch-manifest.json`): `{ base_sha, batch_sha, batch_tree_sha, pr_heads: [{pr, sha}, ...] }`.
   - Freeze `main` while the batch runs.
   - Run full CI **and** (when `qa-engine.json` is installed) the **`zero-touch-qa` merge profile on the combined `batch_sha`** to catch cross-PR integration regressions!
4. **Green vs. Red Batch (Exact-Tree Identity at Landing):**
   - **Green (preferred atomic advance):** Conditionally advance `main` from exact `base_sha` to the verified `batch_sha` (e.g., compare-and-swap: `git push --force-with-lease=refs/heads/main:<base_sha> origin <batch_sha>:refs/heads/main`) so `origin/main` cannot move mid-landing.
   - **Green (if landing PRs sequentially via GitHub):** Pass `--batch-manifest batch-manifest.json` to `qa_merge_gate.py`, merge every PR with exact `--match-head-commit <sha>` in recorded order, then refresh `origin/main` (`git fetch origin main`) and verify `git rev-parse origin/main^{tree} == batch_tree_sha` (if any PR head moved or the resulting tree differs from `batch_tree_sha`, **stop and rebuild/revert** — never ship an untested tree!).
   - **Red:** Pull ONLY the failing PR back to its Task Thread, rebuild the batch with the remaining clean PRs immediately, and re-run. Never retry or skip flakes.
5. **Approval Carry-Over Rule (Clean `main` Sync):**
   - After a wave lands, open branches merge `main` once (allowed by `qa_merge_gate.py` on non-protected feature branches).
   - An existing `APPROVE` verdict **carries over without re-review** ONLY when ALL 5 hold:
     1. Pre-sync branch `HEAD` equals the previously `approved_sha`.
     2. The first parent (`HEAD^1`) of the synchronization merge commit equals `approved_sha` (proving zero unreviewed commits were added before syncing).
     3. Clean conflict-free merge.
     4. `git patch-id` of the PR's net diff vs `main` is **identical** before and after the merge.
     5. No newly landed `main` file overlaps the PR's touched files or invariants.
   - Fresh CI (and QA gate if applicable) still runs on the new merged SHA (or in the next wave's batch).
6. **What Runs Alone (Never Batched):** Docs-only (`Low`) PRs, helper-script PRs, and PRs touching CI workflows (`ci.yml`) or batch/gate scripts run solo with their own CI. When a repo enables `qa_merge_gate.py` locally, `Low`-risk docs-only PRs either use a manifest-defined `docs` profile (with `--allow-profile docs` — never auto-skipping Sensitive control files like `AGENTS.md`/`CLAUDE.md`/`SKILL.md`) or land via protected-branch CI.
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

## 3. Multi-Harness Execution Mapping (Vendor-Agnostic)

Works with **any** agent harness, IDE, model provider, or Git host (GitHub, GitLab, Bitbucket, Gitea, self-hosted). Examples below are illustrative — never required:

| Concept | Any CLI / IDE / Local Model (Generic) | Antigravity (`agy`) | Claude Code (`claude`) | Codex CLI (`codex`) | AgentDesk |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Task Thread** | Isolated `git worktree` + your preferred agent/editor | Dedicated branch/worktree or `invoke_subagent` | Isolated `git worktree` + `claude` | Isolated `git worktree` + `codex` | Native `thread_start` (`role: dev`) |
| **Fresh Reviewer** | Any fresh clean-context session/subagent/CLI (distinct model family preferred; same provider clean context or human OK) | Clean subagent or external reviewer CLI | `claude -p --permission-mode plan` or external CLI | `codex exec --sandbox read-only` or external CLI | Native `role: reviewer` + `review_verdict` |
| **Round 2+ Takeover** | Run Turn 2 fixer in reviewer worktree -> Task Thread `--ff-only` | Resume reviewer worktree -> Task Thread `--ff-only` | Resume reviewer CLI -> Task Thread `--ff-only` | Resume reviewer -> Task Thread `--ff-only` | Message Round N reviewer (Turn 2) -> `--ff-only` -> fresh Round N+1 |
| **Safety Floor** | Blocking owner confirmation prompt / PR approval | `ask_question` / blocking user prompt | Blocking prompt | Blocking prompt | Native `ask_user` card |
