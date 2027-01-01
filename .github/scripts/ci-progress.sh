#!/usr/bin/env bash
# Fixed diagnostic events use the console, never the output of a validator.
if [[ ! "${ADPI_CI_PROGRESS_STARTED:-}" =~ ^[0-9]{1,10}$ ]]; then
  export ADPI_CI_PROGRESS_STARTED="${EPOCHSECONDS:-$SECONDS}"
fi

ci_progress_enable_checks() {
  local checkout
  if [[ "${GITHUB_ACTIONS:-}" == true && "${GITHUB_SHA:-}" =~ ^[0-9a-f]{40}$ ]] &&
      checkout=$(git rev-parse HEAD 2>/dev/null) && [[ "$checkout" == "$GITHUB_SHA" ]]; then
    export ADPI_CI_PROGRESS_CHECKS=true
  else
    unset ADPI_CI_PROGRESS_CHECKS
  fi
}

ci_progress_write() {
  local line=$1
  if [[ "${ADPI_CI_PROGRESS_FD:-}" == 9 ]] &&
      (trap '' PIPE; printf '%s\n' "$line" >&9) 2>/dev/null; then
    return 0
  fi
  (trap '' PIPE; printf '%s\n' "$line" >&8) 8>&2 2>/dev/null || true
}

ci_progress() {
  local area=$1 event=$2 stage=$3 now="${EPOCHSECONDS:-$SECONDS}" elapsed line
  case "$area" in
    gradle|basic|scope|extended|d01|d01-runner|hosted-export|hosted-session) ;;
    *) return 0 ;;
  esac
  case "$event" in
    start|done|skip|failure|interrupted|secondary|finish-pass|finish-fail|finish-incomplete) ;;
    *) return 0 ;;
  esac
  case "$stage" in
    run|dispatch|setup|guest|input|prepare|unit-tests|lint-apk|saf-preflight|vpn-consent|fixture-setup|\
    instrumentation|capture|uid-capture|fixture-trace|verification|post-verification|resource-release|cleanup|\
    handoff|idle|stop-start|stop-start-proof|late-pair|protocol|guest-boot|guest-profile|install-app|install-tests|installed-app|installed-tests|\
    first-anr-check|second-anr-check|notification-dialog|vpn-return|engine-ready|baseline|font-preflight|compose|chooser|echo|after-echo|stop|save|cancel|process-recovery|anr-check|result) ;;
    *) return 0 ;;
  esac
  elapsed=$((10#$now - 10#$ADPI_CI_PROGRESS_STARTED))
  if (( elapsed < 0 )); then elapsed=0; fi
  printf -v line 'CI_PROGRESS area=%s event=%s stage=%s elapsed_s=%s' "$area" "$event" "$stage" "$elapsed"
  if [[ "${4:-}" =~ ^[1-9][0-9]{0,3}$ ]]; then line+=" limit_s=$4"; fi
  ci_progress_write "$line"
  if [[ "${ADPI_CI_PROGRESS_CHECKS:-false}" == true ]]; then
    case "$event:$stage" in
      start:run|start:unit-tests|start:lint-apk|start:instrumentation|start:verification|start:stop-start|start:stop-start-proof|start:guest-boot|start:install-app|start:install-tests|\
      start:notification-dialog|start:vpn-return|start:engine-ready|start:baseline|\
      start:echo|start:after-echo|start:stop|start:save|start:cancel|\
      done:unit-tests|done:lint-apk|done:instrumentation|done:verification|done:cleanup|\
      failure:*|interrupted:*|secondary:*|finish-pass:run|finish-fail:run|finish-incomplete:run)
        ci_progress_write "::notice title=CIProgress::$line"
        ;;
    esac
  fi
  return 0
}
