#!/bin/bash
set -euo pipefail
cd -- "${1:?Укажите рабочий каталог восстановления}"
printf 'utc\tused_bytes\tavailable_bytes\tmemavailable_kib\tload1\n'
for i in {1..720}; do
  read -r used avail < <(df -B1 --output=used,avail . | tail -n 1)
  mem=$(awk '/^MemAvailable:/ {print $2}' /proc/meminfo)
  read -r load rest < /proc/loadavg
  printf '%s\t%s\t%s\t%s\t%s\n' "$(date -u +%FT%TZ)" "$used" "$avail" "$mem" "$load"
  sleep 5
done