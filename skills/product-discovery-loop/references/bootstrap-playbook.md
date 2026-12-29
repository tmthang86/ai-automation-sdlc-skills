# `product-discovery-loop` — Mode 1: Bootstrap Playbook (v2.2)

Use this playbook (via `sdlc-setup` or directly) to create a minimal, JSON-configured `.discovery/` setup backed by the shipped `discovery_policy.py` and `run_discovery.sh` scripts.

---

## Step 1 — Fast Repo Survey
1. Detect stack (`package.json`, `pubspec.yaml`, `Cargo.toml`, `pyproject.toml`, `go.mod`, `Package.swift`).
2. If `<repo>/qa-engine.json` exists (`zero-touch-qa`), record its path so Discovery reuses its L1/NFR/E2E signals.
3. Locate router/screens, existing E2E screenshot folders, README/PRDs, and issue tracker (`git remote -v`).

## Step 2 — Ask 3–5 Short Questions (Skip Already Answered in `sdlc-setup`)
1. **Staging target & `allowed_hosts`:** Non-production `base_url`, explicit `allowed_hosts`, `healthcheck_url`, and test-account env vars.
2. **Extra Deny-List terms & allowlisted mutation paths:** Any app-specific dangerous buttons/URLs beyond EN+VI defaults, and safe read-like `POST` paths (e.g., `/api/auth/login`, `/api/search`).
3. **North Star & Explicit Non-Goals:** Top 2–3 core user journeys and 2–3 Non-Goals Judge must drop.
4. **Delivery channel & cadence:** GitHub Issues (`discovery:proposed`), Linear, AgentDesk cards, or local Digest; on-demand vs scheduled (`run_discovery.sh`).

## Step 3 — Generate Minimal `.discovery/` Files

Keep `.discovery/state/` in `.gitignore`. Generate ONLY:

### 1. `.discovery/PRODUCT_CONTEXT.md` (Shared with `virtual-customer-lab`)
Record Product, Target Users & Pricing/Positioning, Stage, North-Star Metric, Core User Journeys (1–3), and Explicit Non-Goals.

### 2. `.discovery/surface-map.json` (Pure JSON — Parseable by Python Stdlib & Node!)
```json
{
  "schema_version": "2.2",
  "environment": {
    "mode": "staging",
    "base_url": "http://localhost:3000",
    "allowed_hosts": ["localhost", "127.0.0.1"],
    "healthcheck_url": "http://localhost:3000/api/health",
    "watch_paths": ["src/", "app/", "packages/"],
    "qa_manifest": "qa-engine.json",
    "auth": { "strategy": "env_test_account", "env_vars": ["DISCOVERY_TEST_EMAIL", "DISCOVERY_TEST_PASSWORD"] }
  },
  "matrix": {
    "viewports": "desktop:1440x900,mobile:390x844",
    "themes": "light,dark",
    "locales": ["en"],
    "states": ["empty", "populated", "error"]
  },
  "surfaces": [
    { "id": "home", "path": "/", "priority": "high" }
  ],
  "e2e_harvest_dirs": [],
  "deny_list": {
    "extra_phrases": [],
    "url_patterns": [],
    "allowed_test_ids": [],
    "allowed_mutation_paths": ["/api/auth/login"]
  },
  "budgets": {
    "cooldown_hours": 12,
    "weekly_cadence_days": 7,
    "max_runs_per_day": 3,
    "max_screens_per_run": 5,
    "max_steps_per_plan": 25,
    "max_enhancements_per_week": 3,
    "min_recurrence_for_flaky_bug": 2
  }
}
```

### 3. `.discovery/decisions.md` (Owner Taste Memory)
Create the 5-column markdown table (`Date | Root Cause / Topic | Issue | Decision | Owner Reason / Rule`).

### 4. `.discovery/runner.<mjs|py|sh>` (Thin 0-Token Action-Plan Executor)
Must call `<SKILL_DIR>/scripts/discovery_policy.py` (or consume `discovery_policy.py export-js-policy --config .discovery/surface-map.json` in Node/Playwright — **zero hand-rolled regexes!**) to:
- Validate the entire plan upfront (`validate-plan`) AND intercept network requests (`evaluate_request` — blocking non-GET mutations not in `allowed_mutation_paths`) AND check resolved element accessible names before every click (refusing nameless controls!).
- Collect 0-token functional, L1 mathematical UI (overflow, static truncation, sibling overlap, dead controls, raw i18n keys, WCAG contrast, IME), and light NFR signals (CWV/Long Tasks/Heap or RSS/p95).
- Emit pruned interactive DOM/AX JSON (`<= 150` nodes) and compose Contact Sheets via `contact_sheet.py compose --dedup-mode visual --dedup-pct 1.0`.

### 5. Realistic "Customer World" Staging Seed Checklist
Seed messy real names (Vietnamese/CJK/Emoji, long titles), empty (`0`), singular (`1` — pluralization), large (`500+`), and `403`/error/offline states.

### 6. GitHub Labels & Incremental Wiring
- If using GitHub Issues, create labels once (`discovery:proposed`, `discovery:bug`, `discovery:uiux`, `discovery:perf`, `discovery:enhancement`, `discovery:approved`, `discovery:deferred`, `discovery:rejected`) via `gh label create ... --force`.
- Wire incrementally without unwiring other frameworks (using the installed `sdlc-setup` skill directory):
  ```bash
  python3 ~/.agents/skills/sdlc-setup/scripts/wire_agents_md.py --repo . --add product-discovery-loop
  ```

## Step 4 — Mandatory Self-Verification Checklist
- [ ] `discovery_policy.py check-action` refuses `"Delete account"`, `"Xóa tài khoản"` (both NFC and NFD), `"Gỡ bỏ"`, nameless icon click `{"op":"click","name":""}`, and external/prod URLs; `check-request` blocks unallowlisted `POST`.
- [ ] `run_discovery.sh --repo . --harness dry-run --no-quota-check` exits `0` cleanly (verifying gate + reservation and releasing the reservation WITHOUT advancing `last_sha` or schedule state).
- [ ] `.discovery/state/` is in `.gitignore` and zero secrets were committed.
