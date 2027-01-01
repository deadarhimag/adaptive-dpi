#!/usr/bin/env bash
set -euo pipefail

stage_file="$3/qualification-failure-stage"
stage=unknown
source .github/scripts/ci-progress.sh
qualification_progress_area=hosted-export
progress_stage=prepare
ci_progress hosted-export start "$progress_stage" || true
trap 'status=$?; if (( status != 0 )); then
  ci_progress hosted-export failure "$progress_stage" || true
fi; if (( status != 0 )) && [[ "$stage" != unknown ]]; then
  printf "%s\n" "$stage" >"$stage_file" || true
fi; exit "$status"' EXIT
source "$(dirname -- "${BASH_SOURCE[0]}")/prepare-signed-pair-qualification.sh"
ci_progress hosted-export done "$progress_stage" || true

# Only the explicitly owned throwaway AVD receives this guest setting.
progress_stage=font-preflight
ci_progress hosted-export start "$progress_stage" || true
stage=font-preflight
timeout 10s "$adb" -s "$serial" shell settings --user "$user" put system font_scale 2.0
scale=$(timeout 10s "$adb" -s "$serial" shell settings --user "$user" get system font_scale | tr -d '\r')
[[ "$scale" == 2.0 ]]
ci_progress hosted-export done "$progress_stage" || true
stage=unknown

capture="$private/export.instrumentation"
capture_fresh=false
if [[ ! -e "$capture" && ! -L "$capture" ]]; then capture_fresh=true; fi
progress_stage=instrumentation
ci_progress hosted-export start "$progress_stage" 180 || true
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
if (( status == 0 )); then
  ci_progress hosted-export done "$progress_stage" || true
  progress_stage=verification
  ci_progress hosted-export start "$progress_stage" || true
fi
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
ci_progress hosted-export done "$progress_stage" || true

# The ordinary target-APK instrumentation has finished. The second runner
# lives under the test UID so that the original MainActivity can actually die.
stage=saf-registration
progress_stage=saf-registration
ci_progress hosted-export start "$progress_stage" || true
[[ "$user" == 0 ]]
observer=org.adaptivedpi.android.HostedSafObserverRunner
registration="$private/saf-process.registration"
timeout 10s "$adb" -s "$serial" shell pm list instrumentation | head -c 65537 >"$registration"
python3 -B "$verifier" --saf-registration "$registration"
ci_progress hosted-export done "$progress_stage" || true
stage=saf-process
progress_stage=saf-process
ci_progress hosted-export start "$progress_stage" || true
timeout 10s "$adb" -s "$serial" shell am force-stop --user "$user" "$app"
saf_capture="$private/saf-process.instrumentation"
timeout -k 3s 150s "$adb" -s "$serial" shell am instrument --user "$user" -w -r \
  -e class 'org.adaptivedpi.android.HostedSafProcessInstrumentedTest#returnsFromOpenTransportPickerAfterProcessDeath' \
  "$test_app/$observer" 2>"$private/saf-process.stderr" | head -c 65537 >"$saf_capture"
ci_progress hosted-export done "$progress_stage" || true
stage=saf-verification
progress_stage=saf-verification
ci_progress hosted-export start "$progress_stage" || true
saf_status=0
saf_result=$(python3 -B "$verifier" --saf-process "$saf_capture") || saf_status=$?
if (( saf_status != 0 )) || [[ "$saf_result" != RETURNED_TO_NEW_PROCESS_OLD_SNAPSHOT_UNAVAILABLE_FRESH_SAVE ]]; then
  if (( saf_status == 1 )); then
    stage=$(python3 -B "$verifier" --saf-diagnosis "$saf_capture") || stage=saf-verification
  fi
  if (( saf_status == 0 )); then saf_status=1; fi
  exit "$saf_status"
fi
ci_progress hosted-export done "$progress_stage" || true

stage=late-pair
progress_stage=result
ci_progress hosted-export start "$progress_stage" || true
check_installed "$app" "$QUALIFIED_APP_SHA256"
check_installed "$test_app" "$QUALIFIED_TEST_SHA256"
ci_progress hosted-export done "$progress_stage" || true
printf 'HostedExport %s api=%s abi=%s font=%s saf-process=pass\n' "$result" "$api" "$abi" "$scale" >"$private/qualification-result"
