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

### Step 1 — Zero-Mutation Preflight & Fast Repo Survey
Resolve `<SKILL_DIR>` from this skill's own directory (never hardcode `~/.agents/skills/` — installs may live in `~/.claude/skills/` or project-local `.claude/skills/`). Run the built-in read-only preflight first (do NOT crawl the full codebase):

```bash
python3 <SKILL_DIR>/scripts/wire_agents_md.py --preflight --repo .
```

Inspect the JSON output (plus only high-signal manifests like `package.json`, `Package.swift`, `README.md`, or existing `qa-engine.json` / `.github/workflows/` to infer sensible defaults):
1. **Mode & host harnesses:** `setup_mode` (`fresh` vs `upgrade`), `upgrade_recommendations`, and `harnesses.claude` (CLI / `~/.claude` / `Claude.app` / env), `codex`, `antigravity`, and `gh` (`installed` + `authenticated`).
2. **Instruction files & casing:** `AGENTS.md` / `CLAUDE.md` (`bytes`, `lines`, `symlinked_together`, `separate_files`, `managed_block_outdated`), `case_mismatches` (wrong-case `claude.md` / `agents.md` — must be fixed before wiring!), and `AGENTS.override.md` warning.
3. **Git, existing configs & sibling skills:** `git.is_repo`, `git.has_commits` (warn if 0 commits because commit-pinned QA/Discovery gates require `HEAD`), `git.remote_is_github`, `existing_frameworks` (`config_outdated`, `qa_schema_version`), and `sibling_skills.missing` (if missing, tell the user to install/upgrade via `curl -fsSL https://raw.githubusercontent.com/tmthang86/ai-automation-sdlc-skills/main/install.sh | bash`).

### Step 2 — Interactive Question Cards (Zero-Prose Tool Call, Multi-Turn As Needed)
**CRITICAL Question-Card Protocol (Prevents Dropped Cards):**
1. **Check your active tool list** for a native question-card tool: `ask_question` (Antigravity), `AskUserQuestion` (Claude Code), or `ask_user` (AgentDesk).
2. **When a card tool IS available, invoke it IMMEDIATELY with ZERO prose before the tool call:** Do **NOT** output a markdown diagnosis block or a trailing lead-in sentence (`"Choose below:"` / `"Chọn tùy chọn bên dưới:"`) before calling the tool — writing prose first causes models to end the turn and drop the tool call! Instead, put the crisp 2–4 line preflight diagnosis (detected harnesses, `AGENTS.md`/`CLAUDE.md` status, `setup_mode`, warnings/pending upgrades) **directly at the top of `questions[0].question`** so the user reads the diagnosis and clicks options in one interactive card.
3. **Fallback ONLY when NO card tool exists in your active tool list (or the tool call fails):** Output the 5-line diagnosis followed immediately by explicit numbered multiple-choice options with `(Recommended)` first in the same message — never write `"Choose below:"` with nothing underneath.
4. **NEVER assume implicit approval:** Do NOT edit files or run bootstrap/QA execution steps until the user explicitly selects options. If the user asks a meta-question or reports a missing card (e.g., `"no question card?"` / `"không hiện thẻ câu hỏi?"`), immediately re-invoke the card tool directly (zero preceding prose) — or print numbered fallback choices if unavailable — and wait.

**Card Content (Adaptive Multi-Round at Agent Discretion, Concrete `(Recommended)` Options):**
- **If `setup_mode == "upgrade"`:** Focus cards on `upgrade_recommendations` (refreshing outdated managed block / `.sdlc/config.json`, bumping `qa-engine.json` to `2.2`, installing opt-in PreToolUse hooks for detected harnesses, consolidating separate `AGENTS.md`/`CLAUDE.md`, adding/removing frameworks, or running starter verification) instead of repeating fresh-setup questions.
- **If `setup_mode == "fresh"`:** Ask across **1 or more focused card rounds** (skip anything already specified by the user):
  1. **Framework & Instruction Wiring:** Which of the 4 frameworks (`lean-sdlc`, `zero-touch-qa`, `product-discovery-loop`, `virtual-customer-lab`, or `all`); default instruction wiring is **both `AGENTS.md` + `CLAUDE.md` symlink (`--symlink-mode always`)** (report whether Claude was detected; offer safe keep-separate vs consolidate if `separate_files`, and confirm rename first if `case_mismatches`).
  2. **Framework Tailoring (ONLY for selected frameworks — zero vendor or language lock-in):**
     - `lean-sdlc`: clean-context reviewer policy using any available provider/CLI/local model/human (never requires a specific vendor), solo PR CI vs Wave Batch CI (`scripts/ci/batch.sh`), living docs layout.
     - `zero-touch-qa`: inferred platform (GUI `web/ios/android/react-native/macos-*/windows/linux/desktop/electron/tauri/flutter` OR Non-UI `cli-api/backend-api/library/data-ml/custom` with `require_auditors: false`), starter/merge commands, plus **opt-in PreToolUse merge hook** (`.agents/hooks.json`, `.claude/settings.json`, or `--hook-format generic`).
     - `product-discovery-loop`: Web staging/local (`base_url` + `allowed_hosts`) vs `local-non-web` (Desktop/Mobile/CLI/Library — no fake loopback URL needed), delivery channel (GitHub Issues, GitLab, Linear, AgentDesk, or `local-digest`), auth env vars & extra Non-Goals/Deny-List phrases.
     - `virtual-customer-lab`: Persona Council size (`5` MVP vs `8` pre-launch) and release artifact format (installer, bundle dir, staging URL, or CLI/SDK package).

