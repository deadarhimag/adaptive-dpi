"""Проверяет согласованность чтений на одном штатном commit во временной SQLite."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from test_catalog_notices_atomic import FixedFixtureStore, read_active, synthetic_edition
from catalog_update_research import decode_rules


def read_rules(db):
    version, payload = db.execute(
        "SELECT c.version, c.payload FROM state s JOIN snapshot c ON c.version=s.active "
        "WHERE s.singleton=1"
    ).fetchone()
    return version, tuple(decode_rules(payload))


def read_notices(db):
    raw, = db.execute(
        "SELECT c.manifest FROM state s JOIN snapshot c ON c.version=s.active WHERE s.singleton=1"
    ).fetchone()
    manifest = json.loads(raw)
    return manifest["catalogVersion"], manifest["notices"], manifest["rowLinks"]


def components(atomic_read):
    _, _, _, version, rules, notices, links, _ = atomic_read
    return (version, rules), (version, notices, links)


class CatalogReadSnapshotTest(unittest.TestCase):
    def test_split_reads_can_mix_committed_editions_but_one_snapshot_is_coherent(self):
        with tempfile.TemporaryDirectory(prefix="catalog-notices-reader-") as directory:
            root = Path(directory).resolve()
            self.assertEqual(root.parent, Path(tempfile.gettempdir()).resolve())
            database = root / "fixture.sqlite"
            # WAL нужен только здесь, чтобы writer мог сделать commit при открытом reader.
            with closing(sqlite3.connect(database)) as connection:
                self.assertEqual(connection.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
            old, new = synthetic_edition(1), synthetic_edition(2)
            store = FixedFixtureStore(database, (old, new))
            store.activate(old)
            old_rules, old_notices = components(read_active(store))

            with store.transaction(write=False) as first_reader:
                split_rules = read_rules(first_reader)

            with store.transaction(write=False) as stable_reader:
                # Первый SELECT закрепляет снимок этой deferred read transaction.
                stable_rules = read_rules(stable_reader)
                store.activate(new)
                with store.transaction(write=False) as second_reader:
                    split_notices = read_notices(second_reader)
                stable_notices = read_notices(stable_reader)
                new_rules, new_notices = components(read_active(store))

            self.assertEqual((stable_rules, stable_notices), (old_rules, old_notices))
            self.assertEqual((split_rules, split_notices), (old_rules, new_notices))
            self.assertEqual((split_rules[0], split_notices[0]), (1, 2))
            self.assertEqual((new_rules[0], new_notices[0]), (2, 2))
            self.assertNotEqual(old_rules[1], new_rules[1])
            self.assertNotEqual(old_notices[1:], new_notices[1:])
        self.assertFalse(root.exists(), "temporary database or SQLite sidecar was retained")


if __name__ == "__main__":
    unittest.main(verbosity=2)
