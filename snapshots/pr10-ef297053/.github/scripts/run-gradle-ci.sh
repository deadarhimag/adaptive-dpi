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
method_phase_log=

method_phase_record() {
  [[ -n "$method_phase_log" ]] || return 0
  { printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$@"; } 2>/dev/null >>"$method_phase_log" || true
}

prepare_method_evidence() {
  local name="${ADPI_CI_JVM_ATTEMPT_NAME:-}" experiment="${ADPI_CI_JVM_EXPERIMENT:-}" root
  "$trusted_gradle_checkout" || return 0
  [[ -n "${RUNNER_TEMP:-}" && "$name" =~ ^adpi-jvm-methods-[a-z0-9_]+$ ]] || return 0
  root="$RUNNER_TEMP/$name"
  [[ "$experiment" =~ ^[a-f0-9]{32}$ && -d "$root" && ! -L "$root" &&
    -d "$root/method-events" && ! -L "$root/method-events" &&
    -f "$root/phases.tsv" && ! -L "$root/phases.tsv" ]] || return 0
  method_phase_log="$root/phases.tsv"
  export ADPI_JVM_METHOD_EVENTS_DIR="$root/method-events"
  export ADPI_JVM_EXPERIMENT_ID="$experiment"
}

summary_write() {
  [[ -n "${GITHUB_STEP_SUMMARY:-}" ]] || return 0
  { printf "$@"; } 2>/dev/null >>"$GITHUB_STEP_SUMMARY" || true
}
summary_start() {
  local phase=$1 stamp
  TZ=UTC0 printf -v stamp '%(%Y-%m-%dT%H:%M:%SZ)T' -1
  method_phase_record "$phase" start "$stamp" - - -
  summary_write -- '- `%s` start UTC `%s` · terminal unconfirmed\n' "$phase" "$stamp"
}
summary_finish() {
  local phase=$1 started=$2 outcome=$3 stamp
  TZ=UTC0 printf -v stamp '%(%Y-%m-%dT%H:%M:%SZ)T' -1
  method_phase_record "$phase" terminal "$stamp" "$((SECONDS - started))" "$outcome" -
  summary_write -- '- `%s` terminal UTC `%s` · actual elapsed `%ss` · `%s`\n' \
    "$phase" "$stamp" "$((SECONDS - started))" "$outcome"
}
summary_write '### Gradle\n\nNo per-phase time limit is set by this wrapper.\n\n'
finish_gradle_progress() {
  local status=$? receipt cleanup_failed=false cleanup_started=$SECONDS
  summary_start cleanup
  for receipt in "${gradle_receipts[@]}"; do
    rm -f -- "$receipt" >/dev/null 2>&1 || cleanup_failed=true
  done
  if "$cleanup_failed"; then
    ci_progress gradle secondary cleanup
    summary_finish cleanup "$cleanup_started" secondary-failure
  else
    summary_finish cleanup "$cleanup_started" done
  fi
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
  case "$ADPI_GRADLE_CI_INVOCATION" in
    unit-tests) stages=(test-engine test-app test-vpn test-designsystem) ;;
    lint-apk) stages=(native-debug-arm64-v8a native-debug-x86_64
                     native-release-arm64-v8a native-release-x86_64
                     lint-debug lint-release apk-debug apk-release apk-android-test) ;;
  esac
  if "$trusted_gradle_checkout" && (( status == 1 )) && [[ -f "$gradle_receipt" && ! -L "$gradle_receipt" ]]; then
    for candidate in "${stages[@]}"; do
      if cmp -s -- "$gradle_receipt" <(printf '%s:%s\n' "$ADPI_GRADLE_CI_INVOCATION" "$candidate"); then
        stage=$candidate
        break
      fi
    done
  fi
  local stamp
  TZ=UTC0 printf -v stamp '%(%Y-%m-%dT%H:%M:%SZ)T' -1
  method_phase_record "$ADPI_GRADLE_CI_INVOCATION" first-failure "$stamp" - "$status" "$stage"
  summary_write -- '- First failure · invocation `%s` · exit `%s` · task attribution `%s`\n'     "$ADPI_GRADLE_CI_INVOCATION" "$status" "$stage"
  if "$trusted_gradle_checkout"; then
    printf '::error title=GradleBuild::stage=%s\n' "$stage" >&2 || true
  fi
}
unset ADPI_JVM_METHOD_EVENTS_DIR ADPI_JVM_EXPERIMENT_ID
prepare_method_evidence
ci_progress gradle start unit-tests
prepare_gradle_operation unit-tests
gradle_started=$SECONDS
summary_start unit-tests
./gradlew --no-daemon --no-configuration-cache "${gradle_args[@]}" testDebugUnitTest :engine:test || {
  status=$?
  printf '%s\n' 'Gradle CI failure phase=unit-tests' >&2 || true
  report_gradle_operation "$status"
  summary_finish unit-tests "$gradle_started" "exit-$status"
  ci_progress gradle failure unit-tests
  gradle_terminal=true
  exit "$status"
}
summary_finish unit-tests "$gradle_started" exit-0
ci_progress gradle done unit-tests
unset ADPI_JVM_METHOD_EVENTS_DIR ADPI_JVM_EXPERIMENT_ID
ci_progress gradle start lint-apk
prepare_gradle_operation lint-apk
gradle_started=$SECONDS
summary_start lint-apk
./gradlew --no-daemon --no-configuration-cache "${gradle_args[@]}" :app:assembleDebug :app:lintDebug :app:lintRelease :app:assembleDebugAndroidTest :app:assembleRelease || {
  status=$?
  printf '%s\n' 'Gradle CI failure phase=lint-apk' >&2 || true
  report_gradle_operation "$status"
  summary_finish lint-apk "$gradle_started" "exit-$status"
  ci_progress gradle failure lint-apk
  gradle_terminal=true
  exit "$status"
}
summary_finish lint-apk "$gradle_started" exit-0
ci_progress gradle done lint-apk
gradle_terminal=true
