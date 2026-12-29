# `virtual-customer-lab` — Mode 2: Low-Token 7-Step Release Audit Protocol (v2.2)

Always preserve **0-token preflight first**, **strict isolation order** (provision first, install second), **True 2-Phase Blindness** (lock Phase A before Phase B), and **zero vendor/model lock-in** (any capable vision/tool-calling model or agent harness works).

---

## Step 0 — Layer-0 Fail-Closed 0-Token Preflight & Mode Routing
Run `lab_preflight.py preflight` **BEFORE** booting heavy VMs or launching any Persona LLM turns:

```bash
python3 <SKILL_DIR>/scripts/lab_preflight.py preflight \
  --repo . \
  --artifact <release-file-or-dir> \
  [--artifact-sha256 <sha>] \
  [--healthcheck-url <staging-url>] \
  [--mode auto|full|delta] \
  [--base-run .customer-lab/runs/<prior-full-run-id>/manifest.json] \
  [--required-fix-ids "P1-01,P1-02"] \
  [--quota-pct <N> | --no-quota-check]
```

- **Exit `10` (`SKIP_ALREADY_READY`):** Exact `(artifact + personas + seed + fixes)` already passed a verified `full` `READY` run -> stop immediately (**0 tokens burned**). Pass `--force` to override.
- **Exit `2` (`FAIL_CLOSED`):** Missing/high quota, `personas.json` blindness leak, missing/failed `zero-touch-qa` on this commit, unhealthy staging URL, active concurrent run lock, or ineligible explicit `--mode delta` -> fix prerequisite and retry (**0 tokens burned**).
- **Exit `0` (`RUN`):** Creates `.customer-lab/runs/<run_id>/manifest.json` (plus `reports/`, `phase_a_locks/`, `evidence/`, `regression/`), acquires active run lock, and outputs `run_id`, `run_mode` (`full` or `delta`), `interactive_personas`, `regression_check_personas`, `canary_personas`, and `require_phase_a_lock`.

> **Guaranteed Lock Cleanup:** Register a `trap` / `finally` hook calling `lab_preflight.py release-lock --lab-dir .customer-lab --run-id <run_id>` so aborted runs never leave stale locks behind.

---

## Step 1 — Provision Isolated Environment FIRST & Install Real Release Artifact
1. Boot the clean isolated VM, container, clean browser environment, simulator/device, or clean CLI sandbox (**zero personal credentials**, zero host file access).
2. Verify release artifact signature/version and install the exact candidate users receive in its real system location (e.g., `/Applications/<App>.app` + `lsregister -f` inside macOS VM; real staging deploy for Web; real release `.apk`/`.app`/binary for Mobile/Desktop/CLI).
3. Run `.customer-lab/seed-world.*` (or `seed_command` from `.customer-lab/lab-config.json`) to populate the messy Realistic Customer World + local mock services.

---

## Step 2 — Run Independent 2-Phase Blind Personas (State-Compressed Low-Token Loop)

### A. Interactive Personas (All personas in `full`; `interactive_personas` incl. canary in `delta`)
Launch every interactive Persona in its **own clean fresh context OUTSIDE the source repository** with user-surface tools ONLY (no source-code read/edit tools; never share context across personas):

1. **Clean Reset Before Each Persona:** Re-seed the Customer World AND restore a full clean app/OS baseline (prefs, storage, caches, OS permissions).
2. **Phase A — Pure Blind Evaluation (State-Compressed Loop, ~8–12 LLM Turns, 0 Anchoring):**
   - Give the Persona ONLY its buyer profile, target price/value lens, and realistic user jobs (**NEVER** show prior-round bug lists, `required_fix_ids`, internal PRD IDs, or low-level CSS/L1 lint telemetry!).
   - **Turn 1 (First Impression):** Always pass **1 clear initial screenshot** (~1280px wide) so the customer forms authentic visual trust & first-impression judgement.
   - **Navigation Turns (State-Compressed):** Return a compact text Observation Envelope per step (window/URL/route, pruned AX/ARIA/OCR/TUI elements, newly opened modals/alerts, and 0-token step diff from `lab_preflight.py check-step --prev <p> --curr <c> --expect-change`).
     - **Anti-Dedup Dead-Click Guard:** Whenever `check-step` flags `NO_VISUAL_CHANGE` or `BLANK_OR_SOLID_SCREEN` or `BANNER_OR_STRIP_ALERT`, surface it explicitly to the Persona and allow immediate `zoom(step_id)` on the raw PNG.
     - **Micro-Batching With Abort-on-Surprise:** Persona may group `<= 3` obvious sequential actions per turn, but the harness MUST abort the batch immediately if an unexpected modal/dialog/window/URL change or dead-click occurs.
     - **History Compaction:** Summarize older step snapshots to 1-line action logs to prevent quadratic vision/context blowup.
   - **Checkpoint Contact Sheets + Mandatory Raw Zoom:** Every 4–6 steps (and before scoring), compose an area-averaged Contact Sheet (`cols=2` or `3`, `tile_width=640`, max 4–6 tiles per sheet) via:
     ```bash
     python3 <SKILL_DIR>/scripts/contact_sheet.py compose \
       --out .customer-lab/runs/<run_id>/evidence/<pid>-sheet-1.png \
       --cols 3 --tile-width 640 --dedup-mode visual --dedup-pct 1.0 \
       --title "<PID> PHASE-A" <step-pngs...>
     ```
     Before logging any **`P0` or `P1`** finding, the Persona MUST inspect and cite the **raw full-res PNG** (`zoom`), never a Contact Sheet thumbnail alone.
   - **Freeze & Lock Phase A (Code-Enforced Immutability):** Save Phase A JSON report (`score_out_of_10`, `verdict`, `prd_checks`, `findings`, `aha_moments`, `customer_quote`, `fix_verifications: []`) and lock it at **0 tokens** BEFORE revealing Phase B:
     ```bash
     python3 <SKILL_DIR>/scripts/lab_preflight.py lock-phase-a \
       --manifest .customer-lab/runs/<run_id>/manifest.json \
       --persona-id <pid> \
       --report .customer-lab/runs/<run_id>/reports/<pid>.json
     ```
