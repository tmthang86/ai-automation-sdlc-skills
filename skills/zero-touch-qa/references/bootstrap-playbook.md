# `zero-touch-qa` — Mode 1: Bootstrap Playbook (v2.2)

Use this playbook (via `sdlc-setup` or directly) to wire a minimal, trusted `qa-engine.json` with named profiles (`starter`, `fast`, `merge`, `release`) into any repository.

---

## Step 1 — Survey Platform & Existing Test Infrastructure
1. Identify `platform`:
   - **GUI apps:** `web`, `ios`, `android`, `react-native`, `macos-appkit`, `macos-swiftui`, `windows`, `linux`, `desktop`, `electron`, `tauri`, `flutter`.
   - **Non-UI / headless projects:** `cli-api`, `backend-api`, `library`, `data-ml`, or `custom`.
2. Locate existing unit tests, linters/typecheckers, property/fuzz tests, E2E suites, and (for GUI apps only) screenshot output directories (outside `dist/qa-reports/`).
3. **GUI apps only:** Define **3–6 specialist `auditor_groups`** with lowercase safe IDs (`^[a-z0-9][a-z0-9_-]{0,63}$`, e.g., `shell-menus`, `views`, `modals`, `contrast-i18n`). **Non-UI projects (`cli-api`, `backend-api`, `library`, `data-ml`) MUST omit `auditor_groups` (or set `[]`) and set `require_auditors: false`** so zero-screenshot repos never fail L4!
4. When run standalone (outside `sdlc-setup`), confirm platform/layers and whether to install optional local PreToolUse merge hooks via interactive question cards (`ask_question` / `AskUserQuestion` / `ask_user`, or numbered choices on plain CLI).

## Step 2 — Generate `<repo>/qa-engine.json` (Trusted Executable Manifest)
Prefer `argv` array commands (`["pytest", "-q"]`, `["go", "test", "./..."]`, `["cargo", "test"]`, `["dotnet", "test"]`, `["swift", "test"]`) over `shell: true` strings. Always start `starter` with commands that **already work in this repo** so bootstrap succeeds on day 1:

### Pattern A — GUI App (Web / Mobile / Desktop / Flutter / Electron / Tauri)
```json
{
  "schema_version": "2.2",
  "project": "MyApp",
  "platform": "web",
  "report_dir": "dist/qa-reports",
  "screenshot_globs": ["artifacts/e2e/**/*.png"],
  "layers": {
    "spec_gate": { "command": ["npm", "run", "lint"] },
    "l1_invariants": { "command": ["npx", "playwright", "test", "tests/qa/l1.spec.ts"] },
    "regression_gate": { "command": ["npm", "test"] }
  },
  "profiles": {
    "starter": { "layers": ["spec_gate", "regression_gate"], "allow_fast": true, "require_auditors": false, "require_clean_tree": false },
    "fast": { "layers": ["spec_gate", "l1_invariants"], "allow_fast": true, "require_auditors": false, "require_clean_tree": false },
    "merge": { "layers": ["spec_gate", "l1_invariants", "regression_gate"], "allow_fast": false, "require_auditors": true, "require_clean_tree": true }
  },
  "auditor_groups": [
    { "id": "shell-menus", "title": "Shell & Navigation", "screenshot_patterns": ["*shell*", "*nav*"] }
  ],
  "convergence": { "max_iterations": 5, "fail_on_severities": ["P0", "P1", "P2"], "require_regression_test_per_bug": true }
}
```

### Pattern B — Non-UI / Headless Project (Backend API / CLI / Library / Data-ML — Any Language)
```json
{
  "schema_version": "2.2",
  "project": "MyService",
  "platform": "backend-api",
  "report_dir": "dist/qa-reports",
  "layers": {
    "spec_gate": { "command": ["pytest", "-q", "-m", "contract"] },
    "regression_gate": { "command": ["pytest", "-q"] }
  },
  "profiles": {
    "starter": { "layers": ["regression_gate"], "allow_fast": true, "require_auditors": false, "require_clean_tree": false },
    "fast": { "layers": ["spec_gate"], "allow_fast": true, "require_auditors": false, "require_clean_tree": false },
    "merge": { "layers": ["spec_gate", "regression_gate"], "allow_fast": false, "require_auditors": false, "require_clean_tree": true }
  },
  "convergence": { "max_iterations": 5, "fail_on_severities": ["P0", "P1", "P2"], "require_regression_test_per_bug": true }
}
```

Add `l1_invariants` (API/schema/UI contracts), `l2_fuzzer` (seeded property/state fuzzing), `nfr_gate` (latency/memory/leak budget), and `l3_live_e2e` as the repo matures, and expand `profiles.merge.layers` accordingly.

## Step 3 — Optional PreToolUse Hooks, Wiring & Verification
Resolve `<SKILL_DIR>` from this skill's own directory and `<SKILLS_ROOT>` from its parent (never hardcode `~/.agents/skills/` — installs may live in `~/.claude/skills/` or project-local paths).

1. **`.gitignore`:** Add BOTH `dist/qa-reports/` and your screenshot output dir (e.g., `artifacts/e2e/`) to `.gitignore` so test screenshots never dirty the working tree. Prefer writing screenshots directly to `$QA_SCREENSHOT_DIR` (`$QA_RUN_DIR/screenshots`, set automatically by `qa_runner.py`); PNGs harvested from `screenshot_globs` must be fresher than run start (`mtime >= run_start`).
2. **Optional PreToolUse Merge Hooks (if opted in by user):** Based on detected host harnesses, safely merge the matching `qa_merge_gate.py --hook-stdin` block from [harness-and-mcp.md](./harness-and-mcp.md) into `.agents/hooks.json` (Antigravity) and/or `.claude/settings.json` (Claude Code) without clobbering existing settings, then verify valid JSON.
3. **Incremental Wiring (Standalone Only — Skip When Invoked via `sdlc-setup`):**
   ```bash
   python3 <SKILLS_ROOT>/sdlc-setup/scripts/wire_agents_md.py --repo . --add zero-touch-qa
   ```
4. **Strict Manifest Validation (0 Tokens — Validate Both `starter` and `merge`):**
   ```bash
   python3 <SKILL_DIR>/scripts/qa_runner.py --manifest qa-engine.json --profile starter --validate-only
   python3 <SKILL_DIR>/scripts/qa_runner.py --manifest qa-engine.json --profile merge --validate-only
   ```
5. **Run Starter Profile Once & Confirm Starter Gate Exits `0`** *(requires at least 1 git commit so `HEAD` exists)*:
   ```bash
   python3 <SKILL_DIR>/scripts/qa_runner.py --manifest qa-engine.json --profile starter
   python3 <SKILL_DIR>/scripts/qa_merge_gate.py \
     --report dist/qa-reports/latest-starter-summary.json \
     --allow-profile starter --allow-fast --allow-dirty
   ```
