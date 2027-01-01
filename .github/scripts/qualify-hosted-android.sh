#!/usr/bin/env bash
# Keep each addressed run's inputs and captures private until its AVD is released.
set -euo pipefail

mode=$1
case "$mode" in
  --blocking-admission)
    title=BlockingAdmission
    receipt=component-result
    ;;
  --appearance-qualification)
    title=StartupAppearance
    receipt=appearance-result
    ;;
  *) exit 2 ;;
esac
umask 077
private=$(mktemp -d "$RUNNER_TEMP/android-qualification-private.XXXXXXXX")
trap 'rm -rf -- "$private"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
fail() {
  if [[ "$mode" == --appearance-qualification ]]; then
    local stage=${1:-unknown}
    case "$stage" in
      input|guest|verification|cleanup|ltr:first-window|rtl:first-window|ltr:live-bars|rtl:live-bars|ltr:direction|rtl:direction) ;;
      *) stage=unknown ;;
    esac
    printf '::error title=StartupAppearance::stage=%s\n' "$stage" >&2
  else
    printf '::error title=%s::Addressed Android qualification was not confirmed.\n' "$title" >&2
  fi
  exit 1
}

remove_private() {
  rm -rf -- "$private" && [[ ! -e "$private" && ! -L "$private" ]]
}

source .github/scripts/select-signed-qualification-input.sh
if ! select_qualification_input "$private" >"$private/pair.log" 2>&1; then
  if [[ "$mode" == --appearance-qualification ]]; then
    remove_private || fail cleanup
  fi
  fail input
fi

status=0
ADAPTIVE_BLOCKING_RESULTS_DIR="$private" ADAPTIVE_APPEARANCE_DIR="$private" \
  bash .github/scripts/test-diagnostics-on-emulator.sh "$mode" >"$private/runner.log" 2>&1 || status=$?
cmp -s "$private/qualification-cleanup" <(printf '%s\n' 'qualification_cleanup pass') || fail cleanup

result=
failure_stage=verification
if (( status == 0 )); then
  if IFS= read -r result < "$private/$receipt" &&
      cmp -s "$private/$receipt" <(printf '%s\n' "$result"); then
    case "$mode" in
      --blocking-admission)
        [[ "$result" == 'BlockingAdmission COMPONENT_POLICY api=34 abi=x86_64' ]] || status=1
        ;;
      --appearance-qualification)
        [[ "$result" =~ ^StartupAppearance\ APP_WINDOW\ api=34\ abi=x86_64\ nav=[012]\ ltr=pass\ rtl=pass$ ]] || status=1
        ;;
    esac
  else
    status=1
  fi
elif [[ "$mode" == --appearance-qualification ]]; then
  failure_stage=unknown
  stage_file="$private/appearance-failure-stage"
  if [[ -f "$stage_file" && ! -L "$stage_file" && $(wc -c <"$stage_file") -le 32 ]] &&
      IFS= read -r candidate <"$stage_file" &&
      cmp -s "$stage_file" <(printf '%s\n' "$candidate"); then
    case "$candidate" in
      input|cleanup) ;;
      *) failure_stage=$candidate ;;
    esac
  fi
fi
remove_private || fail cleanup
trap - EXIT INT TERM
printf '%s\n' 'qualification_cleanup=pass' >> "${GITHUB_OUTPUT:?}"
(( status == 0 )) || fail "$failure_stage"
printf '%s pair=%s checkout=%s tree=%s run=%s attempt=%s\n' \
  "$result" "$qualification_pair_source" "$GITHUB_SHA" "$QUALIFIED_TREE" "$GITHUB_RUN_ID" "$GITHUB_RUN_ATTEMPT"
