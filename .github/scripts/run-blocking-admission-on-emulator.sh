#!/usr/bin/env bash
# The caller owns a fresh AVD and a private, disposable capture directory.
set -euo pipefail

source "$(dirname -- "${BASH_SOURCE[0]}")/prepare-signed-pair-qualification.sh"

run_id=$(node -p 'require("node:crypto").randomUUID()')
capture="$private/blocking-admission.instrumentation"
timeout -k 3s 75s "$adb" -s "$serial" shell am instrument --user "$user" -w -r \
  -e class 'org.adaptivedpi.android.BlockingAdmissionInstrumentedTest#keepsConnectionAfterInjectedPrepareFailure' \
  -e blockingAdmissionRunId "$run_id" "$test_app/$runner" \
  2>"$private/instrumentation.stderr" | head -c 65537 >"$capture"
[[ $(wc -c <"$capture") -le 65536 ]]

result=$(python3 -B scripts/tests/t7-blocking-admission-junit.py "$run_id" "$capture" "$private/blocking-admission.xml")
[[ "$result" == COMPONENT_POLICY && -s "$private/blocking-admission.xml" ]]
check_installed "$app" "$QUALIFIED_APP_SHA256"
check_installed "$test_app" "$QUALIFIED_TEST_SHA256"
printf 'BlockingAdmission %s api=%s abi=%s\n' "$result" "$api" "$abi" >"$private/component-result"
