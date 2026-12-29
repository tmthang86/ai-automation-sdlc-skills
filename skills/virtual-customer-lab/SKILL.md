---
name: virtual-customer-lab
description: >-
  Blind Customer Acceptance Testing (`virtual-customer-lab` v2) for Release
  Candidates. Bootstraps and runs a council of 5-8 independent buying personas
  against real release artifacts inside an isolated "Realistic Customer World"
  using 2-phase blindness (freeze score & `BUY_NOW|LEAN_BUY|WAIT_FOR_FIX|WONT_BUY`
  verdict BEFORE verifying prior fixes), enforced by a deterministic
  `customer_lab_gate.py` roster & evidence gate.
---

# Virtual Customer Lab — Blind Buying Persona Council (`virtual-customer-lab` v2)

Use this skill before **Release Candidates, major UX milestones, or commercial launches** to catch trust blockers invisible to unit/QA suites: permission popup storms, OS shortcut collisions, dead-end errors, unclear pricing/recovery UX, and true willingness to pay.

## Mode Router (Progressive Disclosure — Read ONLY What You Need)

| Active Intent | Mode | Read This Reference ONLY |
| :--- | :--- | :--- |
| Design Persona Council & realistic "Customer World" (`sdlc-setup` or direct) | **Mode 1 — Bootstrap** | [references/bootstrap-playbook.md](./references/bootstrap-playbook.md) |
| Run the 7-step Release Candidate Lab + deterministic Launch Gate | **Mode 2 — Run Audit** | [references/execution-protocol.md](./references/execution-protocol.md) |
| Configure blind GUI harnesses for Web, Mobile (Simulator vs Device), Desktop VM | **Harnesses** | [references/platform-harnesses.md](./references/platform-harnesses.md) |

## Five Non-Negotiable Invariants

1. **True 2-Phase Blindness (GUI-Only, Outside Repo):** Launch Persona agents **outside the source repository** with GUI tools only (cannot read code or edit files). In **Phase A**, each Persona explores blind and **freezes `score_out_of_10` and `verdict`** BEFORE seeing any prior-round fix checklist; **Phase B** verifies prior-round fixes separately so scores are never anchored.
2. **Provision Isolation FIRST, Then Install Real Release Artifact:** Boot the clean isolated VM/container/browser/device first, verify the artifact SHA-256 & signature, and install the exact candidate users receive (zero dev shortcuts or mocks).
3. **Zero Credentials & Complete Reset Per Persona:** Never place personal tokens, signing certs, or production secrets in the test environment. Restore a full clean baseline (app prefs, storage, OS permissions, seeded Customer World) before every Persona.
4. **Deterministic Completeness & Evidence Gate:** Never declare readiness from partial reports. Run [scripts/customer_lab_gate.py](./scripts/customer_lab_gate.py) to verify 100% expected roster coverage, exact `run_id` + `artifact_sha256` match, non-empty `prd_checks`, screenshot proof on every `P0`/`P1`, and clean health/leak audit (`READY` exit `0`, `BLOCKED` exit `1`, `INCOMPLETE` exit `2`).
5. **Closed Loop With Taste Memory & `lean-sdlc`:** Never edit product code inside the lab. Filter `IDEA` proposals against `.discovery/decisions.md` (if present), file owner-approved `P0–P2` / `IDEA` items as `discovery:proposed` issues -> fix via `lean-sdlc` (`Spec-First` + `REG-xxx`) -> `zero-touch-qa` -> Re-Lab.

## Launch Readiness Bar & Schema

Every Persona outputs Codex-strict JSON matching [schemas/persona-report.schema.json](./schemas/persona-report.schema.json) (`run_id`, `artifact_sha256`, `score_out_of_10`, verdict `BUY_NOW | LEAN_BUY | WAIT_FOR_FIX | WONT_BUY`, `prd_checks[]`, `fix_verifications[]`, `findings[]`, `aha_moments[]`, `customer_quote`):

- **`P0` (Blocker):** Crash, data loss, freeze, broken core feature -> **Must be `0`** (screenshot proof required).
- **`P1` (High — blocks `BUY_NOW`):** Broken common flow, permission storm, OS shortcut clash, dead-end error, severe overflow -> **Must be `0`** (screenshot proof required).
- **`P2` (Polish)** & **`IDEA` (Product Enhancement):** Logged for owner triage (`discovery:proposed`).
- **Default `READY` Gate (`customer_lab_gate.py`):** 100% roster complete, `0 P0`, `0 P1`, `BUY_NOW >= 75%`, all `required_fix_ids` verified fixed, and `0` crashes/leaks/orphan artifacts.
