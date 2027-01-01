#!/usr/bin/env bash
set -euo pipefail

stage_file="$3/qualification-failure-stage"
stage=unknown
trap 'status=$?; if (( status != 0 )) && [[ "$stage" != unknown ]]; then
  printf "%s\n" "$stage" >"$stage_file" || true
fi; exit "$status"' EXIT
source "$(dirname -- "${BASH_SOURCE[0]}")/prepare-signed-pair-qualification.sh"

# Only the explicitly owned throwaway AVD receives this guest setting.
stage=font-preflight
timeout 10s "$adb" -s "$serial" shell settings --user "$user" put system font_scale 2.0
scale=$(timeout 10s "$adb" -s "$serial" shell settings --user "$user" get system font_scale | tr -d '\r')
[[ "$scale" == 2.0 ]]
stage=unknown

capture="$private/export.instrumentation"
capture_fresh=false
if [[ ! -e "$capture" && ! -L "$capture" ]]; then capture_fresh=true; fi
pipeline_status=(0 0)
timeout -k 3s 180s "$adb" -s "$serial" shell am instrument --user "$user" -w -r \
  -e class 'org.adaptivedpi.android.HostedExportInstrumentedTest#restoresReportAtLargeFontAndExportsThroughSystemApps' \
  -e hostedExport true "$test_app/$runner" \
  2>"$private/export.stderr" | head -c 65537 >"$capture" || pipeline_status=("${PIPESTATUS[@]}")
command_status=${pipeline_status[0]}
capture_status=${pipeline_status[1]}
status=$capture_status
if (( status == 0 )); then status=$command_status; fi
verifier=.github/scripts/verify-hosted-export-results.py
if (( status != 0 )) || ! result=$(python3 -B "$verifier" "$capture"); then
  if (( capture_status == 0 )); then
    capture_args=()
    if $capture_fresh && [[ -f "$capture" && ! -L "$capture" ]]; then capture_args=(--capture-to-eof); fi
    stage=$(python3 -B "$verifier" --failure-stage --command-status "$command_status" "${capture_args[@]}" "$capture") || stage=unknown
  fi
  if (( status != 0 )); then exit "$status"; fi
  exit 1
fi
stage=verification
[[ "$result" == COMPOSE_LARGE_TEXT_CHOOSER_READ_DOWNLOADS_SAVE_CANCEL ]]

check_installed "$app" "$QUALIFIED_APP_SHA256"
check_installed "$test_app" "$QUALIFIED_TEST_SHA256"
printf 'HostedExport %s api=%s abi=%s font=%s\n' "$result" "$api" "$abi" "$scale" >"$private/qualification-result"
