"""Build both pinned HEV variants with the same Android NDK and inspect the output ELF files."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tomllib


ROOT = Path(__file__).resolve().parents[2]
ABI_MACHINES = {"arm64-v8a": 183, "x86_64": 62}
VARIANTS = {
    "upstream": (".native/hev/Android.mk", "hev-socks5-tunnel"),
    "adapted": ("vpn/src/main/hev/Android.mk", "adaptive-hev"),
}


def elf_identity(path, machine):
    with path.open("rb") as stream:
        header = stream.read(20)
        if (len(header) != 20 or header[:7] != b"\x7fELF\x02\x01\x01"
                or struct.unpack_from("<HH", header, 16) != (3, machine)):
            raise ValueError("unexpected shared ELF type or machine")
        stream.seek(0)
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return {"bytes": path.stat().st_size, "sha256": digest, "elfMachine": machine}


def build(sdk, output):
    build_file = (ROOT / "vpn/build.gradle.kts").read_text(encoding="utf-8")
    version, = re.findall(r'ndkVersion = "([^"]+)"', build_file)
    android_api = int(tomllib.loads((ROOT / "gradle/libs.versions.toml").read_text(encoding="utf-8"))
                      ["versions"]["android-min"])
    ndk = sdk / "ndk" / version
    launcher = ndk / ("ndk-build.cmd" if os.name == "nt" else "ndk-build")
    actual, = re.findall(r"^Pkg\.Revision\s*=\s*(\S+)", (ndk / "source.properties").read_text(encoding="utf-8"), re.M)
    if actual != version:
        raise ValueError("Android NDK revision differs from project pin")
    output.mkdir()
    with (output / "prepare-hev.log").open("xb") as log:
        subprocess.run([sys.executable, "-B", "scripts/prepare-hev.py", "--check"], cwd=ROOT, check=True,
                       timeout=30, stdout=log, stderr=subprocess.STDOUT)
    commit = subprocess.check_output(["git", "-C", str(ROOT / ".native/hev"), "rev-parse", "HEAD"],
                                     text=True, timeout=10).strip()
    result = {"ndk": version, "androidApi": android_api, "hev": commit, "variants": {}}
    for name, (makefile, module) in VARIANTS.items():
        root = output / name
        with (output / f"{name}.log").open("xb") as log:
            subprocess.run([str(launcher), "-j2", "NDK_PROJECT_PATH=null", f"APP_BUILD_SCRIPT={ROOT / makefile}",
                            f"APP_MODULES={module}", f"APP_PLATFORM=android-{android_api}", "APP_ABI=" + " ".join(ABI_MACHINES),
                            f"NDK_OUT={root / 'obj'}", f"NDK_LIBS_OUT={root / 'lib'}"], cwd=ROOT, check=True,
                           timeout=240, stdout=log, stderr=subprocess.STDOUT)
        result["variants"][name] = {
            abi: elf_identity(root / "lib" / abi / f"lib{module}.so", machine)
            for abi, machine in ABI_MACHINES.items()
        }
    (output / "build.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(build(args.sdk.resolve(), args.output.resolve()), indent=2))


if __name__ == "__main__":
    main()
