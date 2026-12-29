---
name: zero-touch-qa
description: >-
  Portable, project-agnostic, cross-agent (Antigravity, Claude Code, Codex CLI,
  AgentDesk) Hard Technical QA Engine (v2.1). Bootstraps and runs a repo's
  `qa-engine.json` manifest across named profiles (`starter`, `fast`, `merge`,
  `release`) through deterministic L1 UI/API Invariants, L2 Seeded Monkey
  Fuzzing, NFR Leak/Latency/CWV Gates, L3 Isolated Live E2E, and L4 Parallel
  Specialist Vision Auditors using exact-dedup area-averaged Contact Sheets,
  with run/commit-pinned Merge Gates and per-harness PreToolUse hooks.
---

# Zero-Touch Autonomous QA Engine (`zero-touch-qa` v2.1)

Use this skill to **bootstrap** a repository's QA manifest (`qa-engine.json`) or **run hard technical QA** in either `converge` mode (fix bugs Regression-Test-First until 0 P0/P1/P2) or `audit-only` mode (strictly read-only on product code).

## Mode & Execution Policy (Set BEFORE Step 1!)

Choose execution mode upfront — it applies to **every** step below:
- **`converge` (default on feature/PR branches):** Fix deterministic failures and L4 P0/P1/P2 findings via Regression-Test-First (`REG-xxx`) up to `convergence.max_iterations`.
- **`audit-only` (read-only verification / CI / review):** NEVER edit product code at any step (including Step 2). Report failures and exit non-zero.

| Active Task | Read This Reference ONLY |
| :--- | :--- |
| Set up `qa-engine.json` & profiles (`sdlc-setup` or direct) | [references/bootstrap-playbook.md](./references/bootstrap-playbook.md) |
| L1 UI/API invariants, L2 fuzzer, NFR gate, L3 E2E, L4 Contact-Sheet Vision | [references/layers-and-invariants.md](./references/layers-and-invariants.md) |
| Multi-harness adapters, PreToolUse merge hooks & optional MCP sensors | [references/harness-and-mcp.md](./references/harness-and-mcp.md) |

## Architectural Contract: Skill + Trusted Manifest + Deterministic CLI

- `qa-engine.json` is **executable configuration** (review changes to it as **Sensitive**). Prefer `argv` arrays over `shell: true`; never run untrusted PR manifests with host credentials.
- Core deterministic QA lives in Python 3.9+ stdlib CLIs (`scripts/qa_runner.py`, `scripts/qa_merge_gate.py`, `scripts/contact_sheet.py`). MCP servers are optional exploratory sensors ONLY.

## End-to-End QA Procedure

### Step 1 — Validate Manifest & Profile (0 Tokens)
```bash
python3 <SKILL_DIR>/scripts/qa_runner.py --manifest qa-engine.json --profile merge --validate-only
```
Confirm valid profiles (`starter`, `fast`, `merge`, `release`), non-empty layers, safe `auditor_groups[].id`, and repo-contained paths.

### Step 2 — Run Deterministic Layers + Per-Run Contact Sheets (0 Tokens)
Every run creates an isolated directory `<report_dir>/runs/<run_id>/` and writes `status: "INCOMPLETE"` **before** Layer 1 so crashes or timeouts NEVER leave a stale green report active:

```bash
# Fast inner-dev profile (separate latest-fast-summary.json; cannot satisfy merge gate)
python3 <SKILL_DIR>/scripts/qa_runner.py --manifest qa-engine.json --profile fast --fast

# Authoritative merge/release profile (isolated run dir + exact-dedup area-averaged Contact Sheets)
python3 <SKILL_DIR>/scripts/qa_runner.py --manifest qa-engine.json --profile merge --compose-sheets
```
Inspect `<report_dir>/runs/<run_id>/summary.json`.
- In **`audit-only`** mode: if deterministic layers fail, record the failure and stop (no product edits).
- In **`converge`** mode: fix all deterministic failures (`spec_gate`, `l1`, `l2`, `nfr`) BEFORE launching Vision auditors. Never weaken an invariant or skip a test.

### Step 3 — Parallel Specialist Vision & UX Audit (Layer 4 — Exact-Dedup Contact Sheets)
Using `run_id`, `commit_sha`, `required_auditor_groups`, and `contact_sheets` from `<report_dir>/runs/<run_id>/summary.json`, launch **one parallel specialist auditor per required group**:
1. Inspect the group's area-averaged Contact Sheet PNG(s) + zoom into raw full-res PNGs for any suspected defect; also check `skipped_unchanged` (only exact pixel-identical frames are skipped in QA).
2. Emit strict JSON matching [schemas/bug-report.schema.json](./schemas/bug-report.schema.json) (Codex-strict compatible), including exact **`run_id`** and **`commit_sha`**, and save to `<report_dir>/runs/<run_id>/auditors/<group_id>.json`.

### Step 4 — Regression-Test-First Convergence (`converge` Mode Only)
If any layer failed or any L4 auditor returned `FAIL` / blocking severity (`P0`, `P1`, `P2`):
1. Allocate `REG-xxx` in `REGISTER.md` (or use exact `l2_fuzzer` seed) and write a **failing regression test first (`RED`)**.
2. Fix the root cause cleanly and re-run (`GREEN`), then re-run Steps 2–3 on a clean git tree (up to `convergence.max_iterations`).

### Step 5 — Run/Commit-Pinned Merge Gate (Layer 5)
```bash
python3 <SKILL_DIR>/scripts/qa_merge_gate.py \
  --report <report_dir>/latest-merge-summary.json
```
Fails closed unless: `status == "PASS"`, clean git tree at start & end, `commit_sha == HEAD`, `fast == false`, all profile `required_layers` passed (`exit_code == 0`), and every required L4 auditor group submitted a valid report matching exact `run_id` + `commit_sha` with `0` blocking findings.
