# `virtual-customer-lab` — Mode 1: Bootstrap Playbook (v2)

Use this playbook (via `sdlc-setup` or directly) to design a sharp **Blind Buying Persona Council** and **Realistic Customer World** seeder for any product.

---

## Step 1 — Ground Personas in Product Positioning & Taste Memory
Read `.discovery/PRODUCT_CONTEXT.md` (if present), `docs/PRD.md`, `.discovery/decisions.md`, and pricing/commercial positioning. Identify:
- Target price / plan tiers (or internal value metric) so Personas judge true willingness to buy (`BUY_NOW / LEAN_BUY / WAIT_FOR_FIX / WONT_BUY`).
- Every major PRD area so all core journeys have clear Persona ownership.
- Supported locales, themes, accessibility modes, and target devices.
- When run standalone (outside `sdlc-setup`), confirm Persona Council size (`5` MVP vs `8` pre-launch) and release build artifact format via interactive question cards (`ask_question` / `AskUserQuestion` / `ask_user`).

## Step 2 — Design 5–8 Sharp, Demanding Buyer Personas
Cover distinct real-world buyer archetypes tailored to the product (start with 5 for MVP; expand to 8 before v1.0 launch):
1. **P1 — Mainstream Switcher:** Migrating from the incumbent; expects familiar ergonomics, safe undo, zero onboarding friction.
2. **P2 — Localized Domain Specialist:** Secondary locale (e.g., `vi`), live Light ↔ Dark switching, heavy core creative/domain workflows.
3. **P3 — Keyboard-First Power User (Dark Mode):** Shortcuts, command palette, search/filter speed, zero tolerance for technical rough edges.
4. **P4 — Mouse-Only / Non-Technical User:** Menus, empty states, tooltips, integrations, error recovery without knowing shortcuts.
5. **P5 — Skeptical Buyer & Privacy/Trust Critic:** Pricing transparency, trial/billing clarity, permission prompts, safe defaults, 1-click undo/restore, `403`/permission-denied recovery.
6. **P6 — Heavy-Load / Edge-Case Stress User:** Large datasets, bulk operations, offline/slow networks, maximized multi-panel layouts, destructive confirmation guards.
7. **P7 — Design Systems & Responsive Lead:** Every theme/preset, narrow viewport collapse/auto-restore, WCAG contrast, reduce-transparency, visual polish.
8. **P8 — Multilingual / Unicode / APAC Edge User:** Vietnamese/CJK/Emoji names, copy/paste, search, export timestamps, tab/window ergonomics.

## Step 3 — Generate Minimal `.customer-lab/` Scaffold
```text
<repo>/.customer-lab/
├── personas.json          # 5-8 Persona profiles (id, name, locale, theme, viewport, goal_prompt — NO source-code paths!)
├── seed-world.<sh|py|ts>  # Messy realistic "Customer World" (Unicode, duplicates, empty, 403/restricted, large dataset, mock local services)
└── runs/                  # Gitignored heavy raw screenshots & per-persona logs
```
- If `product-discovery-loop` is NOT enabled and `.discovery/PRODUCT_CONTEXT.md` or `.discovery/decisions.md` is missing, create minimal shared copies of both (matching `sdlc-setup`'s shared contract so Persona evaluations and Taste Memory stay grounded).
- Add `.customer-lab/runs/` to `.gitignore`. Keep only curated Lab Reports (`docs/reports/<YYYY-MM-DD>-customer-lab-<ver>.md`) and small verified Evidence Packs (`docs/evidence/.../`) in git.

## Step 4 — Incremental Wiring & Deterministic 0-Token Verification
1. **Incremental Wiring (Standalone Only — Skip When Invoked via `sdlc-setup`):** Resolve `<SKILLS_ROOT>` from this skill's parent directory (never hardcode `~/.agents/skills/`):
   ```bash
   python3 <SKILLS_ROOT>/sdlc-setup/scripts/wire_agents_md.py --repo . --add virtual-customer-lab
   ```
2. **0-Token Bootstrap Verification:**
   - [ ] `.customer-lab/personas.json` parses as valid JSON, defines 5–8 unique non-empty persona IDs (`P1`..`P8`), and contains **zero** repo/source-code paths or internal PRD file pointers (preserves blind testing).
   - [ ] `.customer-lab/seed-world.*` passes syntax check (`bash -n` / `python3 -m py_compile`), is executable (`chmod +x`), resets completely between personas, and contains zero personal credentials or production URLs.
   - [ ] `<SKILL_DIR>/scripts/customer_lab_gate.py --help` exits `0` and `.customer-lab/runs/` is in `.gitignore`.
