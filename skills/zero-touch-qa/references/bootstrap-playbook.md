# `zero-touch-qa` — Mode 1: Bootstrap Playbook (v2.1)

Use this playbook (via `sdlc-setup` or directly) to wire a minimal, trusted `qa-engine.json` with named profiles (`starter`, `fast`, `merge`, `release`) into any repository.

---

## Step 1 — Survey Platform & Existing Test Infrastructure
1. Identify `platform`: `web`, `ios`, `android`, `macos-appkit`, `macos-swiftui`, `desktop`, `electron`, `flutter`, or `cli-api`.
2. Locate existing unit tests, linters, E2E suites, and screenshot output directories (outside `dist/qa-reports/`).
3. Define **3–6 specialist `auditor_groups`** with lowercase safe IDs (`^[a-z0-9][a-z0-9_-]{0,63}$`, e.g., `shell-menus`, `views`, `modals`, `contrast-i18n`).

## Step 2 — Generate `<repo>/qa-engine.json` (Trusted Executable Manifest)
Prefer `argv` array commands (`["pytest", "-q"]`) over `shell: true` strings. Always define explicit `profiles` so starter repos never fail default commands:

```json
{
  "schema_version": "2.1",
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
    "starter": { "layers": ["spec_gate", "l1_invariants", "regression_gate"], "allow_fast": true, "require_auditors": false, "require_clean_tree": false },
    "fast": { "layers": ["spec_gate", "l1_invariants"], "allow_fast": true, "require_auditors": false, "require_clean_tree": false },
    "merge": { "layers": ["spec_gate", "l1_invariants", "regression_gate"], "allow_fast": false, "require_auditors": true, "require_clean_tree": true }
  },
  "auditor_groups": [
    { "id": "shell-menus", "title": "Shell & Navigation", "screenshot_patterns": ["*shell*", "*nav*"] }
  ],
  "convergence": { "max_iterations": 5, "fail_on_severities": ["P0", "P1", "P2"], "require_regression_test_per_bug": true }
}
```

Add `l2_fuzzer`, `nfr_gate`, and `l3_live_e2e` as the repo matures, and expand `profiles.merge.layers` accordingly.

## Step 3 — Incremental Wiring & Verification
1. Add BOTH `dist/qa-reports/` and your screenshot output dir (e.g., `artifacts/e2e/`) to `.gitignore` so test screenshots never dirty the working tree. Prefer writing screenshots directly to `$QA_SCREENSHOT_DIR` (`$QA_RUN_DIR/screenshots`, set automatically by `qa_runner.py`); PNGs harvested from `screenshot_globs` must be fresher than run start (`mtime >= run_start`).
2. Wire incrementally without clobbering other enabled frameworks (point to the installed `sdlc-setup` skill directory, e.g., `~/.agents/skills/sdlc-setup` or `~/.claude/skills/sdlc-setup`):
   ```bash
   python3 ~/.agents/skills/sdlc-setup/scripts/wire_agents_md.py --repo . --add zero-touch-qa
   ```
3. Run strict validation (0 tokens):
   ```bash
   python3 ~/.agents/skills/zero-touch-qa/scripts/qa_runner.py --manifest qa-engine.json --profile starter --validate-only
   ```
4. Run `--profile starter` once and confirm the starter gate exits `0`:
   ```bash
   python3 ~/.agents/skills/zero-touch-qa/scripts/qa_merge_gate.py \
     --report dist/qa-reports/latest-starter-summary.json \
     --allow-profile starter --allow-fast --allow-dirty
   ```
