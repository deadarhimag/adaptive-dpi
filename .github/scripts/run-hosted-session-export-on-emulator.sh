#!/usr/bin/env bash
set -euo pipefail

source "$(dirname -- "${BASH_SOURCE[0]}")/prepare-signed-pair-qualification.sh"
python3 -B .github/scripts/run_hosted_session_export.py "$adb" "$serial" "$user" "${4:?}"
check_installed "$app" "$QUALIFIED_APP_SHA256"
check_installed "$test_app" "$QUALIFIED_TEST_SHA256"
printf 'HostedSessionExport ECHO_AFTER_ECHO_STOP_IDLE_DOWNLOADS_SAVE_CANCEL api=%s abi=%s\n' \
  "$api" "$abi" >"$private/qualification-result"
