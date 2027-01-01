#!/usr/bin/env bash
# Read the published input when available. Otherwise admit only a private,
# signed staging pair after the Basic runner confirmed its own cleanup.
select_qualification_input() {
  local private=$1 receipt status adb_state
  qualification_pair_source=published-identity
  if [[ -n "${QUALIFIED_DEBUG_DIR:-}" ]]; then return 0; fi

  [[ "${BASIC_OUTCOME:-}" == failure ]] || return 1
  receipt="$RUNNER_TEMP/tun-ci/release.txt"
  [[ -f "$receipt" && ! -L "$receipt" ]] || return 1
  IFS= read -r status < "$receipt" || return 1
  [[ "$status" =~ ^test_status\ [1-9][0-9]{0,2}$ ]] || return 1
  cmp -s "$receipt" <(printf '%s\n' "$status" 'FIXTURE_RELEASE closed' 'avd absent' 'cleanup_status 0') || return 1
  adb_state=$(bash .github/scripts/check-d01-runner-idle.sh --basic-serial-state) || return 1
  [[ "$adb_state" == adb-absent ]] || return 1

  qualification_pair_source=private-identity
  export QUALIFIED_DEBUG_DIR="$private/pair"
  ANDROID_TEST_RESULTS_JSON= EXTENDED_ANDROID_TEST_RESULTS_JSON= \
    bash .github/scripts/verify-debug-apk.sh \
      app/build/outputs/apk/debug/app-debug.apk \
      app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk \
      "$ANDROID_HOME/build-tools/35.0.0" "$GITHUB_SHA" "$GITHUB_RUN_NUMBER.$GITHUB_RUN_ATTEMPT" \
      "$QUALIFIED_DEBUG_DIR" --qualification-input
}
