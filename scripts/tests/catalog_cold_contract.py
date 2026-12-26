"""Host witness for the 1C cold-catalog contract. Uses the pinned research fixture."""
from contextlib import closing
from hashlib import sha1, sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

BLOBS = {
    "scripts/domain_research.py": "d7f0250f654110a1468cb529a710cbde2709228e",
    "scripts/catalog_update_research.py": "cb5a58f2e7a000ed2eb480f8645fcbb415874c02",
    "scripts/tests/test_catalog_notices_atomic.py": "4f7ccc97126c2fe55d073583cc7c25a88df7f3c1",
}
CONTROL = "edition-2.example"
RULES = {v: f"edition-{v}.example\texact\tblock\tads\n" for v in (1, 2)}
REJECTION = "incompatible fixture schema"


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def verify_inputs(root):
    for name, blob in BLOBS.items():
        data = (root / name).read_bytes().replace(b"\r\n", b"\n")
        digest = sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        require(digest == blob, f"unexpected research blob: {name}")


def child(root, mode, database):
    sys.path.insert(0, str(root / "scripts" / "tests"))
    from test_catalog_notices_atomic import json_bytes, synthetic_edition
    from catalog_update_research import Bundle, CatalogError, CatalogStore, SCHEMA, decode_rules
    from domain_research import Policy, Rule, SuffixIndex

    class ClosedFixtureStore(CatalogStore):
        def validate(self, bundle):
            if json.loads(bundle.manifest).get("schemaVersion", SCHEMA) != SCHEMA:
                raise CatalogError(REJECTION)
            return super().validate(bundle)

    if mode.startswith("seed"):
        from test_catalog_notices_atomic import FixedFixtureStore
        editions = [synthetic_edition(1), synthetic_edition(2)]
        store = FixedFixtureStore(database, editions)
        if mode == "seed-v1":
            store.activate(editions[0])
            store.add_user_exception("retained.example")
        else:
            store.activate(editions[1])
        return {"pid": os.getpid()}

    if mode == "reject":
        class RejectionProbe(ClosedFixtureStore):
            def transaction(self, *, write=True):
                raise AssertionError("admission reached the persistence boundary")

        # Reuse activate without initializing storage in the rejecting process.
        store = RejectionProbe.__new__(RejectionProbe)
        v3 = synthetic_edition(3)
        manifest = json.loads(v3.manifest)
        manifest["schemaVersion"] = SCHEMA + 1
        db_before = database.read_bytes()
        try:
            store.activate(Bundle(json_bytes(manifest), v3.signature, v3.payload))
        except CatalogError as exc:
            require(str(exc) == REJECTION, str(exc))
        else:
            raise AssertionError("incompatible candidate was accepted")
        require(database.read_bytes() == db_before, "rejection changed durable bytes")
        return {"pid": os.getpid(), "reason": REJECTION, "write_entered": False, "bytes_unchanged": True}

    # Fresh process reads actual saved bytes. It has no writer instance or fixture fallback.
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        highest, active, previous, version, manifest, payload = db.execute(
            "SELECT s.highest,s.active,s.previous,c.version,c.manifest,c.payload "
            "FROM state s JOIN snapshot c ON c.version=s.active WHERE s.singleton=1"
        ).fetchone()
        versions = [row[0] for row in db.execute("SELECT version FROM snapshot ORDER BY version")]
        exceptions = [row[0] for row in db.execute("SELECT domain FROM user_exception ORDER BY domain")]
    meta = json.loads(manifest)
    require(active == version == meta["catalogVersion"], "version is inconsistent")
    rules = decode_rules(payload)
    index = SuffixIndex(rules + [Rule(name, "exact", "allow") for name in exceptions], Policy())
    return {"pid": os.getpid(), "edition": {
        "version": version, "highest": highest, "previous": previous, "versions": versions,
        "rules": payload.decode("ascii"), "sha256": sha256(payload).hexdigest(),
        "decision": index.lookup(CONTROL).action, "notices": meta["notices"],
        "links": meta["rowLinks"], "exceptions": exceptions,
    }}


def expected(version):
    rules = RULES[version]
    digest = sha256(rules.encode()).hexdigest()
    prefix = f"https://metadata-{version}.example"
    source = f"source-{version}"
    return {
        "version": version, "highest": version, "previous": 1 if version == 2 else None,
        "versions": list(range(1, version + 1)), "rules": rules, "sha256": digest,
        "decision": "block" if version == 2 else "allow", "exceptions": ["retained.example"],
        "notices": [{"id": source, "url": f"{prefix}/terms", "documentationLicense": None,
                     "scope": f"Synthetic notice {version}"}],
        "links": [{"row": 1, "rowSha256": digest, "sourcePolicyIds": [source],
                   "evidence": [{"url": f"{prefix}/source", "locator": f"Fixture {version}",
                                 "lastUpdated": None}]}],
    }


def compare(actual, reference):
    require(actual.keys() == reference.keys(), "observation fields")
    for field in reference:
        require(actual[field] == reference[field], f"mismatch: {field}")


def run(root):
    verify_inputs(root)
    with tempfile.TemporaryDirectory(prefix="1c-catalog-cold-") as directory:
        database = Path(directory).resolve() / "catalog.sqlite"

        def run_child(mode):
            command = [sys.executable, "-B", "-X", "utf8", __file__, str(root), mode, str(database)]
            result = json.loads(subprocess.check_output(command))
            print(mode, json.dumps(result, sort_keys=True))
            return result

        v1_writer = run_child("seed-v1")
        v1 = run_child("read-v1")
        require(v1["pid"] != v1_writer["pid"], "V1 did not reopen in a new process")
        compare(v1["edition"], expected(1))
        v2_writer = run_child("seed-v2")
        v2 = run_child("read-v2")
        require(v2["pid"] != v2_writer["pid"], "V2 did not reopen in a new process")
        compare(v2["edition"], expected(2))
        refusal = run_child("reject")
        reopened = run_child("read-after-refusal")
        require(reopened["pid"] != refusal["pid"], "refused state reopened in the same process")
        compare(reopened["edition"], expected(2))
        compare(reopened["edition"], v2["edition"])
        for field in ("sha256", "notices"):
            changed = reopened["edition"] | {field: expected(1)[field]}
            try:
                compare(changed, expected(2))
            except ValueError as exc:
                require(str(exc) == f"mismatch: {field}", str(exc))
                print(f"PASS changed only {field}: rejected")
            else:
                raise AssertionError(f"unnoticed mutation: {field}")
    require(not Path(directory).exists(), "temporary database retained")
    print(f"PASS Python {sys.version.split()[0]} SQLite {sqlite3.sqlite_version}: cold V1/V2, pre-write refusal, cold V2 unchanged, cleanup")


if __name__ == "__main__":
    if len(sys.argv) not in (2, 4):
        raise SystemExit("usage: python -B catalog_cold_contract.py RESEARCH_CHECKOUT")
    root = Path(sys.argv[1]).resolve()
    if len(sys.argv) == 4:
        print(json.dumps(child(root, sys.argv[2], Path(sys.argv[3]))))
    else:
        run(root)
