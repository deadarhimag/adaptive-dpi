from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import patch
import weakref

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from catalog_update_research import CatalogError, CatalogStore, RULES_FORMAT, UpdateCancelled, openssl_command
from catalog_snapshot_research import CatalogSession, prepare_index


class CatalogUpdateFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.openssl = openssl_command()
        if not cls.openssl:
            raise RuntimeError("OpenSSL is required for the synthetic Ed25519 controls")
        keys = tempfile.TemporaryDirectory(prefix="ephemeral-catalog-keys-")
        cls.addClassCleanup(keys.cleanup)
        cls.private = Path(keys.name) / "ephemeral-private.pem"
        cls.public = Path(keys.name) / "ephemeral-public.pem"
        cls.command("genpkey", "-algorithm", "ED25519", "-out", cls.private)
        cls.command("pkey", "-in", cls.private, "-pubout", "-out", cls.public)

    @classmethod
    def command(cls, *arguments):
        subprocess.run([cls.openssl, *map(str, arguments)], check=True, capture_output=True, timeout=10)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="catalog-model-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.database = self.root / "catalog.sqlite"
        self.store = CatalogStore(self.database, self.public, self.openssl)
        self.source_id = 0
        self.store.activate(self.store.prepare(self.source(1, "old.example")))

    def sign(self, directory):
        self.command("pkeyutl", "-sign", "-rawin", "-inkey", self.private, "-in", directory / "manifest.json",
                     "-out", directory / "manifest.sig")

    def source(self, version, domain="new.example", *, modify=None, raw=None):
        self.source_id += 1
        source = self.root / f"source-{self.source_id}"
        source.mkdir()
        payload = f"{domain}\tbranch\tblock\tads\n".encode()
        data = {"schemaVersion": 1, "catalogVersion": version, "format": RULES_FORMAT,
                "files": {"rules.tsv": {"bytes": len(payload), "sha256": sha256(payload).hexdigest()}},
                "origin": {"kind": "synthetic", "seed": 173, "generator": "unit-test-1"}}
        if modify:
            modify(data)
        (source / "rules.tsv").write_bytes(payload)
        (source / "manifest.json").write_bytes(raw if raw is not None else json.dumps(data).encode())
        self.sign(source)
        return source

    def baseline_survives(self):
        reopened = CatalogStore(self.database, self.public, self.openssl)
        self.assertEqual(reopened.status(), (1, 1, None))
        self.assertEqual(reopened.lookup("x.old.example").action, "block")
        self.assertEqual(reopened.lookup("new.example").action, "allow")
        with reopened.transaction(write=False) as db:
            self.assertEqual(db.execute("SELECT version FROM snapshot").fetchall(), [(1,)])


