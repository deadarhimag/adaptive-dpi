#!/usr/bin/env bash
set -euo pipefail

stage_file="$3/qualification-failure-stage"
stage=unknown
source .github/scripts/ci-progress.sh
qualification_progress_area=hosted-session
progress_stage=prepare
ci_progress hosted-session start "$progress_stage" || true
trap 'status=$?; if (( status != 0 )); then
  ci_progress hosted-session failure "$progress_stage" || true
fi; if (( status != 0 )) && [[ "$stage" != unknown ]]; then
  printf "%s\n" "$stage" >"$stage_file" || true
fi; exit "$status"' EXIT
source "$(dirname -- "${BASH_SOURCE[0]}")/prepare-signed-pair-qualification.sh"
ci_progress hosted-session done "$progress_stage" || true
progress_stage=dispatch
ci_progress hosted-session start "$progress_stage" || true
python3 -B .github/scripts/run_hosted_session_export.py "$adb" "$serial" "$user" "${4:?}" "$stage_file"
ci_progress hosted-session done "$progress_stage" || true
stage=verification
progress_stage=result
ci_progress hosted-session start "$progress_stage" || true
check_installed "$app" "$QUALIFIED_APP_SHA256"
check_installed "$test_app" "$QUALIFIED_TEST_SHA256"
ci_progress hosted-session done "$progress_stage" || true
printf 'HostedSessionExport ECHO_AFTER_ECHO_STOP_IDLE_DOWNLOADS_SAVE_CANCEL api=%s abi=%s\n' \
  "$api" "$abi" >"$private/qualification-result"
