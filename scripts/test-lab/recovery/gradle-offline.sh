#!/bin/bash
set -euo pipefail
umask 077
export LC_ALL=C.UTF-8
root=$(cd -- "${1:?Укажите рабочий каталог восстановления}" && pwd -P)
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
pins=$(cd -- "$script_dir/../../../docs/evidence/1b-research-baseline/recovery" && pwd -P)
cd "$root"
grep -qx ONLINE_READY receipts/gradle-online.complete
cmp -- "$pins/gradle/verification-metadata.xml" receipts/verification-metadata.xml
cmp -- "$pins/gradle/gradle-resolved.sha256" receipts/gradle-resolved.sha256
for clean in offline-source offline-gradle wrapper-cache \
    receipts/gradle-offline.log receipts/gradle-offline.evidence.complete; do
  [[ ! -e "$clean" && ! -L "$clean" ]]
done
exec > >(tee receipts/gradle-offline.log) 2>&1
git clone --no-local --no-tags source offline-source
test "$(git -C offline-source rev-parse HEAD)" = 5869e02c821f34e63813b232760f87534c84ca5d
test ! -f offline-source/.git/objects/info/alternates
cp -a source/.native offline-source/.native
cp receipts/verification-metadata.xml offline-source/gradle/
mkdir offline-gradle wrapper-cache
cp -a ghome/wrapper offline-gradle/
test ! -e offline-gradle/caches
(
  cd offline-gradle/wrapper/dists
  find . -path '*/gradle-8.13/*' -type f -print0 | sort -z | xargs -0r sha256sum
) > receipts/gradle-wrapper-dist.sha256
cmp -- "$pins/gradle/gradle-wrapper-dist.sha256" receipts/gradle-wrapper-dist.sha256
cp -a ghome/caches/modules-2 wrapper-cache/
find wrapper-cache/modules-2 -type f \( -name '*.lock' -o -name gc.properties \) -delete
chmod -R a-w wrapper-cache
(
  cd wrapper-cache/modules-2/files-2.1
  test -z "$(find . ! -type f ! -type d -print -quit)"
  find . -type f -print0 | sort -z | xargs -0r sha256sum
) > receipts/gradle-offline-inputs-before.txt
cmp -- "$pins/gradle/gradle-resolved.sha256" receipts/gradle-offline-inputs-before.txt
printf 'waiting for hypervisor cable disconnect\n'
interfaces=(/sys/class/net/en*)
test "${#interfaces[@]}" = 1
carrier="${interfaces[0]}/carrier"
test -f "$carrier"
for i in {1..120}; do
  if test "$(cat "$carrier")" = 0; then break; fi
  sleep 1
done
cat "$carrier" > receipts/offline-carrier-before.txt
grep -qx 0 receipts/offline-carrier-before.txt
(
  while :; do
    date -u +%FT%TZ
    if ! grep -qx 0 "$carrier"; then
      printf '%s\n' CARRIER_PRESENT
      exit 1
    fi
    sleep 1
  done
) > receipts/offline-carrier-monitor.txt &
watcher=$!
trap 'kill "$watcher" 2>/dev/null || true' EXIT
date -u +%FT%TZ > receipts/offline-start.txt
export JAVA_HOME="$root/toolchain" ANDROID_HOME="$root/sdk"
export GRADLE_USER_HOME="$root/offline-gradle" GRADLE_RO_DEP_CACHE="$root/wrapper-cache"
export PATH="$JAVA_HOME/bin:$PATH"
cd offline-source
test -z "$(find . -type d -name build -not -path './.native/*' -print -quit)"
python3 -B scripts/prepare-hev.py --offline
python3 -B scripts/prepare-hev.py --check
if sh gradlew --offline --dependency-verification strict --no-daemon --no-configuration-cache --no-build-cache --max-workers=2 \
  -Pandroid.builder.sdkDownload=false :app:testDebugUnitTest :engine:test :vpn:testDebugUnitTest \
  :app:assembleDebug :app:assembleDebugAndroidTest :app:assembleRelease :app:lintDebug :app:lintRelease; then result=0; else result=$?; fi