class CatalogUpdateTest(CatalogUpdateFixture):
    def test_prepare_does_not_change_live_catalog_and_activation_updates_lookup(self):
        prepared = self.store.prepare(self.source(2))
        self.baseline_survives()
        self.assertEqual(self.store.activate(prepared), 2)
        restarted = CatalogStore(self.database, self.public, self.openssl)
        self.assertEqual(restarted.status(), (2, 2, 1))
        self.assertEqual(restarted.lookup("www.new.example").action, "block")
        self.assertEqual(restarted.lookup("old.example").action, "allow")

    def test_process_exit_before_and_after_sqlite_commit(self):
        source = self.source(2)
        self.store.add_user_exception("x.new.example")
        child = """
import os, sys
from pathlib import Path
from catalog_update_research import CatalogStore

database, public, source, openssl, boundary = sys.argv[1:]
store = CatalogStore(Path(database), Path(public), openssl)
checks = 0
def exit_before_commit():
    global checks
    checks += 1
    if boundary == "before" and checks == 2:
        os._exit(71)
    return False

store.activate(store.prepare(Path(source)), cancelled=exit_before_commit)
os._exit(72)
"""
        for boundary, expected in (("before", 71), ("after", 72)):
            with self.subTest(boundary=boundary):
                result = subprocess.run([sys.executable, "-B", "-c", child, str(self.database),
                                         str(self.public), str(source), self.openssl, boundary],
                                        cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=15)
                self.assertEqual(result.returncode, expected, result.stderr)
                journal_present = self.database.with_name(self.database.name + "-journal").is_file()
                reopened = CatalogStore(self.database, self.public, self.openssl)
                self.assertEqual(reopened.status(), (1, 1, None) if boundary == "before" else (2, 2, 1))
                self.assertEqual(reopened.lookup("x.new.example").action, "allow")
                self.assertEqual(reopened.lookup("new.example").action, "allow" if boundary == "before" else "block")
                with reopened.transaction(write=False) as db:
                    stored = db.execute("SELECT COUNT(*), SUM(length(payload)) FROM snapshot").fetchone()
                    self.assertEqual(stored[0], 1 if boundary == "before" else 2)
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
                print(json.dumps({"catalogProcessExit": boundary, "returnCode": expected,
                                  "journalPresentBeforeRecovery": journal_present, "storedVersions": stored[0],
                                  "storedPayloadBytes": stored[1], "databaseBytes": self.database.stat().st_size}))
        with self.assertRaisesRegex(CatalogError, "high-water"):
            reopened.activate(reopened.prepare(source))

    def test_payload_with_same_size_and_wrong_hash_is_rejected(self):
        source = self.source(2)
        payload = source / "rules.tsv"
        payload.write_bytes(payload.read_bytes().replace(b"new.example", b"bad.example"))
        with self.assertRaisesRegex(CatalogError, "size or checksum"):
            self.store.prepare(source)
        self.baseline_survives()

    def test_payload_truncation_is_rejected(self):
        source = self.source(2)
        (source / "rules.tsv").write_bytes(b"")
        with self.assertRaisesRegex(CatalogError, "size or checksum"):
            self.store.prepare(source)
        self.baseline_survives()

    def test_signed_payload_with_bad_rules_is_rejected(self):
        source = self.source(2, "a..example")
        with self.assertRaisesRegex(CatalogError, "synthetic rules"):
            self.store.prepare(source)
        self.baseline_survives()

    def test_partial_bundle_is_rejected_and_does_not_activate(self):
        source = self.source(2)
        (source / "rules.tsv").unlink()
        with self.assertRaises(FileNotFoundError):
            self.store.prepare(source)
        self.baseline_survives()

    def test_invalid_signed_manifest_is_rejected(self):
        for raw in (b'{"version":', b'{"schemaVersion":1,"schemaVersion":1}'):
            with self.subTest(raw=raw):
                with self.assertRaises(CatalogError):
                    self.store.prepare(self.source(2, raw=raw))
        self.baseline_survives()

    def test_invalid_signature_is_rejected(self):
        source = self.source(2)
        (source / "manifest.sig").write_bytes(bytes(64))
        with self.assertRaisesRegex(CatalogError, "pinned test key"):
            self.store.prepare(source)
        self.baseline_survives()

    def test_valid_signature_from_untrusted_key_is_rejected(self):
        source = self.source(2)
        other = self.root / "untrusted-test-key.pem"
        self.command("genpkey", "-algorithm", "ED25519", "-out", other)
        self.command("pkeyutl", "-sign", "-rawin", "-inkey", other, "-in", source / "manifest.json",
                     "-out", source / "manifest.sig")
        with self.assertRaisesRegex(CatalogError, "pinned test key"):
            self.store.prepare(source)
        self.baseline_survives()

    def test_incompatible_schema_and_unexpected_file_are_rejected(self):
        for change, problem in ((lambda data: data.update(schemaVersion=2), "unsupported"),
                                (lambda data: data["files"].update({"../other": {}}), "unexpected")):
            with self.subTest(problem=problem), self.assertRaisesRegex(CatalogError, problem):
                self.store.prepare(self.source(2, modify=change))
        self.baseline_survives()

    def test_process_exit_before_commit_preserves_working_snapshot_and_exceptions(self):
        self.store.add_user_exception("x.old.example")
        candidate = self.source(2)
        child = """
import os
import sys
from pathlib import Path
sys.path.insert(0, 'scripts')
from catalog_update_research import CatalogStore
database, public, openssl, candidate = sys.argv[1:]
store = CatalogStore(Path(database), Path(public), openssl)
bundle = store.prepare(Path(candidate))
checks = 0
def cancel():
    global checks
    checks += 1
    if checks == 2:
        os._exit(73)
    return False
store.activate(bundle, cancel)
"""
        process = subprocess.run([sys.executable, "-B", "-c", child, str(self.database),
                                  str(self.public), self.openssl, str(candidate)],
                                 timeout=30, capture_output=True)
        self.assertEqual(process.returncode, 73)
        reopened = CatalogStore(self.database, self.public, self.openssl)
        self.assertEqual(reopened.status(), (1, 1, None))
        self.assertEqual(reopened.lookup("x.old.example").action, "allow")
        self.assertEqual(reopened.lookup("y.old.example").action, "block")
        self.assertEqual(reopened.lookup("new.example").action, "allow")
        with reopened.transaction(write=False) as db:
            self.assertEqual(db.execute("SELECT version FROM snapshot").fetchall(), [(1,)])
        self.assertEqual(reopened.activate(reopened.prepare(candidate)), 2)

    def test_snapshot_write_failure_leaves_old_catalog_active(self):
        with self.store.transaction() as db:
            db.execute("CREATE TRIGGER fail_insert BEFORE INSERT ON snapshot WHEN NEW.version=2 "
                       "BEGIN SELECT RAISE(ABORT, 'synthetic write failure'); END")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "synthetic write failure"):
            self.store.activate(self.store.prepare(self.source(2)))
        self.baseline_survives()

    def test_failed_pointer_activation_rolls_back_candidate_and_high_water_mark(self):
        with self.store.transaction() as db:
            db.execute("CREATE TRIGGER fail_activation BEFORE UPDATE ON state WHEN NEW.active=2 "
                       "BEGIN SELECT RAISE(ABORT, 'synthetic activation failure'); END")
        prepared = self.store.prepare(self.source(2))
        with self.assertRaisesRegex(sqlite3.IntegrityError, "synthetic activation failure"):
            self.store.activate(prepared)
        self.baseline_survives()
        with self.store.transaction() as db:
            db.execute("DROP TRIGGER fail_activation")
        self.assertEqual(self.store.activate(prepared), 2)
        self.assertEqual(self.store.lookup("new.example").action, "block")

    def test_cancellation_after_transaction_writes_rolls_back_everything(self):
        prepared = self.store.prepare(self.source(2))
        checks = iter((False, True))
        with self.assertRaises(UpdateCancelled):
            self.store.activate(prepared, lambda: next(checks))
        self.baseline_survives()

    def test_reader_keeps_original_snapshot_until_activation_commits(self):
        prepared = self.store.prepare(self.source(2))
        reads = []

        def observe():
            reads.append((self.store.status(), self.store.lookup("new.example").action))
            return False

        self.store.activate(prepared, observe)
        self.assertEqual(reads, [((1, 1, None), "allow"), ((1, 1, None), "allow")])
        self.assertEqual(self.store.status(), (2, 2, 1))
        self.assertEqual(self.store.lookup("new.example").action, "block")

    def test_user_exceptions_survive_update_and_local_recovery(self):
        self.store.add_user_exception("old.example")
        self.store.add_user_exception("new.example")
        self.store.activate(self.store.prepare(self.source(2)))
        self.assertEqual(self.store.lookup("new.example").reason, "user_exception")
        self.assertEqual(self.store.lookup("x.new.example").action, "block")
        self.assertEqual(self.store.restore_previous(), 1)
        self.assertEqual(self.store.lookup("old.example").reason, "user_exception")
        self.assertEqual(self.store.lookup("x.old.example").action, "block")

    def test_local_rollback_keeps_high_water_mark_and_rejects_remote_downgrade(self):
        self.store.activate(self.store.prepare(self.source(2)))
        self.store.restore_previous()
        self.assertEqual(self.store.status(), (2, 1, 2))
        for version in (1, 2):
            with self.subTest(version=version), self.assertRaisesRegex(CatalogError, "high-water mark"):
                self.store.activate(self.store.prepare(self.source(version)))
        self.assertEqual(self.store.status(), (2, 1, 2))
        self.assertEqual(self.store.activate(self.store.prepare(self.source(3))), 3)
        with self.store.transaction(write=False) as db:
            self.assertEqual(db.execute("SELECT version FROM snapshot ORDER BY version").fetchall(), [(1,), (3,)])

    def test_local_restore_revalidates_previous_payload(self):
        self.store.activate(self.store.prepare(self.source(2)))
        with self.store.transaction() as db:
            db.execute("UPDATE snapshot SET payload=? WHERE version=1", (b"corrupted",))
        with self.assertRaisesRegex(CatalogError, "size or checksum"):
            self.store.restore_previous()
        self.assertEqual(self.store.status(), (2, 2, 1))
        self.assertEqual(self.store.lookup("new.example").action, "block")

    def test_unavailable_source_leaves_active_lookup_working(self):
        with self.assertRaises(FileNotFoundError):
            self.store.prepare(self.root / "offline")
        self.baseline_survives()

    def test_prepared_lookup_uses_no_store_signature_or_build(self):
        session = CatalogSession(self.store)
        with patch.object(self.store, "transaction", side_effect=AssertionError("opened database")), \
                patch.object(self.store, "validate", side_effect=AssertionError("verified signature")), \
                patch("catalog_snapshot_research.prepare_index", side_effect=AssertionError("rebuilt index")):
            for _ in range(20):
                self.assertEqual(session.lookup("old.example").action, "block")
                self.assertEqual(session.lookup("new.example").action, "allow")

    def test_failed_preparation_keeps_durable_state_and_published_view(self):
        session = CatalogSession(self.store)
        original = session.snapshot()
        candidate = self.store.prepare(self.source(2))
        with patch("catalog_snapshot_research.prepare_index", side_effect=ValueError("synthetic index failure")):
            with self.assertRaisesRegex(ValueError, "synthetic index failure"):
                session.activate(candidate)
        self.assertIs(session.snapshot(), original)
        self.baseline_survives()

    def test_failed_commit_does_not_publish_the_prepared_replacement(self):
        session = CatalogSession(self.store)
        original = session.snapshot()
        candidate = self.store.prepare(self.source(2))
        with self.store.transaction() as db:
            db.execute("CREATE TRIGGER deny_update BEFORE UPDATE ON state WHEN NEW.active=2 "
                       "BEGIN SELECT RAISE(ABORT, 'synthetic commit failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            session.activate(candidate)
        self.assertIs(session.snapshot(), original)
        self.baseline_survives()

    def test_readers_keep_a_coherent_view_during_index_preparation(self):
        session = CatalogSession(self.store)
        candidate = self.store.prepare(self.source(2))
        preparing, release = Event(), Event()

        def build(rules):
            preparing.set()
            if not release.wait(5):
                raise TimeoutError("writer was not released")
            return prepare_index(rules)

        def read():
            view = session.snapshot()
            return view, view.lookup("new.example").action, view.lookup("old.example").action

        with ThreadPoolExecutor(max_workers=5) as work, patch("catalog_snapshot_research.prepare_index", build):
            writer = work.submit(session.activate, candidate)
            try:
                self.assertTrue(preparing.wait(5))
                readers = [work.submit(read) for _ in range(4)]
                old_views = [reader.result(timeout=3) for reader in readers]
                for view, new, old in old_views:
                    self.assertEqual((view.version, new, old), (1, "allow", "block"))
            finally:
                release.set()
            self.assertEqual(writer.result(timeout=5), 2)
        self.assertEqual(session.snapshot().version, 2)
        self.assertEqual(session.lookup("new.example").action, "block")
        self.assertTrue(all(view.lookup("new.example").action == "allow" for view, _, _ in old_views))

    def test_exceptions_publish_without_rebuilding_and_old_readers_are_released(self):
        session = CatalogSession(self.store)
        old = session.snapshot()
        retained = weakref.ref(old)
        with patch("catalog_snapshot_research.prepare_index", side_effect=AssertionError("rebuilt index")):
            session.add_user_exception("old.example")
        self.assertEqual(session.lookup("old.example").reason, "user_exception")
        self.assertEqual(old.lookup("old.example").action, "block")
        del old
        self.assertIsNone(retained())
        session.activate(self.store.prepare(self.source(2)))
        session.restore_previous()
        self.assertEqual(session.snapshot().version, 1)
        self.assertEqual(session.lookup("old.example").reason, "user_exception")
        self.assertEqual(CatalogSession(self.store).lookup("old.example").reason, "user_exception")
        self.assertEqual(self.store.status(), (2, 1, 2))

    def test_package_overread_is_rejected_before_signature_or_publication(self):
        session = CatalogSession(self.store)
        package = self.source(2)
        manifest = package / "manifest.json"
        manifest.write_bytes(manifest.read_bytes() + b" " * (32 * 1024))
        with patch.object(self.store, "validate", side_effect=AssertionError("verified oversized data")):
            with self.assertRaisesRegex(CatalogError, "budget"):
                self.store.prepare(package)
        self.assertEqual(session.snapshot().version, 1)
        self.baseline_survives()
