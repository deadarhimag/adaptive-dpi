"""Изолированный SQLite-контроль согласованного снимка каталога."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from catalog_update_research import Bundle, CatalogError, CatalogStore, UpdateCancelled, decode_rules


def json_bytes(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def synthetic_edition(version):
    name = f"edition-{version}.example"
    payload = f"{name}\texact\tblock\tads\n".encode("ascii")
    source_id = f"source-{version}"
    notice = {"id": source_id, "url": f"https://metadata-{version}.example/terms",
              "documentationLicense": None, "scope": f"Synthetic notice {version}"}
    row = {"row": 1, "rowSha256": hashlib.sha256(payload).hexdigest(), "sourcePolicyIds": [source_id],
           "evidence": [{"url": f"https://metadata-{version}.example/source",
                         "locator": f"Fixture {version}", "lastUpdated": None}]}
    manifest = {"catalogVersion": version, "notices": [notice], "rowLinks": [row]}
    return Bundle(json_bytes(manifest), b"", payload)


class FixedFixtureStore(CatalogStore):
    """Хранилище без допуска по подписи: концы входа заданы только данным тестом."""

    def __init__(self, database, editions):
        self._fixed = {bundle: index for index, bundle in enumerate(editions, start=1)}
        super().__init__(database, public_key=None, openssl="unused-in-fixed-fixture")

    def validate(self, bundle):
        # Допускаются только полные байты двух синтетических комплектов.
        if bundle not in self._fixed:
            raise CatalogError("outside the closed synthetic fixture")
        return self._fixed[bundle], decode_rules(bundle.payload)


def read_active(store):
    """Читает активный кортеж в одной транзакции без обращения к входным фикстурам."""
    with store.transaction(write=False) as db:
        row = db.execute(
            "SELECT s.highest, s.active, s.previous, c.version, c.manifest, c.payload "
            "FROM state s JOIN snapshot c ON c.version=s.active WHERE s.singleton=1"
        ).fetchone()
        if row is None:
            raise CatalogError("active edition tuple missing")
        highest, active, previous, stored_version, manifest, payload = row
        stored = json.loads(manifest)
        if not isinstance(stored, dict):
            raise CatalogError("active edition manifest missing")
        rules = tuple(decode_rules(payload))
        notices, links = stored.get("notices"), stored.get("rowLinks")
        valid = (active == stored_version == stored.get("catalogVersion")
                 and isinstance(notices, list) and len(notices) == 1 and isinstance(notices[0], dict)
                 and all(key in notices[0] for key in ("id", "url", "documentationLicense", "scope"))
                 and isinstance(links, list) and len(links) == len(rules) == 1 and isinstance(links[0], dict)
                 and links[0].get("row") == 1
                 and links[0].get("rowSha256") == hashlib.sha256(payload).hexdigest()
                 and links[0].get("sourcePolicyIds") == [notices[0]["id"]]
                 and bool(links[0].get("evidence")))
        if not valid:
            raise CatalogError("active edition has inconsistent version, rules or notice links")
        versions = tuple(item[0] for item in db.execute("SELECT version FROM snapshot ORDER BY version"))
        return (highest, active, previous, stored["catalogVersion"], rules, notices, links, versions)


def expected_view(bundle, highest, version, previous, versions):
    # Оракул сравнивает полное содержимое, не одно присутствие строки или поля.
    metadata = json.loads(bundle.manifest)
    return (highest, version, previous, metadata["catalogVersion"], tuple(decode_rules(bundle.payload)),
            metadata["notices"], metadata["rowLinks"], versions)


class CatalogNoticePublicationTest(unittest.TestCase):
    def test_failed_local_publish_and_reopen_keep_one_noticed_generation(self):
        editions = synthetic_edition(1), synthetic_edition(2)
        expected_old = expected_view(editions[0], 1, 1, None, (1,))
        expected_new = expected_view(editions[1], 2, 2, 1, (1, 2))
        self.assertNotEqual(expected_old[4], expected_new[4])
        self.assertNotEqual(expected_old[5], expected_new[5])
        self.assertNotEqual(expected_old[6], expected_new[6])

        with tempfile.TemporaryDirectory(prefix="catalog-notices-sqlite-") as directory:
            root = Path(directory).resolve()
            self.assertEqual(root.parent, Path(tempfile.gettempdir()).resolve())
            database = root / "fixture.sqlite"
            writer = FixedFixtureStore(database, editions)
            writer.activate(editions[0])
            observations = []

            def cancel_before_commit():
                observations.append(read_active(writer))
                # Первая проверка до записи, вторая после SQL writes, но до commit.
                return len(observations) == 2

            with self.assertRaises(UpdateCancelled):
                writer.activate(editions[1], cancelled=cancel_before_commit)
            self.assertEqual(observations, [expected_old, expected_old])
            self.assertEqual(read_active(writer), expected_old)

            reopened = FixedFixtureStore(database, editions)
            self.assertEqual(read_active(reopened), expected_old)

            # Положительный контроль отличает сохранение нового паспорта от no-op.
            reopened.activate(editions[1])
            checked = FixedFixtureStore(database, editions)
            self.assertEqual(read_active(checked), expected_new)

            # Паспорта другой версии не образуют согласованный кортеж.
            mixed = json.loads(editions[1].manifest)
            mixed["notices"] = json.loads(editions[0].manifest)["notices"]
            with checked.transaction() as db:
                db.execute("UPDATE snapshot SET manifest=? WHERE version=2", (json_bytes(mixed),))
            with self.assertRaisesRegex(CatalogError, "inconsistent version, rules or notice links"):
                read_active(FixedFixtureStore(database, editions))
        self.assertFalse(root.exists(), "temporary database or SQLite sidecar was retained")


if __name__ == "__main__":
    unittest.main(verbosity=2)
