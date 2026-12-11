"""Verify the locally supplied installer files pinned by recovery-profile.json."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from evidence_export import json_object

PROFILE = Path(__file__).with_name("recovery-profile.json")
EXTENSIONS = {
    "ubuntuInstaller": ".iso",
    "observedWindowsHypervisor": ".exe",
    "temurinJdk": ".tar.gz",
    "androidCommandLineTools": ".zip",
    "androidPlatform": ".zip",
    "androidBuildTools": ".zip",
    "androidNdk": ".zip",
}


def identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def verify(profile, directory, *, guest_archives=False):
    inputs = profile["publisherInputs"]
    if type(profile["schemaVersion"]) is not int or profile["schemaVersion"] != 1:
        raise ValueError("unexpected recovery profile version")
    if not isinstance(inputs, dict) or set(inputs) != set(EXTENSIONS):
        raise ValueError("unexpected recovery profile")
    results = {}
    names = set()
    for role, pin in sorted(inputs.items()):
        if not isinstance(pin, dict):
            raise ValueError("invalid installer descriptor")
        name, expected = pin["name"], pin["sha256"]
        size = pin.get("bytes")
        extension = EXTENSIONS[role]
        if (not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", name)
                or not name.endswith(extension) or name.casefold() in names
                or not isinstance(expected, str) or not re.fullmatch(r"[a-f0-9]{64}", expected)
                or ("bytes" in pin and (type(size) is not int or size <= 0))):
            raise ValueError("invalid or duplicate installer pin")
        names.add(name.casefold())
        if guest_archives and role in {"ubuntuInstaller", "observedWindowsHypervisor"}:
            continue
        published = pin.get("publishedChecksum")
        if guest_archives and ("publishedChecksum" in pin or "publishedChecksumType" in pin):
            if (pin.get("publishedChecksumType") != "sha1" or not isinstance(published, str)
                    or not re.fullmatch(r"[a-f0-9]{40}", published)):
                raise ValueError("invalid guest publisher checksum")
        result = results[role] = {"name": name, "expectedSha256": expected, "status": "missing"}
        path = directory / name
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(
                stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
            result["status"] = "not_regular_file"
            continue
        with path.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            if identity(opened) != identity(info):
                result["status"] = "changed"
                continue
            result["bytes"] = opened.st_size
            if size is not None and opened.st_size != size:
                result["status"] = "size_mismatch"
                continue
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
            if guest_archives and published is not None:
                stream.seek(0)
                actual_published = hashlib.file_digest(stream, "sha1").hexdigest()
                result.update(expectedPublisherSha1=published, observedPublisherSha1=actual_published)
            try:
                latest = path.lstat()
            except FileNotFoundError:
                result["status"] = "changed"
                continue
            if identity(os.fstat(stream.fileno())) != identity(opened) or identity(latest) != identity(opened):
                result["status"] = "changed"
                continue
        match = actual == expected and (not guest_archives or published is None or actual_published == published)
        result.update(status="match" if match else "sha_mismatch", observedSha256=actual)
    return {"scope": "local_guest_archive_bytes" if guest_archives else "local_installer_bytes", "results": results,
            "passed": all(item["status"] == "match" for item in results.values()),
            "publisherSignatureVerified": False, "deploymentStatus": "not_executed"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input_directory", type=Path)
    parser.add_argument("--guest-archives", action="store_true", help="verify the five guest JDK/SDK archives")
    args = parser.parse_args()
    if not args.input_directory.is_dir():
        parser.error("input directory must already exist")
    try:
        profile = json.loads(PROFILE.read_bytes(), object_pairs_hook=json_object)
        result = verify(profile, args.input_directory, guest_archives=args.guest_archives)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(2, f"Installer verification failed ({type(error).__name__})\n")
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
