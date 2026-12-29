#!/usr/bin/env bash
set -euo pipefail

# Stage-and-replace sync of canonical shared Python modules into every self-contained
# skill folder so both `./install.sh` and standalone `npx skills add` work identically.
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

sync_one() {
  local src="$1"
  local dst="$2"
  local tmp="${dst}.sync.$$.tmp"
  mkdir -p "$(dirname "$dst")"
  cp "$src" "$tmp"
  chmod +x "$tmp"
  cmp -s "$src" "$tmp"
  mv -f "$tmp" "$dst"
}

sync_one "${ROOT}/shared/contact_sheet.py" "${ROOT}/skills/zero-touch-qa/scripts/contact_sheet.py"
sync_one "${ROOT}/shared/contact_sheet.py" "${ROOT}/skills/product-discovery-loop/scripts/contact_sheet.py"
sync_one "${ROOT}/shared/contact_sheet.py" "${ROOT}/skills/virtual-customer-lab/scripts/contact_sheet.py"
sync_one "${ROOT}/shared/run_envelope.py" "${ROOT}/skills/zero-touch-qa/scripts/run_envelope.py"
sync_one "${ROOT}/shared/run_envelope.py" "${ROOT}/skills/product-discovery-loop/scripts/run_envelope.py"
sync_one "${ROOT}/shared/run_envelope.py" "${ROOT}/skills/virtual-customer-lab/scripts/run_envelope.py"

echo "Synced shared modules cleanly into all skill folders."
