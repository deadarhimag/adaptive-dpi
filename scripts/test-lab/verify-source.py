"""Export exact Git blobs and verify a history-free source snapshot."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unicodedata
import zipfile


CHUNK = 1024 * 1024
UNSAFE = re.compile(r'[\\:<>"|?*\x00-\x1f\x7f]')
DEVICE = re.compile(r"(?i)(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³]|CONIN\$|CONOUT\$)(?:\.|$)")


def path_parts(name):
    parts = name.split("/")
    if UNSAFE.search(name) or any(
        not part or part.endswith((".", " ")) or DEVICE.match(part)
        or part.casefold() in {".git", "git~1"} for part in parts
    ) or any(unicodedata.category(char) == "Cf" for char in name):
        raise ValueError("non-portable source path")
    return tuple(parts)


def git_header(kind, size):
    return f"{kind} {size}\0".encode("ascii")


def git_tree(directory, children):
    entries = []
    for name, mode, identity in children[directory]:
        name_bytes = name.encode("utf-8")
        key = name_bytes
        if mode == b"40000":
            key += b"/"
            identity = git_tree(directory + (name,), children)
        entries.append((key, mode + b" " + name_bytes + b"\0" + identity))
    body = b"".join(entry for _, entry in sorted(entries))
    return hashlib.sha1(git_header("tree", len(body)) + body).digest()


def file_record(archive, member, mode):
    sha256 = hashlib.sha256()
    blob = hashlib.sha1(git_header("blob", member.file_size))
    size = 0
    with archive.open(member) as stream:
        while data := stream.read(CHUNK):
            size += len(data)
            sha256.update(data)
            blob.update(data)
    if size != member.file_size:
        raise ValueError("source size mismatch")
    return {"path": member.filename, "mode": mode.decode(), "size": size,
            "sha256": sha256.hexdigest(), "gitBlob": blob.hexdigest()}


def snapshot_tree(archive):
    members = set()
    portable = {}
    directories = set()
    explicit_directories = set()
    files = {}
    records = []
    for member in archive.infolist():
        name = member.orig_filename
        if name in members:
            raise ValueError("duplicate ZIP member")
        members.add(name)
        parts = path_parts(name[:-1] if member.is_dir() else name)
        for depth in range(1, len(parts) + 1):
            path = parts[:depth]
            key = tuple(unicodedata.normalize("NFC", part.casefold()) for part in path)
            if portable.setdefault(key, path) != path:
                raise ValueError("case or normalization collision in source paths")
        directories.update(parts[:depth] for depth in range(1, len(parts)))
        permissions = member.external_attr >> 16
        if member.is_dir():
            if member.file_size or stat.S_IFMT(permissions) not in {0, stat.S_IFDIR}:
                raise ValueError("invalid directory entry")
            archive.read(member)
            explicit_directories.add(parts)
            continue
        if member.create_system == 3 and permissions == 0o100755:
            mode = b"100755"
        elif permissions in {0, 0o100644}:
            mode = b"100644"
        else:
            raise ValueError("unsupported Git ZIP entry mode")
        record = file_record(archive, member, mode)
        records.append(record)
        files[parts] = (parts[-1], mode, bytes.fromhex(record["gitBlob"]))
    if not files or files.keys() & directories or explicit_directories - directories:
        raise ValueError("empty source, extra directory or file/directory conflict")
    children = {path: [] for path in directories | {()}}
    for parts in directories:
        children[parts[:-1]].append((parts[-1], b"40000", None))
    for parts, entry in files.items():
        children[parts[:-1]].append(entry)
    return git_tree((), children).hex(), sorted(records, key=lambda record: record["path"])


def verify(path, revision, tree, expected_sha256=None):
    if not all(re.fullmatch("[0-9a-f]{40}", value) for value in (revision, tree)):
        raise ValueError("expected a full Git SHA-1 commit and tree")
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        while data := stream.read(CHUNK):
            digest.update(data)
        size = stream.tell()
        sha256 = digest.hexdigest()
        if expected_sha256 is not None and sha256 != expected_sha256:
            raise ValueError("source ZIP SHA-256 mismatch")
        with zipfile.ZipFile(stream) as archive:
            if archive.comment != revision.encode("ascii"):
                raise ValueError("Git archive revision marker mismatch")
            actual_tree, records = snapshot_tree(archive)
        if actual_tree != tree:
            raise ValueError("Git source tree mismatch")
    return {"schemaVersion": 1, "revision": revision, "tree": tree,
            "archive": {"size": size, "sha256": sha256}, "files": records}



GENERATED = frozenset({
    ".gradle", ".kotlin", ".native", "build", "app/build", "vpn/build", "vpn/.cxx",
    "engine/build", "designsystem/build",
})


def authenticated(archive, manifest, revision, tree, archive_sha, manifest_sha):
    if not all(re.fullmatch("[0-9a-f]{64}", item) for item in (archive_sha, manifest_sha)):
        raise ValueError("expected trusted SHA-256 for both ZIP and external manifest")
    data = manifest.read_bytes()
    if hashlib.sha256(data).hexdigest() != manifest_sha:
        raise ValueError("external source manifest SHA-256 mismatch")
    verified = verify(archive, revision, tree, archive_sha)
    if json.loads(data) != verified:
        raise ValueError("external manifest differs from verified source archive")
    return verified


def plain_entry(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(
            stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
        raise ValueError("symlink or reparse point in source tree")
    return info


def check_root(directory):
    directory = directory.absolute()
    for ancestor in (directory, *directory.parents):
        if not stat.S_ISDIR(plain_entry(ancestor).st_mode):
            raise ValueError("source root must be a regular directory")
        if os.path.lexists(ancestor / ".git"):
            raise ValueError("source snapshot must be outside Git worktrees")
    return directory


class SourceSnapshot:
    def __init__(self, manifest, manifest_sha):
        self.identity = {
            "commit": manifest["revision"], "tree": manifest["tree"], "status": "", "branch": None,
            "sourceArchiveSha256": manifest["archive"]["sha256"], "sourceManifestSha256": manifest_sha,
        }
        self.records = {item["path"]: item for item in manifest["files"]}
        self.directories = {
            parent.as_posix() for path in self.records for parent in Path(path).parents if parent != Path(".")
        }

    def revision(self, directory, *, generated=False):
        directory = check_root(directory)
        remaining = set(self.records)

        def unreadable(error):
            raise error

        for root, subdirs, files in os.walk(directory, onerror=unreadable):
            root = Path(root)
            for name in subdirs[:]:
                path = root / name
                if not stat.S_ISDIR(plain_entry(path).st_mode):
                    raise ValueError("invalid source directory")
                relative = path.relative_to(directory).as_posix()
                if relative in self.directories:
                    continue
                if generated and relative in GENERATED:
                    subdirs.remove(name)
                else:
                    raise ValueError("unexpected source directory")
            for name in files:
                path = root / name
                relative = path.relative_to(directory).as_posix()
                if relative not in remaining:
                    raise ValueError("unexpected source file")
                record = self.records[relative]
                info = plain_entry(path)
                if not stat.S_ISREG(info.st_mode) or info.st_size != record["size"]:
                    raise ValueError("source file type or size differs")
                if os.name != "nt" and f"{info.st_mode & 0o177777:o}" != record["mode"]:
                    raise ValueError("source file mode differs")
                with path.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != record["sha256"]:
                        raise ValueError("source file SHA-256 differs")
                remaining.remove(relative)
        if remaining:
            raise ValueError("source file missing")
        return dict(self.identity)

    def restore(self, archive, directory):
        directory = directory.absolute()
        check_root(directory.parent)
        directory.mkdir()
        with zipfile.ZipFile(archive) as bundle:
            for name, record in self.records.items():
                destination = directory / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                with bundle.open(name) as source, destination.open("xb") as target:
                    shutil.copyfileobj(source, target)
                if os.name != "nt":
                    destination.chmod(int(record["mode"], 8) & 0o777)
        self.revision(directory)


def scan_source(archive, verified, private_profile):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from privacy_scan import profile_patterns, scan_bytes

    profile = profile_patterns(json.loads(private_profile.read_bytes()) if private_profile else [])
    categories = set()
    with zipfile.ZipFile(archive) as bundle:
        for record in verified["files"]:
            name = record["path"]
            data = bundle.read(name)
            if hashlib.sha256(data).hexdigest() != record["sha256"]:
                raise ValueError("source archive changed before privacy scan")
            categories.update(row["category"] for row in scan_bytes(name, data, profile))
    if categories:
        raise ValueError("source privacy scan detected " + ", ".join(sorted(categories)))


def export(path, repository, revision, tree, private_profile=None):
    if not all(re.fullmatch("[0-9a-f]{40}", value) for value in (revision, tree)):
        raise ValueError("expected a full Git SHA-1 commit and tree")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from privacy_scan import batch_objects, git, profile_patterns, scan_bytes

    actual = git(repository, "rev-parse", "--verify", f"{revision}^{{tree}}").decode().strip()
    if actual != tree or git(repository, "rev-parse", "--verify", f"{revision}^{{commit}}").decode().strip() != revision:
        raise ValueError("Git commit and tree do not match")
    profile_path = private_profile if private_profile is not None else repository / ".local/privacy-profile.json"
    values = json.loads(profile_path.read_bytes()) if private_profile is not None or profile_path.is_file() else []
    profile = profile_patterns(values)
    records = []
    rows = git(repository, "ls-tree", "-rz", "--full-tree", revision).decode().split("\0")
    for row in filter(None, rows):
        metadata, name = row.split("\t", 1)
        mode, kind, identity = metadata.split()
        path_parts(name)
        if kind != "blob" or mode not in {"100644", "100755"}:
            raise ValueError("source snapshot requires regular files")
        records.append((name, mode, identity))
    blobs = batch_objects(repository, (identity for _, _, identity in records))
    categories = set()
    for name, _, identity in records:
        if identity not in blobs:
            raise ValueError("source file missing or over privacy scan size limit")
        categories.update(item["category"] for item in scan_bytes(name, blobs[identity], profile))
    if categories:
        raise ValueError("source privacy scan detected " + ", ".join(sorted(categories)))
    # Git archive applies checkout transformations such as CRLF. Package the original objects.
    # Verify a staging ZIP before publishing it without replacing any existing file.
    with tempfile.TemporaryDirectory(dir=path.parent) as temporary:
        staged = Path(temporary) / "source.zip"
        with zipfile.ZipFile(staged, "x", zipfile.ZIP_DEFLATED) as archive:
            archive.comment = revision.encode("ascii")
            for name, mode, identity in records:
                entry = zipfile.ZipInfo(name)
                entry.create_system = 3
                entry.external_attr = int(mode, 8) << 16
                archive.writestr(entry, blobs[identity], compress_type=zipfile.ZIP_DEFLATED)
        manifest = verify(staged, revision, tree)
        os.link(staged, path)
    return manifest

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--revision", required=True, help="trusted Git commit SHA-1")
    parser.add_argument("--tree", required=True, help="trusted tree SHA-1 for that commit")
    parser.add_argument("--sha256", help="ZIP SHA-256 received independently of the ZIP")
    parser.add_argument("--export-from", type=Path, metavar="GIT_CHECKOUT",
                        help="privacy-scan an exact commit and create the ZIP from its original blobs")
    parser.add_argument("--private-profile", type=Path, help="local JSON array for the source export privacy gate")
    parser.add_argument("--manifest", type=Path, help="external source manifest")
    parser.add_argument("--manifest-sha256", help="trusted SHA-256 of the external manifest")
    parser.add_argument("--restore", type=Path, help="restore to a new directory outside any Git checkout")
    parser.add_argument("--scan-source", action="store_true", help="rescan the authenticated sources")
    args = parser.parse_args()
    if args.export_from and (args.sha256 or args.manifest or args.restore or args.scan_source):
        parser.error("export and verification options are separate")
    if (args.manifest is None) != (args.manifest_sha256 is None) or (
            (args.restore or args.scan_source or args.manifest) and not (args.manifest and args.sha256)):
        parser.error("authenticated operations need --manifest, --manifest-sha256 and --sha256")
    if args.private_profile and not (args.export_from or args.scan_source):
        parser.error("--private-profile is for export or --scan-source")
    try:
        if args.export_from:
            result = export(args.archive, args.export_from, args.revision, args.tree, args.private_profile)
        elif args.manifest:
            result = authenticated(args.archive, args.manifest, args.revision, args.tree,
                                   args.sha256, args.manifest_sha256)
            if args.scan_source:
                scan_source(args.archive, result, args.private_profile)
            if args.restore:
                SourceSnapshot(result, args.manifest_sha256).restore(args.archive, args.restore)
        else:
            result = verify(args.archive, args.revision, args.tree, args.sha256)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, zipfile.BadZipFile) as error:
        reason = str(error) if type(error) is ValueError else type(error).__name__
        print(f"Source snapshot rejected: {reason}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
