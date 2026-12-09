"""Run the accepted, isolated lwIP DNS profile on its authenticated source snapshot."""

import argparse
import hashlib
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import platform
import shutil
import stat
import subprocess
import sys
import uuid


COMMIT = "540bd2fece35932f17f5e36a31948cafc12e5176"
TREE = "fb3a55e561907ba6d7a4cee3abc6eb29abc1713e"
SOURCE_SHA = "6b91dca78796f12fe3feddab8f3b127e7897ba32d907a36f50c9b0bf13be67a4"
MANIFEST_SHA = "cb0ab1afb570be4903e21e8cd9b74f22422afd17e312f0eb55998ba5a57a9009"
TOOLS = ("git", "cc", "make", "ip", "unshare", "java", "javac", "adb", "go", "rustc", "cargo", "openssl", "kotlinc", "gradle")
DNS_TOOLS = ("git", "cc", "make", "ip", "unshare")
APT = ("apt-daily.service", "apt-daily-upgrade.service", "apt-daily.timer", "apt-daily-upgrade.timer")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def authenticate(root, source, manifest):
    if digest(manifest) != MANIFEST_SHA:
        raise ValueError("unexpected source manifest digest")
    document = json.loads(manifest.read_bytes())
    verifier = root / "scripts/test-lab/verify-source.py"
    record = next(item for item in document["files"] if item["path"] == "scripts/test-lab/verify-source.py")
    if verifier.is_symlink() or digest(verifier) != record["sha256"]:
        raise ValueError("source verifier differs from the accepted blob")
    spec = importlib.util.spec_from_file_location("accepted_source_verifier", verifier)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    accepted = module.authenticated(source, manifest, COMMIT, TREE, SOURCE_SHA, MANIFEST_SHA)
    receipt = module.SourceSnapshot(accepted, MANIFEST_SHA).revision(root, generated=True)
    # The archive identifies the network commit, the restored directory has no local Git identity.
    return {"archiveRevision": receipt["commit"], "actualCommit": None, "tree": receipt["tree"],
            "sourceArchiveSha256": SOURCE_SHA, "sourceManifestSha256": MANIFEST_SHA,
            "trackedFileCount": len(accepted["files"])}


def state_of_apt():
    states = {}
    if shutil.which("systemctl"):
        for unit in APT:
            call = subprocess.run(["systemctl", "show", "--property=ActiveState", "--value", unit],
                                  capture_output=True, text=True, timeout=5)
            status = call.stdout.strip()
            states[unit] = status if call.returncode == 0 and status in (
                "active", "inactive", "failed", "activating", "deactivating", "reloading") else "unverified"
    return states


def tool_versions(tools):
    versions = {}
    env = dict(os.environ, GOTOOLCHAIN="local", RUSTUP_AUTO_INSTALL="0", CARGO_NET_OFFLINE="true")
    for name in ("java", "javac", "cc", "make", "go", "rustc", "cargo", "openssl"):
        if not tools[name]:
            continue
        argument = {"java": "-version", "javac": "-version", "go": "version",
                    "openssl": "version"}.get(name, "--version")
        try:
            call = subprocess.run([name, argument], cwd=Path.home().anchor, env=env,
                                  capture_output=True, text=True, errors="replace", timeout=6)
        except (OSError, subprocess.TimeoutExpired) as error:
            versions[name] = {"status": None, "problem": type(error).__name__}
            continue
        output = (call.stdout or call.stderr).splitlines()
        versions[name] = {"status": call.returncode,
                          "versionLine": output[0][:180] if call.returncode == 0 and output else None}
    return versions


def cached_inputs():
    gradle = Path(os.environ.get("GRADLE_USER_HOME") or (Path.home() / ".gradle"))
    central = Path(os.environ.get("GRADLE_RO_DEP_CACHE") or (gradle / "caches"))
    compiler = central / "modules-2/files-2.1/org.jetbrains.kotlin/kotlin-compiler-embeddable"
    distributions = gradle / "wrapper/dists/gradle-8.13-bin"
    sdk_value = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
    sdk = Path(sdk_value) if sdk_value else None
    try:
        aioquic = importlib.metadata.version("aioquic")
    except importlib.metadata.PackageNotFoundError:
        aioquic = None
    return {"gradle813Distribution": any(distributions.glob("*/gradle-8.13/bin/gradle")),
            "kotlinCompilerJars": sorted({p.parent.parent.name for p in compiler.glob("*/*/*.jar")}),
            "androidPlatform36": bool(sdk and (sdk / "platforms/android-36/android.jar").is_file()),
            "androidBuildTools3500": bool(sdk and (sdk / "build-tools/35.0.0/aapt2").is_file()),
            "ndk282": bool(sdk and (sdk / "ndk/28.2.13676358/ndk-build").is_file()), "aioquic": aioquic}


