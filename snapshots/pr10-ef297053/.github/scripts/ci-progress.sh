#!/usr/bin/env bash
# Fixed diagnostic events use the console, never the output of a validator.
if [[ ! "${ADPI_CI_PROGRESS_STARTED:-}" =~ ^[0-9]{1,10}$ ]]; then
  export ADPI_CI_PROGRESS_STARTED="${EPOCHSECONDS:-$SECONDS}"
fi

ci_progress_enable_checks() {
  local checkout
  unset ADPI_CI_PROGRESS_NOTICE_STORE
  if [[ "${GITHUB_ACTIONS:-}" == true && "${GITHUB_SHA:-}" =~ ^[0-9a-f]{40}$ ]] &&
      checkout=$(git rev-parse HEAD 2>/dev/null) && [[ "$checkout" == "$GITHUB_SHA" ]]; then
    export ADPI_CI_PROGRESS_CHECKS=true
    if [[ "${GITHUB_RUN_ID:-}" =~ ^[0-9]+$ && "${GITHUB_RUN_ATTEMPT:-}" =~ ^[0-9]+$ &&
          "${GITHUB_JOB:-}" =~ ^[A-Za-z0-9_-]+$ && -d "${RUNNER_TEMP:-}" && ! -L "$RUNNER_TEMP" ]]; then
      export ADPI_CI_PROGRESS_NOTICE_STORE="$RUNNER_TEMP/adpi-progress-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT-$GITHUB_JOB-$GITHUB_SHA"
    fi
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

# Per-area budgets preserve capacity for late stages and for non-progress annotations.
# The shared store makes a budget independent of subprocesses or repeated boundaries.
ci_progress_claim_notice() (
  local area=$1 event=$2 stage=$3 quota=1 slot bucket directory="${ADPI_CI_PROGRESS_NOTICE_STORE:-}"
  case "$area:$event:$stage" in
    host:start:plan|host:start:registered-tests|gradle:start:unit-tests|gradle:start:lint-apk|\
    hosted-export:start:instrumentation|hosted-export:start:saf-process)
      bucket=start quota=2 ;;
    basic:start:instrumentation|scope:start:instrumentation|extended:start:instrumentation|\
    d01:start:stop-start|hosted-session:start:echo)
      bucket=start ;;
    host:detail:*|scope:detail:*)
      bucket=detail ;;
    host:secondary:worker-cleanup|basic:secondary:resource-release|scope:secondary:cleanup|\
    scope:secondary:resource-release|hosted-export:secondary:*|hosted-session:secondary:*)
      bucket=secondary ;;
    d01-runner:failure:*)
      area=d01 bucket=outcome ;;
    host:failure:*|gradle:failure:*|basic:failure:*|scope:failure:*|\
    extended:failure:*|extended:interrupted:*|extended:secondary:cleanup|\
    d01:failure:*|d01:finish-pass:run|d01:finish-fail:run|\
    hosted-export:failure:*|hosted-session:failure:*)
      bucket=outcome ;;
    *) return 1 ;;
  esac
  [[ -n "$directory" ]] || return 1
  umask 077
  mkdir -- "$directory" 2>/dev/null || [[ -d "$directory" && ! -L "$directory" ]] || return 1
  for ((slot=1; slot<=quota; slot++)); do
    if mkdir -- "$directory/$area-$bucket-$slot" 2>/dev/null; then return 0; fi
  done
  return 1
)

ci_progress() {
  local area=$1 event=$2 stage=$3 now="${EPOCHSECONDS:-$SECONDS}" elapsed line
  case "$area" in
    host|gradle|basic|scope|extended|d01|d01-runner|hosted-export|hosted-session) ;;
    *) return 0 ;;
  esac
  case "$event" in
    start|done|skip|failure|interrupted|detail|secondary|finish-pass|finish-fail|finish-incomplete) ;;
    *) return 0 ;;
  esac
  case "$stage" in
    run|dispatch|setup|guest|input|prepare|unit-tests|lint-apk|saf-preflight|vpn-consent|fixture-setup|\
    instrumentation|capture|uid-capture|fixture-trace|verification|post-verification|resource-release|cleanup|\
    handoff|idle|stop-start|stop-start-proof|saf-registration|saf-process|saf-verification|late-pair|protocol|guest-boot|guest-profile|install-app|install-tests|installed-app|installed-tests|\
    plan|registered-tests|test-failure|test-error|tests-incomplete|result-missing|worker|worker-cleanup|interrupted|\
    protocol|protocol-incomplete|fixture-evidence|uid-evidence|test-result|junit-xml|io|\
    first-anr-check|second-anr-check|notification-dialog|vpn-return|engine-ready|baseline|font-preflight|compose|chooser|echo|after-echo|stop|save|cancel|process-recovery|anr-check|result) ;;
    *) return 0 ;;
  esac
  elapsed=$((10#$now - 10#$ADPI_CI_PROGRESS_STARTED))
  if (( elapsed < 0 )); then elapsed=0; fi
  printf -v line 'CI_PROGRESS area=%s event=%s stage=%s elapsed_s=%s' "$area" "$event" "$stage" "$elapsed"
  if [[ "$area:$event" == host:detail && "$stage" =~ ^test-(failure|error)$ &&
        "${4:-}" =~ ^H(0[1-9]|[1-9][0-9]+)$ ]]; then
    line+=" case=$4"
  elif [[ "$area:$event:$stage" =~ ^scope:detail:(fixture-evidence|uid-evidence)$ &&
          "${4:-}" =~ ^(passed|failed|incomplete)$ ]]; then
    line+=" test_outcome=$4"
  elif [[ "${4:-}" =~ ^[1-9][0-9]{0,3}$ ]]; then
    line+=" limit_s=$4"
  fi
  ci_progress_write "$line"
  if [[ "${ADPI_CI_PROGRESS_CHECKS:-false}" == true ]] && ci_progress_claim_notice "$area" "$event" "$stage"; then
    ci_progress_write "::notice title=CIProgress::$line"
  fi
  return 0
}

ci_progress_run_host_stage() {
  local stage=$1 status
  shift
  ci_progress host start "$stage"
  if "$@"; then
    ci_progress host done "$stage"
  else
    status=$?
    ci_progress host failure "$stage"
    ci_progress host finish-fail run
    return "$status"
  fi
}