### Step 3 — Bootstrap Selected Frameworks (Zero Duplication, Single Wiring Pass)
Read [references/integration-matrix.md](./references/integration-matrix.md) so shared contracts are reused (`product-discovery-loop` reuses `qa-engine.json`; `virtual-customer-lab` shares `.discovery/PRODUCT_CONTEXT.md` & `decisions.md`).

For each selected framework (confirmed in `sibling_skills.present`), load **only its `references/bootstrap-playbook.md`** from `<SKILLS_ROOT>` (`sibling_skills.skills_root`):
- `lean-sdlc` -> `<SKILLS_ROOT>/lean-sdlc/references/bootstrap-playbook.md`
- `zero-touch-qa` -> `<SKILLS_ROOT>/zero-touch-qa/references/bootstrap-playbook.md`
- `product-discovery-loop` -> `<SKILLS_ROOT>/product-discovery-loop/references/bootstrap-playbook.md`
- `virtual-customer-lab` -> `<SKILLS_ROOT>/virtual-customer-lab/references/bootstrap-playbook.md`

Coordination rules during `sdlc-setup`:
- **Skip individual `wire_agents_md.py --add` calls inside playbooks** — Step 4 wires all selected frameworks once atomically.
- **GitHub labels (`discovery:*`):** Only run `gh label create` when `git.remote_is_github` and `harnesses.gh.authenticated` are true; otherwise skip cleanly and print exact commands in Step 5 handoff.
- **PreToolUse hooks (if opted in):** Safely merge into `.agents/hooks.json` and/or `.claude/settings.json` (preserving any existing user settings/hooks; see `<SKILLS_ROOT>/zero-touch-qa/references/harness-and-mcp.md`).

### Step 4 — Safely Wire `.sdlc/config.json` & `AGENTS.md` + `CLAUDE.md`
Run the built-in fail-closed wiring CLI once (defaults to `--symlink-mode always` to ensure **both** exact-uppercase `AGENTS.md` and `CLAUDE.md` symlink, keeps managed block `< 1.8 KB`, preserves custom `.sdlc/config.json` paths, existing rules, symlinks, CRLF/LF, and modes, and includes the **Role Guard**):

```bash
python3 <SKILL_DIR>/scripts/wire_agents_md.py \
  --repo . \
  --frameworks "<comma-separated-list-or-all>" \
  --symlink-mode always \
  [--project-name "<name>"]
```

Use `--add <fw>` or `--remove-framework <fw>` for incremental updates later (`--symlink-mode auto` or `--symlink-mode never` only when explicitly chosen). If `wire_agents_md.py` exits non-zero (damaged markers, wrong-case `claude.md`/`agents.md`, symlink loop, or external target), **stop and report the exact error/remediation** — never force-overwrite user rules.

### Step 5 — Dry-Run Verification & Concise Handoff
1. Verify `wire_agents_md.py` passed (exact-uppercase `AGENTS.md` + `CLAUDE.md` symlink, `< 16 KB` / `200` lines, `.sdlc/config.json` valid, no unresolved warnings).
2. Run each selected framework's 0-token checks (if `git.has_commits` is `false`, note checks requiring an initial commit):
   - **`lean-sdlc`:** `REGISTER.md` present; `bash -n scripts/ci/local-checks.sh` (and `scripts/ci/batch.sh` if created) + `scripts/ci/local-checks.sh` exits `0`.
   - **`zero-touch-qa`:** `qa_runner.py --manifest qa-engine.json --profile starter --validate-only` and `--profile merge --validate-only`; run `--profile starter` + `qa_merge_gate.py --report dist/qa-reports/latest-starter-summary.json --allow-profile starter --allow-fast --allow-dirty` (when `HEAD` exists); validate any installed hook JSON parses cleanly.
   - **`product-discovery-loop`:** `discovery_policy.py` deny tests (EN + VI NFC/NFD + nameless click + unallowlisted `POST`); `run_discovery.sh --repo . --harness dry-run --no-quota-check --skip-healthcheck` exits `0` (omit `--skip-healthcheck` if staging/local target is live).
   - **`virtual-customer-lab`:** run `lab_preflight.py preflight --repo . --artifact-sha256 bootstrap-dryrun --skip-qa-check --no-quota-check --dry-run` (verifies `personas.json` schema, unique IDs, zero blindness leaks, and optional `lab-config.json`), confirm `seed-world.*` resets cleanly, and verify `customer_lab_gate.py --help` exits `0`.
3. Confirm runtime state paths (`.discovery/state/`, `dist/qa-reports/`, screenshot dirs, `.customer-lab/runs/`, `.customer-lab/state/`) are in `.gitignore` and zero secrets were written.
4. Report created/updated files, enabled frameworks, detected harnesses & symlink state, and exact verification outputs concisely.
