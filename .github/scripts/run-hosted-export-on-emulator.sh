#!/usr/bin/env bash
set -euo pipefail

stage_file="$3/qualification-failure-stage"
stage=unknown
trap 'status=$?; if (( status != 0 )) && [[ "$stage" != unknown ]]; then
  printf "%s\n" "$stage" >"$stage_file" || true
fi; exit "$status"' EXIT
source "$(dirname -- "${BASH_SOURCE[0]}")/prepare-signed-pair-qualification.sh"

# Only the explicitly owned throwaway AVD receives this guest setting.
timeout 10s "$adb" -s "$serial" shell settings --user "$user" put system font_scale 2.0
scale=$(timeout 10s "$adb" -s "$serial" shell settings --user "$user" get system font_scale | tr -d '\r')
[[ "$scale" == 2.0 ]]

capture="$private/export.instrumentation"
status=0
timeout -k 3s 180s "$adb" -s "$serial" shell am instrument --user "$user" -w -r \
  -e class 'org.adaptivedpi.android.HostedExportInstrumentedTest#restoresReportAtLargeFontAndExportsThroughSystemApps' \
  -e hostedExport true "$test_app/$runner" \
  2>"$private/export.stderr" | head -c 65537 >"$capture" || status=$?
verifier=.github/scripts/verify-hosted-export-results.py
if (( status != 0 )) || ! result=$(python3 -B "$verifier" "$capture"); then
  stage=$(python3 -B "$verifier" --failure-stage "$capture") || stage=unknown
  if (( status != 0 )) && [[ "$stage" == verification ]]; then stage=unknown; fi
  if (( status != 0 )); then exit "$status"; fi
  exit 1
fi
stage=verification
[[ "$result" == COMPOSE_LARGE_TEXT_CHOOSER_READ_DOWNLOADS_SAVE_CANCEL ]]

check_installed "$app" "$QUALIFIED_APP_SHA256"
check_installed "$test_app" "$QUALIFIED_TEST_SHA256"
printf 'HostedExport %s api=%s abi=%s font=%s\n' "$result" "$api" "$abi" "$scale" >"$private/qualification-result"
