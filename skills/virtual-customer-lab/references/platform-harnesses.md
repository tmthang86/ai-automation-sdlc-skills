# `virtual-customer-lab` — Multi-Platform Blind GUI Harnesses & Gotchas

## 1. Web / SaaS Applications
- **Isolation:** Production-built staging/preview URL + fresh isolated Playwright browser context per Persona (`newContext({ viewport, colorScheme, locale })`, empty cookies/storage) and isolated disposable test tenant/account.
- **Reset:** Reset tenant DB state between personas; verify zero cross-persona state leakage.
- **Observability:** Viewport/full-page PNGs + console/network error logs + post-lab Heap/CWV check.

## 2. Mobile Apps (iOS / Android / Flutter / React Native)
- **Simulator vs. Physical Device Distinction:**
  - **iOS Simulator (`xcrun simctl` + `fb-idb`):** Requires a **simulator-built Release `.app`** (x86_64/arm64-simulator slice). Reset fully between personas by uninstalling + erasing app container (`simctl privacy reset all` + uninstall/reinstall, or cloning a clean snapshot simulator).
  - **TestFlight / Signed Device `.ipa`:** Must be tested on a **physical device** (cannot install device `.ipa` on Simulator).
  - **Android Emulator (`adb`):** Install signed release `.apk`; run `adb shell pm clear <pkg>` + reset granted runtime permissions between personas.
- **Execution:** Run personas sequentially on a shared simulator/device.

## 3. Native Desktop Apps (macOS / Windows / Linux)
- **Provision Isolation FIRST:** Boot a dedicated headless VM (e.g., `lume` on Apple Silicon with `--no-display --detach --vnc enabled`, zero host credentials, intentionally **Zero-Dev-Tools / Zero-CLT** so missing-tool OS popups like `xcode-select` are caught!).
- **Real Install Inside VM:** Install into `/Applications/<App>.app` and run `lsregister -f` (never run from `/tmp`, which breaks URL schemes and OS scripting).
- **Blind Control + Local OCR:** Drive via RFB/VNC + fast local Vision OCR (`VNRecognizeTextRequest`) returning `[cx, cy]` for `click-text`.
- **Desktop Gotchas:**
  1. **Unicode / Vietnamese / CJK / Emoji:** Encode `base64` -> `pbcopy` in guest -> `Cmd+V` instead of raw X11 keysyms.
  2. **Live OS Appearance (`Light <-> Dark`) & Reduce Transparency:** Toggle live inside **System Settings -> Appearance** beside the open window (recent macOS ignores `defaults write` live broadcasts).
  3. **VNC shortcut quirks:** Confirm via Menu Bar/Toolbar if a VNC `Cmd+<key>` event doesn't fire (keep real `performKeyEquivalent` covered in `zero-touch-qa` L1).
  4. **Local Network Services:** Host lightweight local WebDAV/FTP/LAN peer daemons on the VM bridge gateway to test real LAN/NAS/QR flows without extra hardware.