printf '%s\n' "$result" > ../receipts/gradle-offline.exit
cat "$carrier" > ../receipts/offline-carrier-after.txt
grep -qx 0 ../receipts/offline-carrier-after.txt
if grep -qx CARRIER_PRESENT ../receipts/offline-carrier-monitor.txt; then exit 31; fi
date -u +%FT%TZ > ../receipts/offline-finish.txt
(
  cd "$GRADLE_RO_DEP_CACHE/modules-2/files-2.1"
  test -z "$(find . ! -type f ! -type d -print -quit)"
  find . -type f -print0 | sort -z | xargs -0r sha256sum
) > ../receipts/gradle-offline-inputs-after.txt
cmp -- "$pins/gradle/gradle-resolved.sha256" ../receipts/gradle-offline-inputs-after.txt
df -B1 --output=size,used,avail,target "$root" > ../receipts/df-offline.txt
find app/build/outputs/apk -type f -name '*.apk' -print0 | sort -z | xargs -0r sha256sum > ../receipts/offline-apk.sha256
python3 -B - <<'PY'
from pathlib import Path
import shutil
import xml.etree.ElementTree as ET
import json

root = Path.cwd()
receipts = root.parent / "receipts"
total = dict(tests=0, failures=0, errors=0, skipped=0)
all_suites = []
for module in ("app", "engine", "vpn"):
    reports = sorted((root / module / "build/test-results").glob("*/TEST-*.xml"))
    for report in reports:
        suite = ET.parse(report).getroot()
        stats = {key: int(suite.get(key, 0)) for key in total}
        for key, value in stats.items():
            total[key] += value
        exported = receipts / "offline-jvm" / module / report.name
        exported.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(report, exported)
        all_suites.append(dict(module=module, file=report.name, **stats))
(receipts / "offline-jvm.json").write_text(json.dumps(dict(**total, suites=all_suites), indent=2) + "\n")
PY
printf 'OFFLINE_EXIT=%s\n' "$result"
test "$result" = 0
test "$(wc -l < ../receipts/offline-apk.sha256)" -eq 3
test -f app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk
test -f app/build/outputs/apk/debug/app-debug.apk
test -f app/build/outputs/apk/release/app-release-unsigned.apk
python3 -B - "$pins/guest-status.json" <<'PY'
from pathlib import Path
import json
import sys

accepted = json.loads(Path(sys.argv[1]).read_bytes())["offlineJvm"]
observed = json.loads(Path("../receipts/offline-jvm.json").read_bytes())
if observed != accepted:
    raise SystemExit("JVM suite identities or outcomes differ from the accepted run")
PY
grep -qx 0 ../receipts/offline-carrier-after.txt
if grep -qx CARRIER_PRESENT ../receipts/offline-carrier-monitor.txt; then exit 31; fi
(
  cd "$GRADLE_USER_HOME/wrapper/dists"
  find . -path '*/gradle-8.13/*' -type f -print0 | sort -z | xargs -0r sha256sum
) > ../receipts/gradle-wrapper-dist-after.txt
cmp -- "$pins/gradle/gradle-wrapper-dist.sha256" ../receipts/gradle-wrapper-dist-after.txt
cmp -- "$pins/gradle/verification-metadata.xml" gradle/verification-metadata.xml
for variant in debug release; do
  report="app/build/reports/lint-results-$variant.xml"
  python3 -B -c 'import sys, xml.etree.ElementTree as ET; root=ET.parse(sys.argv[1]).getroot(); assert root.tag=="issues" and not any(i.get("severity") in {"Error", "Fatal"} for i in root.findall("issue"))' "$report"
  cp -- "$report" ../receipts/
done
test -s ../receipts/offline-carrier-monitor.txt
kill -0 "$watcher"
if grep -qx CARRIER_PRESENT ../receipts/offline-carrier-monitor.txt; then exit 31; fi
printf '%s\n' OFFLINE_EVIDENCE_COMPLETE > ../receipts/gradle-offline.evidence.complete