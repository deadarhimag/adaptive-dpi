#!/usr/bin/env python3
"""Restore the audited source snapshot from canonical Git blobs."""

import argparse
import csv
import hashlib
import io
import subprocess
from pathlib import Path, PurePosixPath


TREE = "ef2970536fcc5410624a00ee12c6b68972065b1e"
SNAPSHOT = "HEAD:snapshots/pr10-ef297053"
INVENTORY = "HEAD:inventory/pr10-ef297053.tsv"


def git(repository, *arguments, data=None):
    return subprocess.run(
        ["git", "-C", repository, *arguments], input=data, capture_output=True, check=True
    ).stdout


def restore(repository, destination):
    if git(repository, "rev-parse", SNAPSHOT).decode().strip() != TREE:
        raise ValueError("The checkout does not contain the expected source tree")
    inventory = list(csv.DictReader(io.StringIO(git(repository, "show", INVENTORY).decode()), delimiter="\t"))
    tree = {}
    for entry in git(repository, "ls-tree", "-r", "-z", SNAPSHOT).split(b"\0")[:-1]:
        header, name = entry.split(b"\t", 1)
        mode, kind, object_id = header.decode().split()
        if kind != "blob" or mode not in {"100644", "100755"}:
            raise ValueError("Only regular Git blobs are allowed in this snapshot")
        tree[name.decode()] = (mode, object_id)
    names = {row["path"] for row in inventory}
    if len(inventory) != 583 or len(names) != 583 or names != tree.keys():
        raise ValueError("The inventory and Git tree disagree")
    if len({name.casefold() for name in names}) != len(names):
        raise ValueError("The snapshot has a case-insensitive path collision")

    request = "".join(row["git_blob_sha1"] + "\n" for row in inventory).encode("ascii")
    packed = io.BytesIO(git(repository, "cat-file", "--batch", data=request))
    files = []
    for row in inventory:
        name = row["path"]
        path = PurePosixPath(name)
        mode, expected_blob = tree[name]
        if path.is_absolute() or ".." in path.parts or "\\" in name or ":" in name:
            raise ValueError(f"Unsafe source path: {name}")
        blob, kind, size = packed.readline().decode("ascii").split()
        if kind != "blob" or blob != expected_blob or blob != row["git_blob_sha1"]:
            raise ValueError(f"Wrong Git blob: {name}")
        if mode != row["mode"] or int(size) != int(row["bytes"]):
            raise ValueError(f"Wrong mode or byte count: {name}")
        content = packed.read(int(size))
        if packed.read(1) != b"\n" or hashlib.sha256(content).hexdigest() != row["sha256"]:
            raise ValueError(f"Wrong SHA-256: {name}")
        files.append((path, mode, content))
    if packed.read(1):
        raise ValueError("Unexpected trailing blob data")

    destination.mkdir()
    for path, mode, content in files:
        target = destination.joinpath(*path.parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(content)
        if mode == "100755":
            target.chmod(target.stat().st_mode | 0o111)
    print(f"Restored {len(files)} verified files from Git tree {TREE}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="A new directory under an existing parent")
    arguments = parser.parse_args()
    if arguments.destination.exists():
        parser.error("The destination must not already exist")
    restore(Path(__file__).resolve().parent, arguments.destination)


if __name__ == "__main__":
    main()
