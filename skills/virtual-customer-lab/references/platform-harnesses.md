# `virtual-customer-lab` — Multi-Platform Blind Harnesses & Observation Envelope (v2.2)

To save 70–80% tokens **without turning Personas into scripted E2E tests**, every platform harness emits the same compact **Observation Envelope** during Phase A exploration and delegates visual diff / Contact Sheet work to the built-in 0-token Python scripts (`lab_preflight.py check-step` and `contact_sheet.py`).

---

## 0. Universal State-Compressed Observation Envelope (All Platforms)
After each Persona action (or micro-batch of `<= 3` actions), the harness returns compact JSON (`~300–450` tokens) instead of attaching a raw full-res PNG on every turn:

```json
{
  "step": 4,
  "surface": "Window / Route / Screen / Working Dir",
  "modals_or_alerts": [],
  "interactive_elements": [
    { "id": "E1", "role": "button", "label": "Export", "bbox": [420, 88, 92, 32] }
  ],
  "visual_sensor": {
    "diff_pct": 14.2,
    "max_row_diff_pct": 28.0,
    "no_visual_change": false,
    "blank_screen": false,
    "anomalies": []
  },
  "screenshot_path": "evidence/P1-step-04.png",
  "batch_aborted_reason": null
}
```

**Four Hard Rules (Protect True Blindness):**
1. **First-Impression Image:** Attach raw/1280px PNG on **Step 0** (initial launch) so visual trust is judged immediately.
2. **Dead-Click Sensor (`check-step`):** Run `lab_preflight.py check-step --prev <prev.png> --curr <curr.png> --expect-change` after active clicks/submits. NEVER silently deduplicate a `NO_VISUAL_CHANGE` frame — report it immediately so dead controls are caught!
3. **Abort-on-Surprise:** Inside a `<= 3`-action micro-batch, abort immediately if `modals_or_alerts` becomes non-empty, active window/route changes unexpectedly, or `visual_sensor.anomalies` fires.
4. **Contact Sheets + Raw Zoom:** Compose a `4–6` tile Contact Sheet (`cols=2|3`, `tile_width=640`) via `contact_sheet.py compose` every 4–6 steps; ALWAYS call `zoom(step_id)` on the raw full-res PNG before recording any `P0`/`P1` finding or Phase B fix verification.

---

## 1. Web / SaaS / Electron / Tauri Applications
- **Isolation:** Production-built staging/preview URL (or packaged app binary) + fresh isolated Playwright/WebDriver context per Persona (`viewport`, `colorScheme`, `locale`, empty cookies/storage) and disposable test tenant/account.
- **Observation Source:** Accessibility/ARIA snapshot (pruned to `<= 150` visible interactive nodes) + silent PNG captures + console/HTTP 4xx–5xx counters (keep low-level CSS lint out of Persona Phase A prompt; record for Step 3 health audit).
- **Reset:** Reset tenant DB/storage cleanly between personas; verify zero cross-persona state leakage.

## 2. Mobile Apps (iOS / Android / Flutter / React Native)
- **Simulator vs. Physical Device Distinction:**
  - **iOS Simulator (`xcrun simctl` + `idb`):** Requires a **simulator-built Release `.app`** (matching host arch slice). Reset fully between personas (`simctl privacy reset all` + uninstall/reinstall or clean simulator clone).
  - **Signed Device `.ipa` / TestFlight:** Must run on a **physical device**.
  - **Android Emulator / Device (`adb`):** Install signed release `.apk`/`.aab`; run `adb shell pm clear <pkg>` + revoke/reset runtime permissions between personas.
- **Observation Source:** `idb ui describe-all` (iOS) or `uiautomator dump` (Android) pruned to visible interactive controls + silent `simctl io screenshot` / `adb exec-out screencap -p`.
- **Execution:** Run personas sequentially on a shared simulator/device.

## 3. Native Desktop Apps (macOS / Windows / Linux)
- **Provision Isolation FIRST:** Boot a clean isolated headless VM or clean container/session with **zero host credentials** and **zero dev tools** (e.g., macOS VM without Xcode CLT so missing-tool OS popups like `xcode-select` are authentically caught).
- **Real Install Inside Isolated Environment:** Install into the real OS location (`/Applications/<App>.app` + `lsregister -f` on macOS; MSI/MSIX/AppImage/deb install on Windows/Linux).
- **Observation Source:** OS Accessibility tree (`AXUIElement` on macOS, UI Automation on Windows, AT-SPI on Linux) or local OCR (`VNRecognizeTextRequest` / Tesseract) returning `[text, cx, cy]` + VNC/RFB/headless display PNGs.
- **Desktop Gotchas:**
  1. **Unicode / Vietnamese / CJK / Emoji:** Use clipboard paste (`base64` -> OS clipboard -> `Cmd/Ctrl+V`) instead of raw X11 keysyms.
  2. **Live OS Appearance (`Light <-> Dark`) & Reduce Transparency:** Toggle live via OS Appearance settings beside the open window so real theme broadcast events fire.
  3. **Remote Input Quirks:** Confirm via Menu Bar/Toolbar if a VNC shortcut event fails to fire (keep native key-dispatch invariants covered in `zero-touch-qa` L1).
  4. **Local Network Services:** Host lightweight local WebDAV/FTP/LAN peer mock daemons on the VM bridge gateway for real network/sync flows without extra hardware.

## 4. CLI / TUI / Developer Tool / API SDK (Headless — 0 Vision Tokens!)
- **Isolation:** Fresh disposable container/temp `$HOME` with zero host dotfiles, zero personal tokens, and the real packaged release artifact (wheel, npm tarball, Homebrew bottle, compiled Go/Rust binary, or container image).
- **Observation Source:** Sandboxed PTY / terminal capture (stdout, stderr, exit code, elapsed latency, ANSI-stripped screen buffer for TUIs) — **0 vision tokens needed** unless testing rendered docs/web dashboard.
- **What Blind Personas Audit:** First-run install & `--help` clarity, sensible defaults, actionable error messages on invalid input/auth/offline network, non-zero exit codes, machine-readable output (`--json`), Unicode/spaces-in-paths safety, destructive confirmation guards, and docs/pricing clarity.
- **Screenshot Proof Note:** For pure headless CLI/SDK runs with no GUI surface, capture a rendered terminal transcript artifact (`.txt` or rendered `.png` log snapshot) and reference it in `screenshot` so `customer_lab_gate.py --require-screenshot-files` still enforces verifiable on-disk evidence for every `P0`/`P1` and verified fix!
