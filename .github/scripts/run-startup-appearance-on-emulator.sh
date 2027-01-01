#!/usr/bin/env bash
# The caller owns a fresh AVD and a private, disposable capture directory.
set -euo pipefail

source "$(dirname -- "${BASH_SOURCE[0]}")/prepare-signed-pair-qualification.sh"

for direction in ltr rtl; do
  timeout 10s "$adb" -s "$serial" shell am force-stop --user "$user" "$app"
  capture="$private/appearance-$direction.instrumentation"
  timeout -k 3s 100s "$adb" -s "$serial" shell am instrument --user "$user" -w -r \
    -e class 'org.adaptivedpi.android.HostedAppearanceInstrumentedTest#observesStartupBarsAndNavigationDirection' \
    -e hostedAppearanceDirection "$direction" "$test_app/$runner" \
    2>"$private/appearance-$direction.stderr" | head -c 65537 >"$capture"
  result=$(python3 -B .github/scripts/verify-hosted-appearance-results.py "$direction" "$capture")
  [[ "$result" =~ ^[012]$ ]]
  if [[ "$direction" == ltr ]]; then
    navigation_mode=$result
  else
    [[ "$result" == "$navigation_mode" ]]
  fi
done
check_installed "$app" "$QUALIFIED_APP_SHA256"
check_installed "$test_app" "$QUALIFIED_TEST_SHA256"
printf 'StartupAppearance APP_WINDOW api=%s abi=%s nav=%s ltr=pass rtl=pass\n' \
  "$api" "$abi" "$navigation_mode" >"$private/appearance-result"
