#!/usr/bin/env bash
# This file is sourced only by the two addressed qualification wrappers.
source .github/scripts/ci-progress.sh
ci_progress_enable_checks

report_hosted_export_failure() {
  local title=$1 stage=$2
  case "$title:$stage" in
    HostedSessionExport:session-setup|HostedSessionExport:vpn-consent|HostedSessionExport:notification-dialog|\
    HostedSessionExport:vpn-return|HostedSessionExport:engine-ready|HostedSessionExport:baseline|\
    HostedSessionExport:echo|HostedSessionExport:after-echo|HostedSessionExport:stop|\
    HostedExport:compose|HostedExport:chooser|HostedExport:font-preflight|\
    HostedSessionExport:instrument-command|HostedExport:instrument-command|\
    HostedSessionExport:input|HostedSessionExport:guest|HostedSessionExport:save|HostedSessionExport:cancel|\
    HostedSessionExport:verification|HostedSessionExport:cleanup|\
    HostedExport:input|HostedExport:guest|HostedExport:save|HostedExport:cancel|\
    HostedExport:verification|HostedExport:cleanup|HostedExport:late-pair|\
    HostedExport:export-process-crashed|HostedExport:export-test-result|HostedExport:export-protocol|\
    HostedExport:saf-registration|HostedExport:saf-process|HostedExport:saf-verification|\
    HostedExport:saf-process-crashed|HostedExport:saf-test-result|HostedExport:saf-protocol) ;;
    *) stage=unknown ;;
  esac
  printf '::error title=%s::stage=%s\n' "$title" "$stage" >&2
}

hosted_export_cleanup_passed() {
  [[ -f "$1/qualification-cleanup" && ! -L "$1/qualification-cleanup" ]] &&
    cmp -s "$1/qualification-cleanup" <(printf '%s\n' 'qualification_cleanup pass')
}

hosted_export_cleanup_failed() {
  [[ -f "$1/qualification-cleanup" && ! -L "$1/qualification-cleanup" ]] &&
    cmp -s "$1/qualification-cleanup" <(printf '%s\n' 'qualification_cleanup fail')
}

hosted_export_failure_stage() {
  local dir=$1 stage
  if hosted_export_cleanup_failed "$dir"; then
    printf '%s\n' cleanup
    return
  fi
  if hosted_export_cleanup_passed "$dir" &&
      [[ -f "$dir/qualification-failure-stage" && ! -L "$dir/qualification-failure-stage" ]]; then
    for stage in guest instrument-command verification cleanup session-setup vpn-consent notification-dialog vpn-return engine-ready baseline echo after-echo stop compose chooser font-preflight save cancel late-pair \
        export-process-crashed export-test-result export-protocol \
        saf-registration saf-process saf-verification saf-process-crashed saf-test-result saf-protocol; do
      if cmp -s "$dir/qualification-failure-stage" <(printf '%s\n' "$stage"); then
        printf '%s\n' "$stage"
        return
      fi
    done
  fi
  printf '%s\n' unknown
}

remove_hosted_export_directory() {
  rm -rf -- "$1" >/dev/null 2>&1 && [[ ! -e "$1" && ! -L "$1" ]]
}

qualify_hosted_export() {
  local title=$1 result=$2 pair_label=$3 stage=
  local private area=hosted-export
  if [[ "$title" == HostedSessionExport ]]; then area=hosted-session; fi
  ci_progress "$area" start run || true
  umask 077
  ci_progress "$area" start dispatch
  private=$(mktemp -d "$RUNNER_TEMP/android-qualification-private.XXXXXXXX") || {
    local status=$?
    ci_progress "$area" failure dispatch
    ci_progress "$area" finish-fail run
    exit "$status"
  }
  ci_progress "$area" done dispatch
  trap 'remove_hosted_export_directory "$private" || true' EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  source .github/scripts/select-signed-qualification-input.sh
  ci_progress "$area" start input || true
  local selected=false
  if select_qualification_input "$private" >"$private/pair.log" 2>&1; then
    selected=true
    ci_progress "$area" done input || true
    ci_progress "$area" start guest || true
  else
    ci_progress "$area" failure input || true
  fi
  if ! $selected; then
    stage=input
  elif ! ADAPTIVE_EXPORT_QUALIFICATION_DIR="$private" ADPI_CI_PROGRESS_FD=9 \
      bash .github/scripts/test-diagnostics-on-emulator.sh --export-qualification 9>&2 >"$private/runner.log" 2>&1; then
    stage=$(hosted_export_failure_stage "$private")
  elif hosted_export_cleanup_failed "$private"; then
    stage=cleanup
  elif ! hosted_export_cleanup_passed "$private" ||
      ! cmp -s "$private/qualification-result" <(printf '%s\n' "$result"); then
    ci_progress "$area" failure result || true
    stage=unknown
  fi
  ci_progress "$area" start cleanup || true
  if remove_hosted_export_directory "$private"; then
    ci_progress "$area" done cleanup || true
    trap - EXIT INT TERM
  else
    if [[ -n "$stage" ]]; then
      ci_progress "$area" secondary cleanup
    else
      ci_progress "$area" failure cleanup
    fi
    stage=cleanup
  fi
  if [[ -n "$stage" ]]; then
    report_hosted_export_failure "$title" "$stage"
    ci_progress "$area" finish-fail run || true
    exit 1
  fi
  ci_progress "$area" finish-pass run || true
  printf '%s %s=%s checkout=%s tree=%s run=%s attempt=%s\n' \
    "$result" "$pair_label" "$qualification_pair_source" "$GITHUB_SHA" "$QUALIFIED_TREE" "$GITHUB_RUN_ID" "$GITHUB_RUN_ATTEMPT"
}
