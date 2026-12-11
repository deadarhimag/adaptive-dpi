#!/bin/bash
set -euo pipefail
umask 077
export LC_ALL=C.UTF-8
root=$(cd -- "${1:?Укажите рабочий каталог восстановления}" && pwd -P)
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
pins=$(cd -- "$script_dir/../../../docs/evidence/1b-research-baseline/recovery" && pwd -P)
cd "$root"
# Свежие каталоги исключают повторное использование результатов другой попытки.
for path in receipts toolchain ghome source; do
  [[ ! -e "$path" && ! -L "$path" ]]
done
[[ -d fetch && ! -L fetch ]]
mkdir receipts toolchain ghome
exec > >(tee receipts/prebuild.log) 2>&1
git clone --config core.autocrlf=false --no-tags --single-branch --branch research/1b-reproducible-baseline https://github.com/deadarhimag/adaptive-dpi.git source
git -C source switch --detach 5869e02c821f34e63813b232760f87534c84ca5d
test "$(git -C source rev-parse HEAD)" = 5869e02c821f34e63813b232760f87534c84ca5d
test "$(git -C source rev-parse 'HEAD^{tree}')" = 961b2de9befce06925d4342942d4823effcf52d5
test ! -f source/.git/objects/info/alternates
git -C source fsck --full --strict
git -C source ls-files | wc -l > receipts/source-files.txt
(
  cd source
  sha256sum --strict -c scripts/test-lab/research-baseline.sha256
) > receipts/source-manifest.txt
printf '%s  %s\n' 3808d1d15e3ec6bd5b84057fb5d84c33d8a1536a258146bcea2e603fc726e08e fetch/OpenJDK17U-jdk_x64_linux_hotspot_17.0.20.1_1.tar.gz | sha256sum --strict -c -
tar -xf fetch/OpenJDK17U-jdk_x64_linux_hotspot_17.0.20.1_1.tar.gz -C toolchain --strip-components=1
export JAVA_HOME="$root/toolchain" GRADLE_USER_HOME="$root/ghome"
export PATH="$JAVA_HOME/bin:$PATH"
cd source
python3 -B scripts/check_test_plan.py
python3 -B -m unittest discover -s scripts/tests -p test_recovery_inputs.py -v
python3 -B scripts/prepare-hev.py
python3 -B scripts/prepare-hev.py --check
sha256sum .native/assets/native-licenses/*.txt > ../receipts/native-notices.sha256
sh gradlew --no-daemon --version
(
  cd "$GRADLE_USER_HOME/wrapper/dists"
  sha256sum --strict -c "$pins/gradle/gradle-wrapper-dist.sha256"
  test "$(find . -path '*/gradle-8.13/*' -type f | wc -l)" = "$(wc -l < "$pins/gradle/gradle-wrapper-dist.sha256")"
) > ../receipts/wrapper-before.txt
printf '%s\n' PREBUILD_PASS > ../receipts/prebuild.complete