# `virtual-customer-lab` — Mode 1: Bootstrap Playbook (v2.2)

Use this playbook (via `sdlc-setup` or directly) to design a sharp **Blind Buying Persona Council**, **Realistic Customer World** seeder, and optional low-token `lab-config.json` for **any project type, language, framework, or AI model provider**.

---

## Step 1 — Ground Personas in Product Positioning & Taste Memory
Read `.discovery/PRODUCT_CONTEXT.md` (if present), `docs/PRD.md` (or `README.md`), `.discovery/decisions.md`, and pricing/commercial positioning. Identify:
- Target price / plan tiers (or developer/internal adoption value) so Personas judge true willingness to adopt/buy (`BUY_NOW | LEAN_BUY | WAIT_FOR_FIX | WONT_BUY`).
- Product delivery form: **Web/SaaS**, **Mobile** (iOS/Android/Flutter/RN), **Native/Hybrid Desktop** (macOS/Windows/Linux/Electron/Tauri), or **CLI / Developer Tool / API SDK**.
- Every major user journey, supported locales, themes, accessibility modes, and target devices/environments.
- When run standalone (outside `sdlc-setup`), confirm Persona Council size (`5` MVP vs `8` pre-launch) and release artifact format via interactive question cards (`ask_question` / `AskUserQuestion` / `ask_user`, or numbered choices on plain CLI).

## Step 2 — Design 5–8 Sharp, Demanding Buyer Personas
Tailor archetypes to the actual product (start with 5 for MVP; expand to 8 before v1.0 launch):
1. **P1 — Mainstream Switcher:** Migrating from the incumbent; expects familiar ergonomics, safe undo, zero onboarding friction.
2. **P2 — Localized Domain Specialist:** Secondary locale (e.g., `vi`), live Light ↔ Dark switching, heavy core domain workflows. *(For CLI/SDK: international data/UTF-8 & realistic non-trivial project setup.)*
3. **P3 — Keyboard-First / Power User (Dark Mode):** Shortcuts, command palette, search/filter speed, zero tolerance for rough edges. *(For CLI/SDK: piping, flags, exit codes, JSON output, shell completion.)*
4. **P4 — Mouse-Only / Non-Technical / First-Time User:** Menus, empty states, tooltips, integrations, error recovery without memorising shortcuts or reading deep internals.
5. **P5 — Skeptical Buyer & Privacy/Trust Critic:** Pricing transparency, trial/billing clarity, permission prompts, safe defaults, 1-click undo/restore, `403`/permission-denied recovery, security hygiene.
6. **P6 — Heavy-Load / Edge-Case Stress User:** Large datasets, bulk operations, offline/slow networks, maximized multi-panel layouts, destructive confirmation guards.
7. **P7 — Design Systems & Responsive Lead:** Every theme/preset, narrow viewport collapse/auto-restore, WCAG contrast, reduce-transparency, visual polish. *(For CLI/SDK: `--help` readability, error diagnostics, terminal width/no-color compliance.)*
8. **P8 — Multilingual / Unicode / APAC Edge User:** Vietnamese/CJK/Emoji names, copy/paste, search, export timestamps, path/encoding edge cases.

## Step 3 — Generate Minimal `.customer-lab/` Scaffold
```text
<repo>/.customer-lab/
├── personas.json          # 5-8 Persona profiles (id, name, locale, theme, viewport, goal_prompt — ZERO repo/source/PRD paths!)
├── seed-world.<sh|py|ts|...>  # Messy realistic "Customer World" (Unicode, duplicates, empty, 403/restricted, large dataset, mock local services)
├── lab-config.json        # Optional v2.2 low-token config (argv commands, full_council_triggers, surface_owners — works cleanly if omitted!)
├── runs/                  # Gitignored per-run manifests, raw screenshots, contact sheets, phase_a_locks, regression proofs
└── state/                 # Gitignored idempotency & baseline pointers (last_ready.json, last_full_run.json, active_run.json)
```

### Optional `.customer-lab/lab-config.json` (Language- & Vendor-Agnostic)
All project hooks use plain `argv` command arrays (works equally well with Python, Node, Go, Rust, Swift, Dart, Java, C#, or shell scripts). Omit `smoke_capture_command` to use zero-setup `canary_backed_carryover` in `delta` mode:

```json
{
  "schema_version": "2.2",
  "min_buy_now_ratio": 0.75,
  "healthcheck_url": "",
  "seed_command": null,
  "smoke_capture_command": null,
  "max_delta_files": 25,
  "canary_count": 1,
  "delta_diff_threshold_pct": 1.0,
  "row_banner_guard_pct": 20.0,
  "full_council_triggers": [
    "**/auth*", "**/billing*", "**/payment*", "**/permission*",
    "**/security*", "**/migration*", "**/schema*", "**/install*"
  ],
  "surface_owners": {
    "P2": ["src/i18n/", "src/theme/"],
    "P7": ["src/theme/", "src/styles/"]
  }
}
```

- If `product-discovery-loop` is NOT enabled and `.discovery/PRODUCT_CONTEXT.md` or `.discovery/decisions.md` is missing, create minimal shared copies of both (matching `sdlc-setup`'s shared contract so Persona evaluations and Taste Memory stay grounded).
- Add `.customer-lab/runs/` and `.customer-lab/state/` to `.gitignore`. Keep only curated Lab Reports (`docs/reports/<YYYY-MM-DD>-customer-lab-<ver>.md`) and small verified Evidence Packs (`docs/evidence/.../`) in git.

## Step 4 — Incremental Wiring & Deterministic 0-Token Verification
1. **Incremental Wiring (Standalone Only — Skip When Invoked via `sdlc-setup`):** Resolve `<SKILLS_ROOT>` from this skill's parent directory (never hardcode a single vendor skills folder):
   ```bash
   python3 <SKILLS_ROOT>/sdlc-setup/scripts/wire_agents_md.py --repo . --add virtual-customer-lab
   ```
2. **0-Token Bootstrap Verification:**
   - [ ] Run Layer-0 dry-run preflight (validates `personas.json` schema, unique IDs, **zero blindness leaks**, and optional `lab-config.json` without creating state):
     ```bash
     python3 <SKILL_DIR>/scripts/lab_preflight.py preflight \
       --repo . --artifact-sha256 bootstrap-dryrun \
       --skip-qa-check --no-quota-check --dry-run
     ```
   - [ ] `.customer-lab/seed-world.*` (or configured `seed_command`) resets completely between personas and contains zero personal credentials or production URLs.
   - [ ] `<SKILL_DIR>/scripts/customer_lab_gate.py --help` exits `0`, and both `.customer-lab/runs/` and `.customer-lab/state/` are in `.gitignore`.
