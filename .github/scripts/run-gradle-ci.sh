#!/usr/bin/env bash
set -euo pipefail

args=()
if [[ "${ADAPTIVE_CI_GRADLE_OFFLINE:-false}" == true ]]; then args+=(--offline); fi
source .github/scripts/ci-progress.sh
ci_progress_enable_checks
ci_progress gradle start run
trusted_gradle_checkout=false
gradle_receipts=()
gradle_terminal=false
finish_gradle_progress() {
  local status=$? receipt cleanup_failed=false
  for receipt in "${gradle_receipts[@]}"; do
    rm -f -- "$receipt" >/dev/null 2>&1 || cleanup_failed=true
  done
  if "$cleanup_failed"; then ci_progress gradle secondary cleanup; fi
  if "$gradle_terminal"; then
    if (( status == 0 )); then
      ci_progress gradle finish-pass run
    else
      ci_progress gradle finish-fail run
    fi
  fi
  return "$status"
}
trap finish_gradle_progress EXIT
if [[ "${GITHUB_ACTIONS:-}" == true && "${GITHUB_SHA:-}" =~ ^[0-9a-f]{40}$ ]] &&
    checkout=$(git rev-parse HEAD 2>/dev/null) && [[ "$checkout" == "$GITHUB_SHA" ]]; then
  trusted_gradle_checkout=true
fi
prepare_gradle_operation() {
  local receipt
  export ADPI_GRADLE_CI_INVOCATION="$1"
  unset ADPI_GRADLE_CI_RECEIPT
  gradle_receipt=
  gradle_args=("${args[@]}" --init-script .github/scripts/gradle-ci-task-result.groovy)
  if "$trusted_gradle_checkout" && [[ -n "${RUNNER_TEMP:-}" ]] &&
      receipt=$(mktemp "$RUNNER_TEMP/gradle-ci-task.XXXXXXXX" 2>/dev/null); then
    gradle_receipts+=("$receipt")
    gradle_receipt="$receipt"
    export ADPI_GRADLE_CI_RECEIPT="$receipt"
  fi
}
report_gradle_operation() {
  local status=$1 stage=unknown candidate
  local -a stages
  "$trusted_gradle_checkout" || return 0
  case "$ADPI_GRADLE_CI_INVOCATION" in
    unit-tests) stages=(test-engine test-app test-vpn test-designsystem) ;;
    lint-apk) stages=(native-debug-arm64-v8a native-debug-x86_64
                     native-release-arm64-v8a native-release-x86_64
                     lint-debug lint-release apk-debug apk-release apk-android-test) ;;
  esac
  if (( status == 1 )) && [[ -f "$gradle_receipt" && ! -L "$gradle_receipt" ]]; then
    for candidate in "${stages[@]}"; do
      if cmp -s -- "$gradle_receipt" <(printf '%s:%s\n' "$ADPI_GRADLE_CI_INVOCATION" "$candidate"); then
        stage=$candidate
        break
      fi
    done
  fi
  printf '::error title=GradleBuild::stage=%s\n' "$stage" >&2 || true
}
ci_progress gradle start unit-tests
prepare_gradle_operation unit-tests
./gradlew --no-daemon --no-configuration-cache "${gradle_args[@]}" testDebugUnitTest :engine:test || {
  status=$?
  printf '%s\n' 'Gradle CI failure phase=unit-tests' >&2 || true
  report_gradle_operation "$status"
  ci_progress gradle failure unit-tests
  gradle_terminal=true
  exit "$status"
}
ci_progress gradle done unit-tests
ci_progress gradle start lint-apk
prepare_gradle_operation lint-apk
./gradlew --no-daemon --no-configuration-cache "${gradle_args[@]}" :app:assembleDebug :app:lintDebug :app:lintRelease :app:assembleDebugAndroidTest :app:assembleRelease || {
  status=$?
  printf '%s\n' 'Gradle CI failure phase=lint-apk' >&2 || true
  report_gradle_operation "$status"
  ci_progress gradle failure lint-apk
  gradle_terminal=true
  exit "$status"
}
ci_progress gradle done lint-apk
gradle_terminal=true