def environment():
    tools = {name: shutil.which(name) is not None for name in TOOLS}
    supported = platform.system() == "Linux" and platform.machine() == "x86_64" and os.geteuid() != 0
    tun = Path("/dev/net/tun")
    has_tun = tun.exists() and stat.S_ISCHR(tun.stat().st_mode)
    return {"system": platform.system(), "machine": platform.machine(), "kernel": platform.release(),
            "ordinaryLinuxAmd64": supported, "tunCharacterDevice": has_tun,
            "PATH": tools, "versions": tool_versions(tools), "cachedInputs": cached_inputs(),
            "apt": state_of_apt() if supported else {},
            "envConfigured": {name: bool(os.environ.get(name)) for name in
                              ("JAVA_HOME", "ANDROID_HOME", "GRADLE_USER_HOME", "GRADLE_RO_DEP_CACHE", "ADPI_LAB_INPUTS")}}


def ready_for_dns(info):
    if not info["ordinaryLinuxAmd64"] or not info["tunCharacterDevice"]:
        return False
    if not all(info["PATH"][name] for name in DNS_TOOLS):
        return False
    return all(info["apt"].get(unit) == "inactive" for unit in APT[:2])


def save(path, data):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2)
        stream.write("\n")


def completion(result_dir, status, identity, before, after):
    released = False
    if status["cleanup"] == 0:
        owner = json.loads((result_dir / "owner-cleanup.json").read_bytes())
        released = (owner["identity"] == identity and owner["state"] == "released"
                    and (result_dir / "worker-cleanup.json").is_file())
    apt_unchanged = before["apt"] == after["apt"]
    ready_after = ready_for_dns(after)
    passed = all(code == 0 for code in status.values()) and released and ready_after and apt_unchanged
    return {"passed": passed, "cleanupVerified": status["cleanup"] == 0, "ownerReleased": released,
            "environmentReadyAfter": ready_after, "aptReadingsConsistent": apt_unchanged}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", required=True, type=Path, help="restored source directory outside Git")
    parser.add_argument("--source", required=True, type=Path, help="accepted source ZIP")
    parser.add_argument("--manifest", required=True, type=Path)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--prepare", type=Path, metavar="NEW_EVIDENCE_DIRECTORY")
    action.add_argument("--execute", type=Path, metavar="NEW_EVIDENCE_DIRECTORY")
    args = parser.parse_args()
    root = args.snapshot.resolve(strict=True)
    out = (args.prepare or args.execute).resolve()
    if out == root or out.is_relative_to(root):
        parser.error("evidence must be outside accepted source files")
    if out.exists():
        parser.error("use a new evidence directory")
    snapshot = authenticate(root, args.source, args.manifest)
    info = environment()
    out.mkdir()
    save(out / "snapshot-before.json", snapshot)
    save(out / "environment-before.json", info)
    eligible = ready_for_dns(info)
    pin_status = None
    if eligible:
        with (out / "hev-pin-check.log").open("xb") as log:
            pin_status = subprocess.run([sys.executable, "-B", "scripts/prepare-hev.py", "--check"],
                                        cwd=root, stdout=log, stderr=subprocess.STDOUT, timeout=60).returncode
        eligible = pin_status == 0
    save(out / "admission.json", {"environmentReady": eligible, "hevPinCheckExitCode": pin_status,
                                  "request": "execution" if args.execute else "inventory"})
    if args.prepare or not eligible:
        return int(not eligible)
    attempt = uuid.uuid4().hex
    identity = {"commit": None, "tree": TREE, "archiveRevision": COMMIT, "runId": attempt,
                "attempt": 1, "experimentId": "lwip-dns", "checkpointAttempt": attempt}
    save(out / "attempt.json", identity)
    command = [sys.executable, "-B", "scripts/test-lab/lwip-direct.py", "--candidate", "lwip-dns",
               "--identity", json.dumps(identity)]
    result_dir = out / "run"
    def run(flag):
        with (out / (flag[2:] + ".log")).open("xb") as log:
            return subprocess.run([*command, flag, str(result_dir)], cwd=root, stdout=log,
                                  stderr=subprocess.STDOUT).returncode

    status = {"execution": None, "cleanup": None, "replay": None}
    try:
        status["execution"] = run("--output")
        if result_dir.is_dir():
            status["cleanup"] = run("--verify-cleanup")
            if status["execution"] == status["cleanup"] == 0:
                status["replay"] = run("--verify")
    finally:
        save(out / "execution.json", status)
        save(out / "snapshot-after.json", authenticate(root, args.source, args.manifest))
        after = environment()
        save(out / "environment-after.json", after)
    result = completion(result_dir, status, identity, info, after)
    save(out / "admission-result.json", {**result, "snapshotUnchanged": True})
    return int(not result["passed"])


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        sys.exit(f"DNS profile stopped: {type(error).__name__}")
