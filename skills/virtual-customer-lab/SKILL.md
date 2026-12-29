---
name: virtual-customer-lab
description: >-
  Ultra-low-token Blind Customer Acceptance Testing (`virtual-customer-lab` v2.2)
  for Release Candidates across any language, framework, platform, or AI model
  provider. Uses a fail-closed Layer-0 0-token preflight gate, State-Compressed
  Observation Loops with Contact Sheets and dead-click sensors, code-enforced
  True 2-Phase Blindness (freeze Phase A score & `BUY_NOW|LEAN_BUY|WAIT_FOR_FIX|WONT_BUY`
  verdict BEFORE Phase B fix verification), explicit `full` vs `delta` RC modes,
  and deterministic `customer_lab_gate.py` launch gating.
---

# Virtual Customer Lab — Low-Token Blind Buying Persona Council (`virtual-customer-lab` v2.2)

Use this skill before **Release Candidates, major UX milestones, or commercial launches** on any product type (Web, Mobile, Desktop, Electron/Tauri, CLI/SDK) and with **any AI model or harness** (zero vendor lock-in) to catch real customer blockers invisible to unit/QA suites: findability confusion, permission popup storms, OS shortcut collisions, dead-end errors, unclear pricing/recovery UX, and true willingness to pay.

## Mode Router (Progressive Disclosure — Read ONLY What You Need)

| Active Intent | Mode | Read This Reference ONLY |
| :--- | :--- | :--- |
| Design Persona Council, Customer World & optional `lab-config.json` | **Mode 1 — Bootstrap** | [references/bootstrap-playbook.md](./references/bootstrap-playbook.md) |
| Run Layer-0 Preflight, Low-Token Blind Personas (`full` or `delta`) & Gate | **Mode 2 — Run Audit** | [references/execution-protocol.md](./references/execution-protocol.md) |
| Configure Observation Envelope & blind harnesses (Web, Mobile, Desktop, CLI/SDK) | **Harnesses** | [references/platform-harnesses.md](./references/platform-harnesses.md) |

## Six Non-Negotiable Invariants

1. **Layer-0 Fail-Closed 0-Token Preflight (`lab_preflight.py`):** Before burning any Persona tokens, verify quota (fail-closed if missing/unknown/`>= 95%` unless `--no-quota-check`), `personas.json` leak hygiene, artifact SHA-256 (file, bundle dir, or deployed commit/URL), staging healthcheck, `zero-touch-qa` pass on the exact commit (when enabled), and READY idempotency (`exit 10` = 0-token skip when artifact + personas + seed + fixes already passed `full` `READY`).
2. **True 2-Phase Blindness (GUI/User-Surface Only, Outside Repo):** Launch each Persona in its **own fresh context outside the source repository** with user-surface tools only (no source-code read/edit tools; never multiplex personas in one thread). In **Phase A**, explore blind and lock `score_out_of_10`, `verdict`, `customer_quote`, and Phase A findings via `lab_preflight.py lock-phase-a` **BEFORE** revealing `required_fix_ids` in **Phase B**.
3. **Low-Token Without Losing Blindness (State-Compressed Loop):** Drive blind from step 1 (never replace Phase A with a scripted E2E happy path). Use **1 First-Impression screenshot** + compact AX/OCR/TUI text deltas + micro-batches (`<= 3` actions, abort-on-surprise) + 0-token `check-step` dead-click detection (`NO_VISUAL_CHANGE` — never silently swallow dead clicks!) + area-averaged Contact Sheets (`4–6` tiles, `tile_width >= 640`, `contact_sheet.py`) + mandatory full-res `zoom()` for every `P0`/`P1` and Phase B fix.
4. **Provision Isolation FIRST, Zero Credentials & Full Reset Per Persona:** Boot the clean isolated VM/container/browser/device/sandbox first, install the real release artifact, keep zero personal secrets/tokens, and restore a full clean baseline before every Persona.
5. **Explicit `full` vs `delta` Provenance (`customer_lab_gate.py`):**
   - `full` mode runs all `expected_personas` interactively -> `READY` (`exit 0`, `launch_grade: true`).
   - `delta` mode (for small RC hops) anchors strictly to a prior verified `full` `base_run` (forbids delta-on-delta chaining and forbids carrying over any base persona with P0/P1/BUG), runs impacted personas + canary (or 0-token `check-regression` visual diff with auto-escalation `exit 11`), and **never masquerades as full `READY`**: returns `DELTA_READY` (`exit 0`, `launch_grade: false`) ONLY when `--allow-delta` is explicitly passed.
6. **Closed Loop With Taste Memory & `lean-sdlc`:** Never edit product code inside the lab. Filter `IDEA` proposals against `.discovery/decisions.md` (if present), file owner-approved `P0–P2` / `IDEA` items -> fix via `lean-sdlc` (`Spec-First` + `REG-xxx`) -> `zero-touch-qa` -> Re-Lab.

## Launch Readiness Bar, Strict Schema & Built-In 0-Token Scripts

Every Persona outputs strict JSON matching [schemas/persona-report.schema.json](./schemas/persona-report.schema.json) (standard JSON Schema Draft 2020-12, `additionalProperties: false`, all keys required — works with any model/provider):
- **`P0` (Blocker)** & **`P1` (High — blocks `BUY_NOW`):** Must be **`0`** (raw full-res screenshot proof required; Contact Sheet tiles alone never suffice).
- **`P2` (Polish)** & **`IDEA` (Product Enhancement):** Logged for owner triage.
- **Default `READY` Gate (`customer_lab_gate.py`):** `run_mode == "full"`, 100% roster complete, `0 P0`, `0 P1`, `BUY_NOW >= 75%`, all `required_fix_ids` verified with screenshot proof + intact Phase A locks, and `0` crashes/leaks/orphan artifacts (`0` READY, `1` BLOCKED, `2` INCOMPLETE).
- **Built-In Python 3.9+ Stdlib Scripts (0 External Deps):**
  - [scripts/lab_preflight.py](./scripts/lab_preflight.py): `preflight`, `lock-phase-a`, `check-step`, `check-regression`, `finalize-run`, `release-lock`
  - [scripts/customer_lab_gate.py](./scripts/customer_lab_gate.py): deterministic `full` / `delta` completeness, Phase-A lock, health & evidence gate
  - [scripts/contact_sheet.py](./scripts/contact_sheet.py): area-averaged banner-guarded Contact Sheet compositor, perceptual diff & filmstrip checker
  - [scripts/run_envelope.py](./scripts/run_envelope.py): shared SHA-256 (file & dir bundle), atomic JSON, locking & git-delta helpers
