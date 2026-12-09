"""Exercise snapshot identity with real Git and damaged ZIPs."""

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import tempfile
import unittest
import uuid
import warnings
import zipfile


SPEC = importlib.util.spec_from_file_location("verify_source", Path(__file__).resolve().parents[1] / "test-lab/verify-source.py")
SOURCE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SOURCE)


class SnapshotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = Path(tempfile.gettempdir()).resolve()
        cls.root = temp / ("git-source-fixture-" + uuid.uuid4().hex)
        cls.root.mkdir()
        cls.addClassCleanup(shutil.rmtree, cls.root, onerror=cls.remove_readonly)
        cls.repo = cls.root / "fixture"
        cls.repo.mkdir()
        cls.git("init", "--quiet", "--template=", "--object-format=sha1")
        for name, content in {
            "ab/x.txt": b"nested\n", "ab.txt": b"plain\n", "empty": b"",
            "run.sh": b"#!/bin/sh\nexit 0\n", "nested/тест.txt": b"utf8 name\n"
        }.items():
            path = cls.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        cls.git("add", ".")
        cls.git("update-index", "--chmod=+x", "run.sh")
        cls.git("-c", "user.name=Synthetic Fixture", "-c", "user.email=fixture@localhost",
                "commit", "--quiet", "--no-gpg-sign", "-m", "Fixture")
        cls.revision, cls.tree = cls.git("rev-parse", "HEAD", "HEAD^{tree}").decode().splitlines()
        cls.original = cls.root / "snapshot.zip"
        cls.original.write_bytes(cls.git("archive", "--format=zip", "HEAD"))

    @staticmethod
    def remove_readonly(function, path, exc_info):
        error = exc_info[1]
        if not isinstance(error, PermissionError) or Path(path).is_dir():
            raise error
        os.chmod(path, stat.S_IWRITE)
        function(path)

    @classmethod
    def git(cls, *args):
        environment = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        return subprocess.check_output(
            ["git", "-c", "core.autocrlf=false", "-C", str(cls.repo), *args], env=environment
        )

    def copy_zip(self, *, omit=None, replace=None, add=None, mode=None, comment=None):
        copy = self.root / (self._testMethodName + ".zip")
        with zipfile.ZipFile(self.original) as original, zipfile.ZipFile(copy, "w") as changed:
            changed.comment = original.comment if comment is None else comment
            for member in original.infolist():
                if member.filename == omit:
                    continue
                data = original.read(member)
                if replace and member.filename == replace[0]:
                    data = replace[1]
                if not member.is_dir() and not member.external_attr:
                    member.create_system = 3
                    member.external_attr = 0o100644 << 16
                if mode and member.filename == mode[0]:
                    member.external_attr = mode[1] << 16
                changed.writestr(member, data)
            if add:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", UserWarning)
                    entry = zipfile.ZipInfo(add[0])
                    entry.create_system = 3
                    entry.external_attr = 0o100644 << 16
                    changed.writestr(entry, add[1])
        return copy

    def test_real_git_agrees_on_every_blob_mode_and_tree(self):
        result = SOURCE.verify(self.original, self.revision, self.tree)
        git_records = {}
        for row in self.git("ls-tree", "-rz", "HEAD").strip(b"\0").split(b"\0"):
            meta, name = row.split(b"\t")
            mode, _, blob = meta.decode().split()
            git_records[name.decode()] = (mode, blob)
        actual = {r["path"]: (r["mode"], r["gitBlob"]) for r in result["files"]}
        self.assertEqual(actual, git_records)
        self.assertEqual(result["archive"]["sha256"], hashlib.sha256(self.original.read_bytes()).hexdigest())

    def test_wrong_zip_digest(self):
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            SOURCE.verify(self.original, self.revision, self.tree, "0" * 64)

    def test_wrong_tree(self):
        with self.assertRaisesRegex(ValueError, "tree mismatch"):
            SOURCE.verify(self.original, self.revision, "0" * 40)

    def test_forged_revision_marker(self):
        copy = self.copy_zip(comment=b"0" * 40)
        with self.assertRaisesRegex(ValueError, "revision marker"):
            SOURCE.verify(copy, self.revision, self.tree)

    def test_changed_data_with_a_valid_crc(self):
        copy = self.copy_zip(replace=("ab.txt", b"changed\n"))
        with zipfile.ZipFile(copy) as archive:
            self.assertIsNone(archive.testzip())
        with self.assertRaisesRegex(ValueError, "tree mismatch"):
            SOURCE.verify(copy, self.revision, self.tree)

    def test_executable_bit_changed(self):
        copy = self.copy_zip(mode=("run.sh", 0o100644))
        with self.assertRaisesRegex(ValueError, "tree mismatch"):
            SOURCE.verify(copy, self.revision, self.tree)

    def test_missing_tracked_file(self):
        copy = self.copy_zip(omit="ab.txt")
        with self.assertRaisesRegex(ValueError, "tree mismatch"):
            SOURCE.verify(copy, self.revision, self.tree)

    def test_extra_file(self):
        copy = self.copy_zip(add=("synthetic-local.txt", b"extra"))
        with self.assertRaisesRegex(ValueError, "tree mismatch"):
            SOURCE.verify(copy, self.revision, self.tree)

    def test_path_traversal(self):
        copy = self.copy_zip(add=("../outside.txt", b"extra"))
        with self.assertRaisesRegex(ValueError, "non-portable"):
            SOURCE.verify(copy, self.revision, self.tree)

    def test_embedded_git_metadata(self):
        copy = self.copy_zip(add=(".Git/config", b"extra"))
        with self.assertRaisesRegex(ValueError, "non-portable"):
            SOURCE.verify(copy, self.revision, self.tree)

    def test_duplicate(self):
        copy = self.copy_zip(add=("ab.txt", b"extra"))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            SOURCE.verify(copy, self.revision, self.tree)

    def test_directory_case_collision(self):
        copy = self.copy_zip(add=("AB/extra.txt", b"extra"))
        with self.assertRaisesRegex(ValueError, "collision"):
            SOURCE.verify(copy, self.revision, self.tree)

    def test_symlink(self):
        copy = self.copy_zip(mode=("ab.txt", 0o120000))
        with self.assertRaisesRegex(ValueError, "unsupported"):
            SOURCE.verify(copy, self.revision, self.tree)

    def test_export_preserves_exact_blobs_under_crlf_configuration(self):
        converted = self.root / "converted.zip"
        converted.write_bytes(self.git("-c", "core.autocrlf=true", "archive", "--format=zip", self.revision))
        with self.assertRaisesRegex(ValueError, "tree mismatch"):
            SOURCE.verify(converted, self.revision, self.tree)
        exported = self.root / "exact.zip"
        result = SOURCE.export(exported, self.repo, self.revision, self.tree)
        self.assertEqual(result, SOURCE.verify(exported, self.revision, self.tree, result["archive"]["sha256"]))
        with zipfile.ZipFile(exported) as archive:
            self.assertEqual(archive.read("ab.txt"), b"plain\n")
            self.assertEqual(archive.read("ab/x.txt"), b"nested\n")

    def test_export_privacy_gate_withholds_zip(self):
        profile = self.root / "profile.json"
        profile.write_text('["plain"]', encoding="utf-8")
        destination = self.root / "blocked.zip"
        with self.assertRaisesRegex(ValueError, "privacy scan detected local-profile"):
            SOURCE.export(destination, self.repo, self.revision, self.tree, profile)
        self.assertFalse(destination.exists())

    def test_export_requires_trusted_tree_and_never_replaces_an_existing_zip(self):
        with self.assertRaisesRegex(ValueError, "do not match"):
            SOURCE.export(self.root / "other.zip", self.repo, self.revision, "0" * 40)
        original = self.original.read_bytes()
        with self.assertRaises(FileExistsError):
            SOURCE.export(self.original, self.repo, self.revision, self.tree)
        self.assertEqual(self.original.read_bytes(), original)

    def test_crc_detects_damaged_payload(self):
        copy = self.root / "damaged.zip"
        shutil.copyfile(self.original, copy)
        with zipfile.ZipFile(copy) as archive:
            member = archive.getinfo("ab.txt")
            self.assertEqual(member.compress_type, zipfile.ZIP_STORED)
        with copy.open("r+b") as stream:
            stream.seek(member.header_offset + 26)
            name_length, extra_length = struct.unpack("<HH", stream.read(4))
            payload = member.header_offset + 30 + name_length + extra_length
            stream.seek(payload)
            stream.write(b"X")
        with self.assertRaisesRegex(zipfile.BadZipFile, "CRC"):
            SOURCE.verify(copy, self.revision, self.tree)


    def trusted_manifest(self):
        verified = SOURCE.verify(self.original, self.revision, self.tree)
        manifest = self.root / (self._testMethodName + ".json")
        raw = json.dumps(verified).encode()
        manifest.write_bytes(raw)
        return verified, manifest, hashlib.sha256(raw).hexdigest()

    def test_external_manifest_requires_exact_trusted_bytes_and_contents(self):
        verified, manifest, digest = self.trusted_manifest()
        archive_sha = verified["archive"]["sha256"]
        self.assertEqual(SOURCE.authenticated(self.original, manifest, self.revision, self.tree, archive_sha, digest),
                         verified)
        manifest.write_bytes(manifest.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "manifest SHA-256 mismatch"):
            SOURCE.authenticated(self.original, manifest, self.revision, self.tree, archive_sha, digest)
        verified["files"][0]["size"] += 1
        raw = json.dumps(verified).encode()
        manifest.write_bytes(raw)
        with self.assertRaisesRegex(ValueError, "manifest differs"):
            SOURCE.authenticated(self.original, manifest, self.revision, self.tree, archive_sha,
                                 hashlib.sha256(raw).hexdigest())

    def test_restored_snapshot_detects_same_size_change_and_missing_file(self):
        verified, _, digest = self.trusted_manifest()
        source = SOURCE.SourceSnapshot(verified, digest)
        restored = self.root / "restore-validated"
        source.restore(self.original, restored)
        self.assertEqual(source.revision(restored), source.identity)
        with self.assertRaises(FileExistsError):
            source.restore(self.original, restored)
        if os.name != "nt":
            executable = restored / "run.sh"
            self.assertEqual(executable.stat().st_mode & 0o777, 0o755)
            executable.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "mode differs"):
                source.revision(restored)
            executable.chmod(0o755)
        regular = restored / "ab.txt"
        regular.write_bytes(b"wrong\n")
        with self.assertRaisesRegex(ValueError, "SHA-256 differs"):
            source.revision(restored)
        regular.unlink()
        with self.assertRaisesRegex(ValueError, "source file missing"):
            source.revision(restored)

    def test_snapshot_only_accepts_known_generated_roots_and_rejects_git_ancestor(self):
        verified, _, digest = self.trusted_manifest()
        source = SOURCE.SourceSnapshot(verified, digest)
        restored = self.root / "restore-generated"
        source.restore(self.original, restored)
        child = restored / ".gradle"
        child.mkdir()
        (child / "marker").touch()
        self.assertEqual(source.revision(restored, generated=True), source.identity)
        with self.assertRaisesRegex(ValueError, "unexpected source directory"):
            source.revision(restored)
        (restored / "unknown.log").touch()
        with self.assertRaisesRegex(ValueError, "unexpected source file"):
            source.revision(restored, generated=True)
        with self.assertRaisesRegex(ValueError, "outside Git"):
            source.restore(self.original, self.repo / "attached-snapshot")


    def test_hev_assets_reject_unpinned_file(self):
        spec = importlib.util.spec_from_file_location("prepare_hev", Path(SOURCE.__file__).parents[1] / "prepare-hev.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        assets = self.root / "hev-inputs" / "assets"
        notices = assets / "native-licenses"
        notices.mkdir(parents=True)
        (notices / "fixture.txt").write_text("fixture", encoding="utf-8")
        module.verify_packaged_licenses(notices, ["fixture"])
        (assets / "unbound.txt").write_text("fixture", encoding="utf-8")
        with self.assertRaisesRegex(SystemExit, "assets HEV"):
            module.verify_packaged_licenses(notices, ["fixture"])

    def test_hev_input_check_rejects_ignored_compile_file(self):
        spec = importlib.util.spec_from_file_location("prepare_hev", Path(SOURCE.__file__).parents[1] / "prepare-hev.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        source = self.root / "ignored-source"
        self.git("clone", "--quiet", ".", str(source))
        ignore = source / ".git/info/exclude"
        ignore.parent.mkdir(exist_ok=True)
        ignore.write_text("*.c\n", encoding="utf-8")
        module.verify_upstream(source, self.revision, "fixture", check=True)
        (source / "ab/ignored.c").write_text("int fixture;\n", encoding="utf-8")
        with self.assertRaisesRegex(SystemExit, "Неожиданные изменения"):
            module.verify_upstream(source, self.revision, "fixture", check=True)

if __name__ == "__main__":
    unittest.main()
