#!/bin/bash
set -euo pipefail
umask 077
export LC_ALL=C.UTF-8
test "$(id -u)" -eq 0
test "$(dpkg --print-architecture)" = amd64

# Каталог создаётся один раз внутри подготовленной изолированной Ubuntu.
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
pins=$(cd -- "$script_dir/../../../docs/evidence/1b-research-baseline/recovery/apt" && pwd -P)
work=${1:?Укажите новый абсолютный каталог APT в госте}
test "${work:0:1}" = /
mkdir -m 755 -- "$work"
root=$(cd -- "$work" && pwd -P)
r=$root/receipts
mkdir -p "$r" "$root/lists/partial" "$root/apt-cache/archives/partial"
chmod 755 "$root/lists" "$root/apt-cache" "$root/apt-cache/archives"
exec > >(tee "$r/apt-console.log") 2>&1

package_inventory() {
  dpkg-query -W -f '${Package}\t${Version}\t${Architecture}\n' | sort
}

compare_rows() {
  local name=$1
  LC_ALL=C sort -- "$pins/$name" > "$r/$name.expected"
  LC_ALL=C sort -- "$r/$name" > "$r/$name.observed"
  cmp -- "$r/$name.expected" "$r/$name.observed"
}

package_inventory > "$r/apt-base.tsv"
compare_rows apt-base.tsv

snapshot=20261211T000000Z
keyring=/usr/share/keyrings/ubuntu-archive-keyring.gpg
signer=F6ECB3762474EDA9D21B7022871920D1991BC93C
test -r "$keyring"
cat > "$root/ubuntu.sources" <<EOF
Types: deb
URIs: https://snapshot.ubuntu.com/ubuntu/$snapshot/
Suites: noble noble-updates noble-security
Components: main universe
Architectures: amd64
Signed-By: $keyring
EOF
aptopts=(-o "Dir::Etc::sourcelist=$root/ubuntu.sources" -o 'Dir::Etc::sourceparts=-'
  -o "Dir::State::lists=$root/lists" -o "Dir::Cache=$root/apt-cache"
  -o 'Acquire::Languages=none' -o 'Acquire::Retries=3' -o 'APT::Get::Always-Include-Phased-Updates=true')
apt-get "${aptopts[@]}" update
for suite in noble noble-updates noble-security; do
  release="$root/lists/snapshot.ubuntu.com_ubuntu_${snapshot}_dists_${suite}_InRelease"
  test -s "$release"
  gpgv --status-fd 1 --keyring "$keyring" "$release" > "$r/$suite.signature"
  grep -Fq "[GNUPG:] VALIDSIG $signer " "$r/$suite.signature"
done
(cd "$root/lists"; sha256sum --strict -c "$pins/apt-release.txt") > "$r/apt-releases-checked.txt"

packages=(ca-certificates curl git build-essential cmake ninja-build pkg-config unzip python3 python3-venv openssh-server)
apt-get "${aptopts[@]}" -s --no-remove install --no-install-recommends "${packages[@]}" > "$r/apt-plan.txt"
apt-get "${aptopts[@]}" --download-only -y install --no-install-recommends "${packages[@]}"
(cd "$root/apt-cache/archives"; sha256sum -- *.deb) > "$r/apt-downloads.sha256"
compare_rows apt-downloads.sha256
apt-get "${aptopts[@]}" --no-download --no-remove -y install --no-install-recommends "${packages[@]}"
package_inventory > "$r/apt-final.tsv"
compare_rows apt-final.tsv
dpkg --audit > "$r/dpkg-audit.txt"
test ! -s "$r/dpkg-audit.txt"
for pkg in "${packages[@]}"; do
  printf '%s ' "$pkg"
  sha256sum "/usr/share/doc/$pkg/copyright" | cut -d ' ' -f1
done > "$r/apt-license-sha256.txt"
cmp -- "$pins/apt-license-sha256.txt" "$r/apt-license-sha256.txt"
printf '%s\n' APT_SNAPSHOT_VERIFIED
