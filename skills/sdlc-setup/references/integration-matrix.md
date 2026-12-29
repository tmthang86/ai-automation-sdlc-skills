# Framework Integration Matrix (Shared Contracts, Zero Duplication)

When multiple frameworks from `ai-automation-sdlc-skills` are enabled in one repository, connect them through shared contracts recorded in `.sdlc/config.json`:

## 1. Shared Contracts & Handoff Registry

| Shared File / Contract | Produced By | Consumed By | Purpose |
| :--- | :--- | :--- | :--- |
| `.sdlc/config.json` | `sdlc-setup` (`wire_agents_md.py`) | All 4 frameworks | Records enabled frameworks and project config locations (`register`, `qa_manifest`, `discovery_config`, `customer_lab_dir`, preserving custom paths) |
| `AGENTS.md` + `CLAUDE.md` symlink | `sdlc-setup` (`wire_agents_md.py --symlink-mode always`) | Regular sessions (all 4 harnesses) | Compact (`< 1.8 KB`) Role-Guarded routing block + Hard Safety Floor (exact uppercase; fail-closed on wrong-case names) |
| `.agents/hooks.json` / `.claude/settings.json` (optional) | `zero-touch-qa` bootstrap (`sdlc-setup` opt-in) | Antigravity / Claude Code | Local PreToolUse `qa_merge_gate.py` guard matching detected host harnesses |
| `REGISTER.md` | `lean-sdlc` bootstrap | `lean-sdlc`, `zero-touch-qa` | Allocates monotonic `ADR-xxxx`, `MIG-xxxx`, and `REG-xxx` IDs (prevents parallel worktree collisions) |
| `qa-engine.json` | `zero-touch-qa` bootstrap | `zero-touch-qa`, `lean-sdlc`, `product-discovery-loop` | Trusted executable QA manifest (v2.2) with named profiles (`starter/fast/merge/release`) |
| `.discovery/PRODUCT_CONTEXT.md` & `decisions.md` | `product-discovery-loop` or `virtual-customer-lab` | Both Discovery & Customer Lab | Single North Star, pricing/positioning, Non-Goals, and Owner Taste Memory |
| GitHub Labels (`discovery:proposed`, `discovery:bug`, `discovery:uiux`, `discovery:perf`, `discovery:enhancement`, `discovery:approved`, `discovery:deferred`, `discovery:rejected`) | Created once during bootstrap (when `gh` auth + GitHub remote exist) | `product-discovery-loop`, `virtual-customer-lab`, `lean-sdlc` | Clean boundary between read-only proposals and owner-approved code work |
| Provenance & Run Identity Fields | `qa_runner.py` (full `run_envelope.py`), `gate_common.py` (`make_run_id`/`atomic_write_json` + `head_sha`), `lab_preflight.py` & `customer_lab_gate.py` (`run_envelope.py` + `run_mode`/`phase_a_locks`) | Merge/launch/triage gates | Consistent provenance identifiers across frameworks: `run_id`, `commit_sha`/`head_sha` (QA, Discovery & Lab), `tree_clean_start/end` (QA), `artifact_sha256` + `run_mode` (Customer Lab), and `status` |

## 2. Recommended Combinations by Project Stage

| Stage / Type | Enabled Frameworks | Rationale |
| :--- | :--- | :--- |
| **Early MVP / Library** | `lean-sdlc` | Spec-First + Fresh Cross-Model Review without heavy E2E/lab setup yet |
| **Active Web / Mobile / Desktop App** | `lean-sdlc` + `zero-touch-qa` + `product-discovery-loop` | High delivery velocity + deterministic L1/L2/NFR gates + low-token continuous UX/bug discovery |
| **Pre-Launch / Commercial Product** | **All 4** (`+ virtual-customer-lab`) | Adds low-token Layer-0 preflight + code-locked 2-phase blind buying-persona audits (`full` / `delta`) on real release artifacts |
| **Backend / API / CLI / SDK (no GUI)** | `lean-sdlc` + `zero-touch-qa` (L1/L2/NFR) + optional `product-discovery-loop` (diff/log/API) + optional headless `virtual-customer-lab` | Skips visual Contact Sheets; supports headless PTY/terminal blind developer-experience audits |

## 3. Strict Read-Only vs. Code-Writing Role Boundary
- **`product-discovery-loop`** and **`virtual-customer-lab`** NEVER modify product code or merge PRs.
- **`lean-sdlc`** and **`zero-touch-qa` (`converge` mode)** write code in isolated branches/worktrees with tests and commit-pinned gates.
- Any subagent spawned with a specific role brief (reviewer, specialist auditor, blind customer persona) obeys the **Role Guard** and follows ONLY its assigned brief.
