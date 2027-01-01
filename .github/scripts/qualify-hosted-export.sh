#!/usr/bin/env bash
# Keep the raw Android report private inside this one runner.
set -euo pipefail

umask 077
private=$(mktemp -d "$RUNNER_TEMP/android-qualification-private.XXXXXXXX")
trap 'rm -rf -- "$private"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
source .github/scripts/select-signed-qualification-input.sh
if ! select_qualification_input "$private" >"$private/pair.log" 2>&1; then
  echo '::error title=HostedExport::The signed pair or preceding Basic cleanup was not verified.' >&2
  exit 1
fi
result='HostedExport COMPOSE_LARGE_TEXT_CHOOSER_READ_DOWNLOADS_SAVE_CANCEL api=34 abi=x86_64 font=2.0'
if ! ADAPTIVE_EXPORT_QUALIFICATION_DIR="$private" \
    bash .github/scripts/test-diagnostics-on-emulator.sh --export-qualification >"$private/runner.log" 2>&1 ||
   ! cmp -s "$private/qualification-result" <(printf '%s\n' "$result"); then
  echo '::error title=HostedExport::Addressed Android export qualification was not confirmed.' >&2
  exit 1
fi
rm -rf -- "$private"
trap - EXIT INT TERM
printf '%s pair=%s checkout=%s tree=%s run=%s attempt=%s\n' \
  "$result" "$qualification_pair_source" "$GITHUB_SHA" "$QUALIFIED_TREE" "$GITHUB_RUN_ID" "$GITHUB_RUN_ATTEMPT"
