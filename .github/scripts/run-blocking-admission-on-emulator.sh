#!/usr/bin/env bash
# The caller owns a fresh AVD and a private, disposable capture directory.
set -euo pipefail

adb=$1
serial=$2
private=$3
package_dir="${QUALIFIED_DEBUG_DIR:?}"
app=org.adaptivedpi.android
test_app=org.adaptivedpi.android.test
runner=androidx.test.runner.AndroidJUnitRunner
app_apk="$package_dir/app-debug.apk"
test_apk="$package_dir/app-debug-androidTest.apk"

[[ "$serial" == emulator-5558 ]]
[[ "$(git rev-parse HEAD)" == "$GITHUB_SHA" ]]
[[ "$(git rev-parse 'HEAD^{tree}')" == "$QUALIFIED_TREE" ]]
[[ "$(node -p 'process.versions.node.split(".")[0]')" == 24 ]]

node - "$package_dir/build-info.json" <<'JS'
const {readFileSync} = require('node:fs');
const info = JSON.parse(readFileSync(process.argv[2], 'utf8'));
const env = process.env;
if (info.commit !== env.GITHUB_SHA ||
    info.build !== [env.GITHUB_RUN_NUMBER, env.GITHUB_RUN_ATTEMPT].join('.') ||
    !/^[a-f0-9]{64}$/.test(info.certificateSha256) ||
    info.app.package !== 'org.adaptivedpi.android' ||
    info.test.package !== 'org.adaptivedpi.android.test' ||
    info.test.targetPackage !== info.app.package ||
    info.test.runner !== 'androidx.test.runner.AndroidJUnitRunner' ||
    info.app.sha256 !== env.QUALIFIED_APP_SHA256 ||
    info.test.sha256 !== env.QUALIFIED_TEST_SHA256) {
  process.exitCode = 1;
}
JS

check_file() {
  local observed
  [[ "$2" =~ ^[0-9a-f]{64}$ && -f "$1" && ! -L "$1" ]]
  observed=$(sha256sum -- "$1")
  [[ "${observed%% *}" == "$2" ]]
}

check_installed() {
  local path observed
  path=$(timeout 10s "$adb" -s "$serial" shell pm path --user "$user" "$1" | tr -d '\r')
  [[ "$path" =~ ^package:(/data/app/[A-Za-z0-9_~./=+-]+/base\.apk)$ ]]
  path=${BASH_REMATCH[1]}
  observed=$(timeout 30s "$adb" -s "$serial" shell sha256sum "$path" | tr -d '\r')
  [[ "$observed" == "$2  $path" ]]
}

check_file "$app_apk" "$QUALIFIED_APP_SHA256"
check_file "$test_apk" "$QUALIFIED_TEST_SHA256"
api=$(timeout 10s "$adb" -s "$serial" shell getprop ro.build.version.sdk | tr -d '\r')
abi=$(timeout 10s "$adb" -s "$serial" shell getprop ro.product.cpu.abi | tr -d '\r')
user=$(timeout 10s "$adb" -s "$serial" shell am get-current-user | tr -d '\r')
[[ "$api" == 34 && "$abi" == x86_64 && "$user" =~ ^[0-9]+$ ]]

timeout -k 3s 90s "$adb" -s "$serial" install -r --user "$user" "$app_apk"
timeout -k 3s 90s "$adb" -s "$serial" install -r --user "$user" "$test_apk"
check_installed "$app" "$QUALIFIED_APP_SHA256"
check_installed "$test_app" "$QUALIFIED_TEST_SHA256"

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
