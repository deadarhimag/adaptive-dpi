#!/bin/bash
set -euo pipefail
umask 077
export LC_ALL=C.UTF-8
root=$(cd -- "${1:?Укажите рабочий каталог восстановления}" && pwd -P)
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
pins=$(cd -- "$script_dir/../../../docs/evidence/1b-research-baseline/recovery" && pwd -P)
cd "$root"
for path in sdk online; do
  [[ ! -e "$path" && ! -L "$path" ]]
done
[[ -d receipts && -d fetch && -d toolchain && -d ghome ]]
mkdir sdk online
exec > >(tee receipts/gradle-online.log) 2>&1
expected=5869e02c821f34e63813b232760f87534c84ca5d
test "$(git -C source rev-parse HEAD)" = "$expected"
test -z "$(git -C source status --porcelain)"
test ! -e ghome/caches/modules-2/files-2.1
test -s receipts/wrapper-before.txt
test -s receipts/source-manifest.txt
grep -qx PREBUILD_PASS receipts/prebuild.complete
python3 -B "$script_dir/../verify-recovery-inputs.py" --guest-archives fetch > receipts/installer-hashes.json
export JAVA_HOME="$root/toolchain" ANDROID_HOME="$root/sdk" GRADLE_USER_HOME="$root/ghome"
export PATH="$JAVA_HOME/bin:$PATH"
mkdir -p sdk/platforms sdk/ndk sdk/build-tools sdk/cmdline-tools
unzip -q fetch/platform-36_r02.zip -d sdk/platforms
test -d sdk/platforms/android-36
unzip -q fetch/android-ndk-r28c-linux.zip -d sdk/ndk
mv sdk/ndk/android-ndk-r28c sdk/ndk/28.2.13676358
unzip -q fetch/build-tools_r35_linux.zip -d sdk/build-tools
if test -d sdk/build-tools/android-15; then mv sdk/build-tools/android-15 sdk/build-tools/35.0.0; fi
if test -d sdk/build-tools/android-15.0.0; then mv sdk/build-tools/android-15.0.0 sdk/build-tools/35.0.0; fi
unzip -q fetch/commandlinetools-linux-15859902_latest.zip -d online
mv online/cmdline-tools sdk/cmdline-tools/22.0
{
  cat /etc/os-release
  java -version
  python3 --version
  git --version
  cc --version
  cmake --version
  ninja --version
  for f in sdk/platforms/android-36/source.properties sdk/ndk/28.2.13676358/source.properties     sdk/build-tools/35.0.0/source.properties sdk/cmdline-tools/22.0/source.properties; do
      test -s "$f"
      grep -E '^Pkg\.(Desc|Revision)|^AndroidVersion\.ApiLevel' "$f"
  done
  sdk/build-tools/35.0.0/aapt2 version
  sdk/ndk/28.2.13676358/toolchains/llvm/prebuilt/linux-x86_64/bin/clang --version
} > receipts/toolchain.txt 2>&1
find toolchain/legal sdk -type f \( -name LICENSE -o -name NOTICE -o -name LICENSE.txt -o -name NOTICE.txt \) -print0 |
    sort -z | xargs -0 sha256sum > receipts/installer-notices.sha256
df -B1 --output=size,used,avail,target "$root" > receipts/df-toolchain.txt
cd source
python3 -B scripts/prepare-hev.py --check
sha256sum .native/assets/native-licenses/*.txt > ../receipts/native-notices.sha256
PYTHONUTF8=1 python3 -B scripts/check_test_plan.py > ../receipts/plan-linux.txt
PYTHONUTF8=1 python3 -B -m unittest discover -s scripts/tests -p test_recovery_inputs.py -v > ../receipts/recovery-verifier-linux.txt 2>&1
[[ ! -e gradle/verification-metadata.xml && ! -L gradle/verification-metadata.xml ]]
cp -- "$pins/gradle/verification-metadata.xml" gradle/verification-metadata.xml
sh gradlew --no-daemon --no-configuration-cache --no-build-cache --max-workers=2 -Pandroid.builder.sdkDownload=false \
  --dependency-verification strict :app:testDebugUnitTest :engine:test :vpn:testDebugUnitTest \
  :app:assembleDebug :app:assembleDebugAndroidTest :app:assembleRelease :app:lintDebug :app:lintRelease
cmp -- "$pins/gradle/verification-metadata.xml" gradle/verification-metadata.xml
cp gradle/verification-metadata.xml ../receipts/
df -B1 --output=size,used,avail,target "$root" > ../receipts/df-online.txt
(
  cd "$GRADLE_USER_HOME/caches/modules-2/files-2.1"
  test -z "$(find . ! -type f ! -type d -print -quit)"
  find . -type f -print0 | sort -z | xargs -0 sha256sum
) > ../receipts/gradle-resolved.sha256
# Сверяется весь набор, включая POM, отсутствующие в XML.
cmp -- "$pins/gradle/gradle-resolved.sha256" ../receipts/gradle-resolved.sha256
find . -path '*/build/test-results/*/TEST-*.xml' | wc -l > ../receipts/online-jvm-xml-count.txt
printf '%s\n' ONLINE_READY > ../receipts/gradle-online.complete