3. **Phase B — Isolated Fix Verification (ONLY when `required_fix_ids` is non-empty):**
   - In a separate follow-up turn/session AFTER `lock-phase-a` succeeds, reveal ONLY the persona's assigned `required_fix_ids`, verify each with raw full-res screenshot proof, and populate `fix_verifications[]` without altering frozen Phase A `score_out_of_10`, `verdict`, `customer_quote`, or Phase A findings.
   - *(Optional cost tiering: Phase B and Orchestrator triage may use any faster/cheaper model tier you configure, as long as evidence & schema gates pass.)*

### B. Untouched Personas in `delta` Mode (`regression_check_personas`)
- **If `regression_strategy == "canary_backed_carryover"` (zero-setup default for any stack):** Covered by the verified `full` `base_run` + interactive canary persona(s) already inside `interactive_personas`. Do **NOT** fabricate fresh reports in `reports/` for carried-over personas.
- **If `regression_strategy == "smoke_visual_diff"` (when `smoke_capture_command` is configured):** Run 0-token smoke capture for each `pid` in `regression_check_personas`, then run:
  ```bash
  python3 <SKILL_DIR>/scripts/lab_preflight.py check-regression \
    --manifest .customer-lab/runs/<run_id>/manifest.json \
    --persona-id <pid> \
    --baseline-dir .customer-lab/runs/<base_run_id>/evidence/smoke-<pid> \
    --current-dir .customer-lab/runs/<run_id>/evidence/smoke-<pid> \
    --runtime-errors <N>
  ```
  - Exit `0`: clean 0-token proof written to `regression/<pid>.json`.
  - **Exit `11` (`ESCALATE_TO_INTERACTIVE`):** `manifest.json` is automatically updated to promote `<pid>` into `interactive_personas` -> run full blind Phase A for `<pid>`!

---

## Step 3 — Post-Lab Health & Leak Audit
While the isolated environment is still live, record `health: {"crashes": N, "leaks": N, "orphan_artifacts": N}` into `manifest.json` (`0` crashes/hangs, `0` memory/FD leaks, `0` orphan temp artifacts).

---

## Step 4 — Deterministic Gate, Finalization & Orchestrator Visual Verification
Run the deterministic gate + state finalizer:

```bash
# Authoritative Launch Gate (`full` mode -> exit 0 READY, 1 BLOCKED, 2 INCOMPLETE)
python3 <SKILL_DIR>/scripts/lab_preflight.py finalize-run \
  --lab-dir .customer-lab \
  --manifest .customer-lab/runs/<run_id>/manifest.json \
  --reports-dir .customer-lab/runs/<run_id>/reports \
  --require-screenshot-files \
  --require-phase-a-lock

# For RC-hop `delta` runs ONLY (returns DELTA_READY with launch_grade=false; never full READY):
python3 <SKILL_DIR>/scripts/lab_preflight.py finalize-run \
  --lab-dir .customer-lab \
  --manifest .customer-lab/runs/<run_id>/manifest.json \
  --reports-dir .customer-lab/runs/<run_id>/reports \
  --require-screenshot-files \
  --require-phase-a-lock \
  --allow-delta
```

- `finalize-run` evaluates `customer_lab_gate.py`, persists `state/last_full_run.json` (on full `READY`/`BLOCKED`) and `state/last_ready.json` (on full `READY` ONLY), and releases the active run lock cleanly.
- You can also invoke `customer_lab_gate.py` directly anytime as a read-only gate check.
- Orchestrator composes a single summary Contact Sheet (`contact_sheet.py`) of key findings/fixes to visually verify real defects vs harness quirks, then writes dated Lab Report (`docs/reports/<YYYY-MM-DD>-customer-lab-<ver>.md`) and curated Evidence Pack (`docs/evidence/.../`).

---

## Step 5 — Guaranteed Clean Teardown (Even on Interruption)
Always execute teardown (`trap` / `finally`): uninstall test app, wipe fixtures, stop mock services, shut down VM/simulator cleanly, and run `lab_preflight.py release-lock --lab-dir .customer-lab --run-id <run_id>`.

---

## Step 6 — Owner Decision Gate & Discovery/SDLC Handoff
- Filter `IDEA` items against `.discovery/decisions.md` (Taste Memory — never re-propose rejected ideas).
- Present Scorecard (explicitly stating `READY` vs `DELTA_READY` vs `BLOCKED`) to owner:
  - **`READY` (`full`, exit `0`):** Request owner's explicit release/tag approval (Hard Safety Floor).
  - **`DELTA_READY` (`delta`, `--allow-delta`):** Safe to proceed to next RC iteration; run `full` before GA launch.
  - **`BLOCKED` (exit `1`):** Owner approves blockers -> fix via `lean-sdlc` (`Spec-First` + `REG-xxx`) -> pass `zero-touch-qa` -> cut next RC -> Re-Lab!
