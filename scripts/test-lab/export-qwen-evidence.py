
"""Export selected Qwen AVD evidence in the existing diagnostic ZIP format."""

import argparse
import json
import os
from pathlib import Path
import re
import runpy
import sys
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile


SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
from evidence_export import LIMIT, export_member, profile_patterns
from privacy_scan import LOCAL_PATH, scan_archive


NAMES = {
    "status.json", "partial.json", "environment.json", "build.log", "install.log", "fixture.log", "tcp-trace.json",
}
NETWORK_ENDPOINT = re.compile(r"\b(?:connect to|from)\s+/((?:\d{1,3}\.){3}\d{1,3})(?=\s+\(port )")
ADB_PUBLIC_KEY_FIELD = "androidboot.qemu.adb.pubkey"


def export_result(run, destination, private=()):
    harness = runpy.run_path(str(Path(__file__).with_name("qwen-avd.py")))
    methods = [case[1] for case in (harness["CONSENT"], *harness["CASES"])]
    names = sorted(NAMES | {f"{method}{suffix}.log" for method in methods for suffix in ("", "-android")})
    if not run.is_dir() or destination.resolve().is_relative_to(run.resolve()):
        raise ValueError("use a separate output path for the export")
    members, rows = {}, []
    revision = None
    for name in names:
        path = run / name
        if not path.exists() and not path.is_symlink():
            continue
        if path.is_symlink() or not path.is_file() or path.stat().st_size > LIMIT:
            raise ValueError(f"unsafe trial output: {name}")
        raw = path.read_bytes()
        text = raw.decode("utf-8")
        if name == "status.json":
            revision = json.loads(raw).get("source", {}).get("commit")
        if ADB_PUBLIC_KEY_FIELD in text.lower():
            raise ValueError("ADB public key field in an export candidate")
        values = [*private, *(match[0] for match in LOCAL_PATH.finditer(text)),
                  *(match[1] for match in NETWORK_ENDPOINT.finditer(text))]
        row, data = export_member(name, raw, profile_patterns(values), origin=name)
        rows.append(row)
        members[row["path"]] = data

    if "status.json" not in members:
        raise ValueError("trial status record missing")
    for row in rows:
        row["revision"] = revision

    # The existing verifier covers the exact member set, CRCs and member hashes.
    with tempfile.TemporaryDirectory(prefix=".qwen-export-", dir=destination.parent) as directory:
        staged = Path(directory) / "evidence.zip"
        with ZipFile(staged, "x", ZIP_DEFLATED) as archive:
            for name, data in members.items():
                archive.writestr(name, data)
            archive.writestr("manifest.json", json.dumps({"schemaVersion": 2, "files": rows}, indent=2) + "\n")
        result = scan_archive(staged, private, profile_patterns(private))
        if result["findings"]:
            kinds = sorted({row["category"] for row in result["findings"]})
            raise ValueError("export privacy scan: " + ", ".join(kinds))
        os.link(staged, destination)
    return result["members"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--private-profile", type=Path)
    args = parser.parse_args()
    try:
        private = json.loads(args.private_profile.read_bytes()) if args.private_profile else []
        count = export_result(args.run, args.output, private)
        print(f"Verified Qwen evidence archive: {count} members")
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(f"Qwen export rejected: {type(error).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
