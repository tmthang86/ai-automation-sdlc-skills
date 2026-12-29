# `zero-touch-qa` — The 6 Blind Spots & 5-Layer Technical Contract

## 6 Engineering Blind Spots Closed
1. **Direct method calls instead of real user events** -> **L1 Real-Event Dispatch (`hitTest` / real keyboard & pointer events).**
2. **Host OS TCC / screen-lock / focus-steal blocks** -> **L3 Isolated Headless Browser / Simulator / Headless VM.**
3. **Unmeasured layout & localization decay** -> **L1 Mathematical UI Invariants across `Viewport × Locale × Theme × Light/Dark`.**
4. **Static launch screenshots only** -> **L3 Live State-Transition Visual Atlas.**
5. **Linear happy-path tests only** -> **L2 Seeded Stateful Monkey Fuzzer (500–2000 steps + per-step oracle).**
6. **Single agent skimming 30–40 loose PNGs** -> **L4 Parallel Specialist Vision Auditors with area-averaged exact-dedup Contact Sheets.**

---

## Layer Contracts

### Layer 1 — In-Process UI / API Invariants & Real Events (0 Tokens)
Audit every visible interactive surface across `(narrow, standard, wide) × (en, localized) × (light, dark, solid/high-contrast)`:
1. Zero layout ambiguity / horizontal overflow / clipped controls (`< 12×12pt`).
2. Zero static text truncation (`en` + secondary locales like `vi`).
3. Zero unintended sibling control or icon+text overlap (`> 3×3pt`).
4. Zero dead controls / raw i18n key leaks (`menu.foo.bar`, `"Button"`).
5. WCAG AA contrast (`>= 4.5:1`) in Light & Dark modes (including translucent surfaces over dark & light backdrops).
6. Real-event dispatch (`hitTest`) & IME safety (`hasMarkedText()` / `isComposing` never broken by `Enter`/`Escape`).

### Layer 2 — Seeded Stateful Monkey Fuzzer (0 Tokens)
- Deterministic PRNG (`SplitMix64`) with env-controlled `QA_FUZZ_SEED` and `QA_FUZZ_STEPS` (`500` fast / `2000` overnight soak).
- Randomly mixes 15–25 real actions using isolated mock storage, checking a Model Oracle after every step + periodic L1 sweeps. Prints exact `seed`, `step`, and last 25 steps on failure.

### `nfr_gate` — Non-Functional Requirements Gate (0 Tokens)
- Retain-cycle / weak-ref dealloc audit (`== nil`) or bounded JS heap delta.
- 25-cycle memory slope (`phys_footprint` / RSS / Heap) + open FD/socket leak delta.
- Scale throughput & virtualization (`10k` items -> `O(1)` view instantiation, latency budget, Long Task `< 50ms` Web / Main-Thread stall `< 350ms` Desktop).
- Idle CPU spin check (`< 12%` of 1 core after closing overlays).

### Layer 3 — Isolated Live-App E2E & Visual Atlas (0 Tokens)
- Runs inside an isolated headless browser, simulator, or headless VM with zero real credentials.
- Captures live state transitions (Light ↔ Dark while open, locale switch while open, modals, popovers, empty/error/populated states).

### Layer 4 — Parallel Specialist Vision Auditors (Exact-Dedup Contact Sheets)
- `qa_runner.py --compose-sheets` writes per-run Contact Sheets under `<report_dir>/runs/<run_id>/contact-sheets/` using **exact-only deduplication** (never drops thin banners/alerts) and **area-averaging downscale** (never drops pixel columns like nearest-neighbor), tagging each tile with stable unique IDs (`T01`, `T02`, ...).
- Fan out **1 specialist subagent per `required_auditor_groups` entry**. Each writes strict JSON conforming to `schemas/bug-report.schema.json` (including exact `run_id` and `commit_sha`) to `<report_dir>/runs/<run_id>/auditors/<group_id>.json`.

### Layer 5 — Regression-First Convergence & Commit/Run-Pinned Merge Gate
- Allocate `REG-xxx` in `REGISTER.md`, write failing regression test first (`RED`), fix (`GREEN`), re-run on clean tree.
- `qa_merge_gate.py` verifies `status == "PASS"`, clean tree, exact `commit_sha`, `fast == false`, all profile layers passed, and exact 1-to-1 `run_id`/`commit_sha`-bound L4 auditor reports with 0 blocking severities.
