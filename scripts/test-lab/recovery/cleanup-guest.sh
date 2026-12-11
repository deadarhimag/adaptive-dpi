#!/bin/bash
set -euo pipefail
umask 077
root=$(cd -- "${1:?Укажите рабочий каталог восстановления}" && pwd -P)
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
cd "$root"
grep -qx OFFLINE_EVIDENCE_COMPLETE receipts/gradle-offline.evidence.complete
[[ -d receipts && -d fetch && ! -L fetch ]]
df -B1 --output=size,used,avail,target "$root" > receipts/df-cleanup-before.txt
files=(OpenJDK17U-jdk_x64_linux_hotspot_17.0.20.1_1.tar.gz platform-36_r02.zip
  build-tools_r35_linux.zip commandlinetools-linux-15859902_latest.zip android-ndk-r28c-linux.zip)
# Проверяем все пять копий до первого удаления.
for file in "${files[@]}"; do
  [[ -f "fetch/$file" && ! -L "fetch/$file" ]]
done
test "$(find fetch -mindepth 1 -maxdepth 1 | wc -l)" -eq "${#files[@]}"
python3 -B "$script_dir/../verify-recovery-inputs.py" --guest-archives fetch > receipts/cleanup-inputs.json
: > receipts/cleanup-copies.tsv
for file in "${files[@]}"; do
  path="fetch/$file"
  [[ -f "$path" && ! -L "$path" ]]
  printf '%s\t%s\n' "$file" "$(stat -c %s "$path")" >> receipts/cleanup-copies.tsv
  rm -- "$path"
done
test -z "$(find fetch -mindepth 1 -maxdepth 1 -print -quit)"
rmdir fetch
sync -f "$root"
df -B1 --output=size,used,avail,target "$root" > receipts/df-cleanup-after.txt
printf '%s\n' GUEST_DERIVED_COPIES_REMOVED