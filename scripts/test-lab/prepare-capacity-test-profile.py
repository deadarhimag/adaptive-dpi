"""Stage the pinned public Qwen fixture profile in a disposable AndroidTest source set."""

import argparse
from hashlib import sha256
from ipaddress import IPv4Address
from pathlib import Path
import re


SOURCE_SHA256 = "47e589a9bd7e363a563037d48c76b41f4691dcedbb5b0dce5e9b8695d1f64672"
PROFILE_SHA256 = "ac83710db159e9e2c5b80c6690ba8d55182fed7268d05d83c37c17343c065af1"
PROFILE_PATTERN = re.compile(
    rb'^\s*\["-e", "transportTarget", "([0-9.]+)", "-e", "requireTransportFixture", "true"\]\)\s*$',
    re.MULTILINE,
)


def profile_bytes(source):
    if sha256(source).hexdigest() != SOURCE_SHA256:
        raise ValueError("Qwen fixture profile source pin mismatch")
    matches = PROFILE_PATTERN.findall(source)
    if len(matches) != 1:
        raise ValueError("expected one literal transportTarget in the pinned Qwen profile")
    target = matches[0]
    if str(IPv4Address(target.decode("ascii"))).encode("ascii") != target:
        raise ValueError("Qwen fixture target must be canonical IPv4")
    profile = b"qwen-avd-capacity-v1\n" + target + b"\n"
    if sha256(profile).hexdigest() != PROFILE_SHA256:
        raise ValueError("Qwen fixture profile pin mismatch")
    return profile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("staging_checkout", type=Path, help="disposable checkout used only to build the test APK")
    args = parser.parse_args()
    root = args.staging_checkout.resolve(strict=True)
    data = profile_bytes((root / "scripts/test-lab/qwen-avd.py").read_bytes())
    output = root / "app/build/generated/capacity-test-profile/assets/qwen-avd-capacity-v1.txt"
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("xb") as asset:
        asset.write(data)
    print(f"AndroidTest-only asset: {len(data)} bytes, SHA-256 {PROFILE_SHA256}")


if __name__ == "__main__":
    main()
