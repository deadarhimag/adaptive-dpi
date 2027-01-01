#!/usr/bin/env bash
# Read-only check of the local runner after the Extended AVD and fixture exit.
set -euo pipefail

blocked() {
  printf '%s\n' "$1"
  exit 1
}

serial_state() {
  local seconds=$1 serial=${2:-emulator-5556} qualification_serial=${3:-} result status=0
  local -a codes
  result=$(
    if timeout "${seconds}s" "$ANDROID_HOME/platform-tools/adb" devices 2>/dev/null | python3 -c '
import re
import sys

stream = sys.stdin.buffer
limit = 65536
data = stream.read(limit + 1)
if len(data) > limit:
    while stream.read(limit):
        pass
    sys.exit(1)
data = data.replace(b"\r\n", b"\n")
if not data.endswith(b"\n") or re.search(rb"[^\x09\x0a\x20-\x7e]", data):
    sys.exit(1)
header, *rows = data.split(b"\n")
if header != b"List of devices attached":
    sys.exit(1)

states = {
    b"device", b"offline", b"unauthorized", b"authorizing", b"connecting",
    b"recovery", b"rescue", b"sideload", b"bootloader", b"host", b"detached",
}
seen = set()
qualification_serial = sys.argv[2].encode("ascii")
result = "adb-absent"
for row in rows:
    if not row.strip():
        continue
    fields = row.split()
    serial, *state = fields
    if row.startswith((b" ", b"\t")) or serial in seen:
        sys.exit(1)
    if not ((len(state) == 1 and state[0] in states) or state[:2] == [b"no", b"permissions"]):
        sys.exit(1)
    seen.add(serial)
    if serial == sys.argv[1].encode("ascii"):
        result = {b"device": "adb-serial-device", b"offline": "adb-serial-offline"}.get(state[0], "adb-serial-other")
if result == "adb-absent" and qualification_serial in seen:
    result = "adb-qualification-serial"
print(result)
' "$serial" "$qualification_serial" 2>/dev/null; then
      exit 0
    else
      codes=("${PIPESTATUS[@]}")
      if (( codes[0] != 0 )); then exit 2; fi
      exit 1
    fi
  ) || status=$?
  case "$status" in
    0) printf '%s\n' "$result" ;;
    2) printf '%s\n' adb-query; return 1 ;;
    *) printf '%s\n' adb-invalid; return 1 ;;
  esac
}

if [[ "${1:-}" == --basic-serial-state ]]; then
  [[ $# == 1 && -n "${ANDROID_HOME:-}" ]] || blocked adb-query
  serial_state 2 emulator-5554
  exit "$?"
fi

qualification_serial=
case "${1:-}" in
  '') wait_seconds=0 ;;
  --wait-for-extended-serial) wait_seconds=8 ;;
  --qualification-idle|--wait-for-qualification-idle)
    [[ $# == 1 ]] || blocked adb-invalid
    qualification_serial=emulator-5558
    wait_seconds=0
    if [[ "$1" == --wait-for-qualification-idle ]]; then wait_seconds=8; fi
    ;;
  *) blocked adb-invalid ;;
esac
[[ -n "${ANDROID_HOME:-}" ]] || blocked adb-query
deadline=$((SECONDS + wait_seconds))
adb_result=adb-absent
while :; do
  query_seconds=5
  if [[ "$adb_result" != adb-absent ]]; then
    remaining=$((deadline - SECONDS))
    (( remaining > 0 )) || blocked "$adb_result"
    if (( remaining < query_seconds )); then query_seconds=$remaining; fi
  fi
  observed=$(serial_state "$query_seconds" emulator-5556 "$qualification_serial") || {
    case "$observed" in adb-query|adb-invalid) blocked "$observed" ;; *) blocked adb-invalid ;; esac
  }
  case "$observed" in
    adb-absent)
      if [[ "$adb_result" != adb-absent ]]; then adb_result=adb-disappeared; fi
      break
      ;;
    adb-qualification-serial) adb_result=$observed ;;
    adb-serial-device|adb-serial-offline|adb-serial-other)
      [[ -z "$qualification_serial" ]] || blocked "$observed"
      adb_result=$observed
      ;;
    *) blocked adb-invalid ;;
  esac
  (( SECONDS < deadline )) || blocked "$adb_result"
  sleep 0.25 || blocked "$adb_result"
done


rules=$(timeout 5s sudo iptables -w -S OUTPUT 2>/dev/null) || blocked syn-rule
grep -Eq '^-P OUTPUT (ACCEPT|DROP)$' <<< "$rules" || blocked syn-rule
owned_rule=$(awk '/adaptive-tun-connect-ci/ { print "present" }' <<< "$rules") || blocked syn-rule
[[ -z "$owned_rule" ]] || blocked syn-rule

listeners=$(timeout 5s ss -H -ltnu 2>/dev/null) || blocked listeners
busy=$(awk '
  NF && ($1 !~ /^(tcp|udp)$/ || NF < 6) { print "unrecognized" }
  $5 ~ /:(5556|5557|5558|5559|39052|39053|39054|39055|39056|39057|39058)$/ { print "occupied" }
' <<< "$listeners") || blocked listeners
[[ -z "$busy" ]] || blocked listeners
printf '%s\n' "$adb_result"
