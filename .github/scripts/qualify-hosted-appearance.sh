#!/usr/bin/env bash
# Keep all captures on this runner. Emit the scoped result after cleanup.
set -euo pipefail

title=StartupAppearance
umask 077
private=$(mktemp -d "$RUNNER_TEMP/qualification-private.XXXXXXXX")
trap 'rm -rf -- "$private"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
fail() {
  printf '::error title=%s::Addressed Android qualification was not confirmed.\n' "$title" >&2
  exit 1
}
ADAPTIVE_APPEARANCE_DIR="$private" \
  bash .github/scripts/test-diagnostics-on-emulator.sh --appearance-qualification >"$private/runner.log" 2>&1 || fail
IFS= read -r result < "$private/appearance-result" || fail
[[ "$result" =~ ^StartupAppearance\ APP_WINDOW\ api=34\ abi=x86_64\ nav=[012]\ ltr=pass\ rtl=pass$ ]] || fail
cmp -s "$private/appearance-result" <(printf '%s\n' "$result") || fail
rm -rf -- "$private"
trap - EXIT INT TERM
printf '%s checkout=%s tree=%s run=%s attempt=%s\n' \
  "$result" "$GITHUB_SHA" "$QUALIFIED_TREE" "$GITHUB_RUN_ID" "$GITHUB_RUN_ATTEMPT"
