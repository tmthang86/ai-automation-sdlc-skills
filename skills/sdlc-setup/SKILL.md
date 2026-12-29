---
name: sdlc-setup
description: >-
  Interactive one-shot project setup skill for the AI Automation SDLC Skills
  Suite (`ai-automation-sdlc-skills`). Surveys any repository, lets the user
  pick which of the 4 composable frameworks to apply (`lean-sdlc`,
  `zero-touch-qa`, `product-discovery-loop`, `virtual-customer-lab`, or `all`),
  bootstraps minimal project configs + `.sdlc/config.json`, and safely wires a
  compact Role-Guarded block into `AGENTS.md` / `CLAUDE.md` so future regular
  sessions route to installed frameworks automatically.
---

# SDLC Project Setup (`sdlc-setup`) — One-Shot Framework Installer

Use this skill when setting up, adding, removing, or updating SDLC/QA/Discovery/Customer-Lab frameworks in any repository.

## Procedure (5 Steps)

### Step 1 — Fast Repo Survey & Environment Preflight
Inspect high-signal files only (do NOT crawl the full codebase):
1. **Stack & build:** `package.json`, `pubspec.yaml`, `Cargo.toml`, `pyproject.toml`, `go.mod`, `Package.swift`, `Makefile`, `docker-compose*.yml`.
2. **Existing instructions & overrides:** `AGENTS.md`, `CLAUDE.md` (check symlink targets!), `AGENTS.override.md` (warn if present, as Codex gives it precedence), `.sdlc/config.json`, `qa-engine.json`, `.discovery/`, `.customer-lab/`, `docs/`, `plans/`, `.github/workflows/`.
3. **Sibling skill preflight:** Check that the sibling directories (`../lean-sdlc`, `../zero-touch-qa`, `../product-discovery-loop`, `../virtual-customer-lab`) exist beside this skill. If any selected framework is missing (e.g., installed via `--only sdlc-setup` or partial `npx skills add`), tell the user to install the full suite first (`./install.sh` or `npx skills add tmthang86/ai-automation-sdlc-skills -g`).

### Step 2 — Recommend & Ask the User Which Frameworks to Apply
Present a 5-line repo diagnosis and ask **in one concise turn**:
1. **Which frameworks to enable** (or add/remove from existing `.sdlc/config.json`):
   - **`lean-sdlc`** — Spec-First, 1 task/worktree, `REG-xxx` Zero-Repeat-Bug, Risk-Tiered Fresh Cross-Model Review, Round 2+ Reviewer Takeover, Wave Batch CI.
   - **`zero-touch-qa`** — Hard QA Gate: `qa-engine.json` profiles (`starter/fast/merge/release`), L1 invariants, L2 fuzzer, NFR gate, L3 isolated E2E, L4 Specialist Contact-Sheet Vision, commit/run-pinned Merge Gate & PreToolUse hooks.
   - **`product-discovery-loop`** — Low-token continuous Bug/UI-UX/Enhancement proposals (`0` tokens on idle days, 3-phase Explorer, EN/VI code-enforced `discovery_policy.py`, Anti-Spam Judge, Owner Taste Memory).
   - **`virtual-customer-lab`** — 2-phase Blind Buying Persona Council on real release artifacts + deterministic `customer_lab_gate.py` launch readiness gate.
   - **`all`** — Enable and compose all 4 frameworks cleanly.
2. **Ask 3–5 targeted tailoring questions** ONLY for selected frameworks (staging URL & `allowed_hosts`, test-account env vars, Non-Goals & Deny-List extras, reviewer model order, release build artifact format). Wait for answers before writing files.

### Step 3 — Bootstrap Selected Frameworks (Zero Duplication)
Read [references/integration-matrix.md](./references/integration-matrix.md) so shared files are reused (e.g., `product-discovery-loop` reuses `qa-engine.json` L1/NFR paths; `virtual-customer-lab` shares `.discovery/PRODUCT_CONTEXT.md` & `decisions.md`).

For each selected framework (after confirming its sibling folder exists), load **only its `references/bootstrap-playbook.md`**:
- `lean-sdlc` -> `../lean-sdlc/references/bootstrap-playbook.md`
- `zero-touch-qa` -> `../zero-touch-qa/references/bootstrap-playbook.md`
- `product-discovery-loop` -> `../product-discovery-loop/references/bootstrap-playbook.md`
- `virtual-customer-lab` -> `../virtual-customer-lab/references/bootstrap-playbook.md`

### Step 4 — Safely Wire `.sdlc/config.json` & `AGENTS.md` / `CLAUDE.md`
Run the built-in fail-closed wiring CLI (keeps the managed block strictly `< 1.8 KB`, preserves existing rules, symlinks, line endings, and file modes, and includes the **Role Guard**):

```bash
python3 <SKILL_DIR>/scripts/wire_agents_md.py \
  --repo . \
  --frameworks "<comma-separated-list-or-all>" \
  [--project-name "<name>"]
```

To add or remove a single framework later without touching others, use `--add <fw>` or `--remove-framework <fw>`. If `wire_agents_md.py` exits non-zero (damaged markers, symlink loop, or external symlink target), **stop and report the exact line numbers** — never force-overwrite user rules.

### Step 5 — Dry-Run Verification & Concise Handoff
1. Verify `wire_agents_md.py` passed (`AGENTS.md` + `CLAUDE.md` clean, `< 16 KB` / `200` lines, `.sdlc/config.json` valid).
2. Run each selected framework's 0-token validation (`qa_runner.py --validate-only`, `gate_common.py check --no-quota-check`, `discovery_policy.py` deny test, `local-checks.sh`).
3. Confirm runtime state paths (`.discovery/state/`, `dist/qa-reports/`, `.customer-lab/runs/`) are in `.gitignore` and zero secrets were written.
4. Report created/updated files, enabled frameworks, and exact verification outputs concisely.
