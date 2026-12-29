# `virtual-customer-lab` — Mode 2: 7-Step Release Audit Execution Protocol (v2)

Always preserve **strict isolation order** (provision first, install second) and **2-phase true blindness** (score first, verify prior fixes second).

---

## Step 1 — Provision Isolated Environment FIRST & Create Run Manifest
1. Boot the clean isolated VM, container, clean browser environment, or clean device/simulator (**zero personal credentials**, zero host file access).
2. Compute `artifact_sha256` (or exact deployed commit SHA for Web staging) and generate `run_id` (`run_envelope.py`).
3. Create `.customer-lab/runs/<run_id>/manifest.json`:
   ```json
   {
     "run_id": "<run_id>",
     "artifact_sha256": "<sha256>",
     "expected_personas": ["P1", "P2", "P3", "P4", "P5"],
     "required_fix_ids": ["P1-01"],
     "min_buy_now_ratio": 0.75,
     "health": null
   }
   ```

## Step 2 — Verify & Install Real Release Artifact + Seed Customer World
- Verify release artifact signature/version/SHA-256 and install it into the **isolated environment** in its real system location (e.g., `/Applications/<App>.app` + `lsregister -f` inside macOS VM; real release staging bundle for Web).
- Run `.customer-lab/seed-world.*` to populate the messy Realistic Customer World + local mock services.

## Step 3 — Run Independent 2-Phase Blind Personas
Launch every Persona agent **from a neutral directory OUTSIDE the source repository** with GUI observation/control tools ONLY (no source-code read tools, no code edit tools). Run **sequentially** on shared displays (VM/Simulator) or in **isolated parallel tenants** on Web:
1. **Clean Reset Before Each Persona:** Re-seed the Customer World AND restore a complete clean app/OS baseline (prefs, storage, caches, OS permissions).
2. **Phase A — Pure Blind Evaluation (Zero Anchoring):**
   - Give the Persona ONLY its buyer persona profile, target price/value lens, and realistic user jobs (NEVER show prior-round bug lists or internal PRD IDs!).
   - Cap at ~18–28 steps; inspect key screenshots directly via vision (never judge UI from OCR text alone).
   - **Freeze `score_out_of_10` and `verdict` (`BUY_NOW | LEAN_BUY | WAIT_FOR_FIX | WONT_BUY`)** before moving to Phase B.
3. **Phase B — Separate Fix Verification Pass (Optional, when `required_fix_ids` is non-empty):**
   - In a separate follow-up turn AFTER Phase A's score/verdict are locked, verify the assigned prior-round fixes and record `fix_verifications[]` with screenshot proof.
4. Save each Persona's strict JSON (conforming to `schemas/persona-report.schema.json`, including `run_id`, `artifact_sha256`, and screenshot paths on all `P0`/`P1`) into `.customer-lab/runs/<run_id>/reports/<persona_id>.json`.

## Step 4 — Post-Lab Health & Leak Audit
Immediately after the final Persona finishes (while the isolated environment is still live), record `health: {"crashes": N, "leaks": N, "orphan_artifacts": N}` into `manifest.json` (zero crash/hang diagnostic logs, zero memory leaks, zero `.DS_Store` / orphan temp artifacts).

## Step 5 — Run Deterministic Launch Readiness Gate + Orchestrator Visual Verification
```bash
python3 <SKILL_DIR>/scripts/customer_lab_gate.py \
  --manifest .customer-lab/runs/<run_id>/manifest.json \
  --reports-dir .customer-lab/runs/<run_id>/reports \
  --require-screenshot-files
```
- Exit `2` (`INCOMPLETE`): missing persona, stale `run_id`/`artifact_sha256`, or P0/P1 lacking screenshot -> **cannot declare readiness**.
- Orchestrator visually reviews key evidence PNGs (optionally via `contact_sheet.py`) to filter harness quirks from real product defects, writes dated Lab Report (`docs/reports/<YYYY-MM-DD>-customer-lab-<ver>.md`) and curated repo Evidence Pack (`docs/evidence/.../`).

## Step 6 — Guaranteed Clean Teardown (Even on Interruption)
Always execute teardown (via `trap` / `finally`): uninstall test app, wipe fixtures, stop mock services, shut down VM/simulator cleanly.

## Step 7 — Owner Decision Gate & Discovery/SDLC Handoff
- Filter `IDEA` items against `.discovery/decisions.md` (Taste Memory — never re-propose rejected ideas).
- File owner-approved `P0`/`P1`/`P2`/`IDEA` items as `discovery:proposed` issues (or present Scorecard directly to owner):
  - **`READY` (exit `0`):** Request owner's explicit release/tag approval (Hard Safety Floor).
  - **`BLOCKED` (exit `1`):** Owner approves blockers -> fix via `lean-sdlc` (`Spec-First` + `REG-xxx`) -> pass `zero-touch-qa` -> cut next RC -> Re-Lab!
