"""Verify and restore the Adaptive DPI source and public Git inputs offline."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import zipfile


HEX = re.compile(r"[0-9a-f]{40}")
ORIGIN = "https://github.com/heiher/hev-socks5-tunnel.git"
GIT_ENV = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
GIT_ENV.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def git(path, *args, **kwargs):
    return subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "core.hooksPath=" + os.devnull,
                           "-C", str(path), *args], env=GIT_ENV, check=True, **kwargs)


def output(path, *args):
    return git(path, *args, stdout=subprocess.PIPE).stdout


def pinned_objects(path, revision):
    rows = output(path, "ls-tree", "-rzt", "--full-tree", revision).split(b"\0")
    ids = {revision, output(path, "rev-parse", revision + "^{tree}").decode().strip()}
    for row in filter(None, rows):
        meta, _ = row.split(b"\t", 1)
        _, kind, oid = meta.decode().split()
        if kind != "commit":  # gitlink targets have separately verified packs
            ids.add(oid)
    return ids


def restore_git(path, pack, row, checkout):
    path.mkdir(parents=True, exist_ok=True)
    revision = row["revision"]
    if not HEX.fullmatch(revision) or not HEX.fullmatch(row["tree"]):
        raise ValueError("invalid pinned Git identity")
    git(path, "init", "--quiet")
    (path / ".git/shallow").write_text(revision + "\n", encoding="ascii")
    with pack.open("rb") as stream:
        result = git(path, "index-pack", "--stdin", stdin=stream, stdout=subprocess.PIPE)
    pack_id = result.stdout.decode().split()[-1]
    if not HEX.fullmatch(pack_id):
        raise ValueError("unexpected index-pack output")
    index = path / ".git/objects/pack" / ("pack-" + pack_id + ".idx")
    listed = output(path, "verify-pack", "-v", str(index)).decode().splitlines()
    packed = {line.split()[0] for line in listed if HEX.match(line)}
    if packed != pinned_objects(path, revision):
        raise ValueError("pack differs from pinned tree closure")
    actual_tree = output(path, "rev-parse", revision + "^{tree}").decode().strip()
    if actual_tree != row["tree"]:
        raise ValueError("pinned tree mismatch")
    if checkout:
        git(path, "checkout", "--quiet", "--detach", revision)
        if row["name"] == "hev":
            git(path, "remote", "add", "origin", ORIGIN)
    else:
        git(path, "update-ref", "--no-deref", "HEAD", revision)
    git(path, "fsck", "--no-reflogs", "--no-dangling")


def verify_and_restore(archive, expected, target):
    if digest(archive) != expected:
        raise ValueError("bundle SHA-256 mismatch")
    with zipfile.ZipFile(archive) as kit:
        manifest = json.loads(kit.read("manifest.json"))
        if manifest["schemaVersion"] != 1:
            raise ValueError("unsupported bundle manifest")
        files = manifest["files"]
        names = {row["name"] for row in files}
        if len(kit.namelist()) != len(files) + 1 or set(kit.namelist()) != names | {"manifest.json"}:
            raise ValueError("unexpected bundle members")
        for row in files:
            name = row["name"]
            if not re.fullmatch(r"[a-zA-Z0-9._/-]+", name) or any(
                    part in {"", ".", ".."} for part in name.split("/")):
                raise ValueError("unexpected bundle name")
            with kit.open(name) as stream:
                actual = hashlib.file_digest(stream, "sha256").hexdigest()
            if actual != row["sha256"] or kit.getinfo(name).file_size != row["size"]:
                raise ValueError("bundle member verification failed")
        if target is None:
            print(json.dumps({"verifiedMembers": len(files), "publicGitPacks": len(manifest["repositories"])}))
            return
        target.mkdir()
        for row in files:
            if row["name"] == "portable-lab.py":
                continue
            path = target / row["name"]
            path.parent.mkdir(parents=True, exist_ok=True)
            with kit.open(row["name"]) as source, path.open("xb") as destination:
                shutil.copyfileobj(source, destination)
    source = manifest["source"]
    args = [sys.executable, "-B", str(target / "verify-source.py"), str(target / "source.zip"),
            "--manifest", str(target / "source.manifest.json"), "--revision", source["revision"],
            "--tree", source["tree"], "--sha256", source["archiveSha256"], "--manifest-sha256",
            source["manifestSha256"], "--restore", str(target / "source")]
    subprocess.run(args, check=True, stdout=subprocess.DEVNULL)
    project = target / "source"
    for row in manifest["repositories"]:
        name = row["name"]
        if not re.fullmatch(r"[a-zA-Z0-9._-]+", name):
            raise ValueError("unexpected public Git name")
        if row["hev"]:
            path = PurePosixPath(row["hevPath"])
            if path.is_absolute() or ".." in path.parts:
                raise ValueError("unexpected HEV component path")
            destination = project.joinpath(".native", "hev", *path.parts)
        else:
            destination = target / "inputs" / name
        restore_git(destination, target / "packs" / (name + ".pack"), row, row["hev"])
    for mode in ("--offline", "--check"):
        subprocess.run([sys.executable, "-B", "scripts/prepare-hev.py", mode], cwd=project, check=True)
    print(json.dumps({"verifiedMembers": len(files), "restoredPublicGitTrees": len(manifest["repositories"]),
                      "projectFiles": source["files"], "hevCheck": "pass", "networkCommands": 0}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--sha256", required=True, help="trusted SHA-256 received separately")
    parser.add_argument("--restore", type=Path, help="new directory outside Git")
    args = parser.parse_args()
    target = args.restore.resolve() if args.restore else None
    if target and any((path / ".git").exists() for path in (target, *target.parents)):
        parser.error("restore requires a new directory outside Git")
    try:
        verify_and_restore(args.archive, args.sha256, target)
    except (OSError, ValueError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
        parser.exit(1, f"Bundle rejected ({type(exc).__name__}): {exc}\n")


if __name__ == "__main__":
    main()
