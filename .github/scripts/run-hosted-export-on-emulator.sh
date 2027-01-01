#!/usr/bin/env bash
set -euo pipefail

source "$(dirname -- "${BASH_SOURCE[0]}")/prepare-signed-pair-qualification.sh"

# Only the explicitly owned throwaway AVD receives this guest setting.
timeout 10s "$adb" -s "$serial" shell settings --user "$user" put system font_scale 2.0
scale=$(timeout 10s "$adb" -s "$serial" shell settings --user "$user" get system font_scale | tr -d '\r')
[[ "$scale" == 2.0 ]]

capture="$private/export.instrumentation"
timeout -k 3s 180s "$adb" -s "$serial" shell am instrument --user "$user" -w -r \
  -e class 'org.adaptivedpi.android.HostedExportInstrumentedTest#restoresReportAtLargeFontAndExportsThroughSystemApps' \
  -e hostedExport true "$test_app/$runner" \
  2>"$private/export.stderr" | head -c 65537 >"$capture"
result=$(python3 -B .github/scripts/verify-hosted-export-results.py "$capture")
[[ "$result" == COMPOSE_LARGE_TEXT_CHOOSER_READ_DOWNLOADS_SAVE_CANCEL ]]

check_installed "$app" "$QUALIFIED_APP_SHA256"
check_installed "$test_app" "$QUALIFIED_TEST_SHA256"
printf 'HostedExport %s api=%s abi=%s font=%s\n' "$result" "$api" "$abi" "$scale" >"$private/qualification-result"
