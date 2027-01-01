#!/usr/bin/env bash
# Read the published input when available. Otherwise admit only a private,
# signed staging pair after the preceding runner and cleanup steps released it.
select_qualification_input() {
  local private=$1 receipt status adb_state handoff keystore key_directory
  qualification_pair_source=published-identity
  if [[ -n "${QUALIFIED_DEBUG_DIR:-}" ]]; then return 0; fi

  receipt="$RUNNER_TEMP/tun-ci/release.txt"
  [[ -f "$receipt" && ! -L "$receipt" ]] || return 1
  IFS= read -r status < "$receipt" || return 1
  case "${BASIC_OUTCOME:-}" in
    failure)
      [[ "$status" =~ ^test_status\ [1-9][0-9]{0,2}$ ]] || return 1
      ;;
    success)
      [[ "$status" == 'test_status 0' &&
         "${EXTENDED_OUTCOME:-}" == failure && "${D01_OUTCOME:-}" == success &&
         "${HANDOFF_CLEANUP_OUTCOME:-}" == success && "${KEYSTORE_CLEANUP_OUTCOME:-}" == success &&
         "${APK_OUTCOME:-}" == skipped ]] || return 1
      handoff=${D01_HANDOFF:-}
      keystore=${ANDROID_CI_DEBUG_KEYSTORE_PATH:-}
      key_directory=${keystore%/*}
      [[ "$handoff" == "$RUNNER_TEMP"/d01-handoff.???????? &&
         ! -e "$handoff" && ! -L "$handoff" &&
         "$keystore" == "$RUNNER_TEMP"/adaptive-ci-signing.??????/debug.jks &&
         ! -e "$keystore" && ! -L "$keystore" &&
         ! -e "$key_directory" && ! -L "$key_directory" ]] || return 1
      bash .github/scripts/check-d01-runner-idle.sh >/dev/null || return 1
      ;;
    *) return 1 ;;
  esac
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
