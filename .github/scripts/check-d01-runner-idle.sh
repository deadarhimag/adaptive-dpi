#!/usr/bin/env bash
# Read-only check of the local runner after the Extended AVD and fixture exit.
set -euo pipefail

blocked() {
  printf '%s\n' "$1"
  exit 1
}

devices=$(timeout 5s "${ANDROID_HOME:?}/platform-tools/adb" devices 2>/dev/null) || blocked adb-serial
grep -Fxq 'List of devices attached' <<< "$devices" || blocked adb-serial
device=$(awk '$1 == "emulator-5556" { print $1 }' <<< "$devices") || blocked adb-serial
[[ -z "$device" ]] || blocked adb-serial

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
