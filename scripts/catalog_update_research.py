"""Research-only local catalog storage of authenticated synthetic rules."""

from contextlib import contextmanager, closing
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile

from domain_research import DEFAULT_CATEGORIES, Policy, Rule, SuffixIndex, compile_rules, normalize


SCHEMA = 1
RULES_FORMAT = "synthetic-rules-tsv-1"
RULES_LIMIT = 8 * 1024 * 1024
MANIFEST_LIMIT = 32 * 1024


class CatalogError(ValueError):
    """The catalog cannot safely replace the active one."""


class UpdateCancelled(CatalogError):
    """No changes were committed."""


@dataclass(frozen=True)
class Bundle:
    manifest: bytes
    signature: bytes
    payload: bytes


def check_cancelled(cancelled):
    if cancelled():
        raise UpdateCancelled("catalog update interrupted")


def read_bounded(path, size):
    with path.open("rb") as source:
        content = source.read(size + 1)
    if len(content) > size:
        raise CatalogError(f"catalog input exceeds its budget: {path.name}")
    return content


def openssl_command():
    return os.environ.get("DOMAIN_RESEARCH_OPENSSL") or shutil.which("openssl")


def require_signature(bundle, public_key, openssl):
    if len(bundle.signature) != 64:
        raise CatalogError("invalid Ed25519 signature size")
    with tempfile.TemporaryDirectory(prefix="catalog-signature-") as tmp:
        temporary = Path(tmp)
        message, signature = temporary / "manifest.json", temporary / "manifest.sig"
        message.write_bytes(bundle.manifest)
        signature.write_bytes(bundle.signature)
        process = subprocess.run(
            [openssl, "pkeyutl", "-verify", "-rawin", "-pubin", "-inkey", str(public_key),
             "-sigfile", str(signature), "-in", str(message)],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=10, check=False,
        )
    if process.returncode:
        raise CatalogError("manifest signature not verified against the pinned test key")


def json_object(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise CatalogError("duplicate manifest field")
    return value


def canonical_synthetic_name(name):
    labels = normalize(name)
    return labels is not None and labels[-1] == "example" and ".".join(labels) == name


def decode_rules(payload):
    try:
        if not payload or not payload.endswith(b"\n") or b"\r" in payload:
            raise CatalogError("invalid rules framing")
        rules = []
        for line in payload[:-1].decode("ascii").split("\n"):
            domain, scope, action, category = line.split("\t")
            if not canonical_synthetic_name(domain) or category and category not in DEFAULT_CATEGORIES:
                raise CatalogError("invalid synthetic domain or category")
            rules.append(Rule(domain, scope, action, category or None))
        if len(rules) != len(set(rules)):
            raise CatalogError("duplicate catalog rule")
        list(compile_rules(rules))
        return rules
    except ValueError as error:
        raise CatalogError("invalid synthetic rules") from error


def validate_bundle(bundle, key, openssl):
    if len(bundle.payload) > RULES_LIMIT or len(bundle.manifest) > MANIFEST_LIMIT:
        raise CatalogError("catalog input exceeds its budget")
    require_signature(bundle, key, openssl)
    try:
        manifest = json.loads(bundle.manifest, object_pairs_hook=json_object)
        if set(manifest) != {"schemaVersion", "catalogVersion", "format", "files", "origin"}:
            raise CatalogError("invalid manifest fields")
        if (type(manifest["schemaVersion"]) is not int or manifest["schemaVersion"] != SCHEMA
                or manifest["format"] != RULES_FORMAT):
            raise CatalogError("unsupported catalog schema or format")
        version = manifest["catalogVersion"]
        if type(version) is not int or not 0 < version < 2**63:
            raise CatalogError("invalid catalog version")
        origin = manifest["origin"]
        if (origin["kind"] != "synthetic" or type(origin["seed"]) is not int
                or not isinstance(origin["generator"], str) or not origin["generator"]):
            raise CatalogError("invalid synthetic catalog provenance")
        if set(manifest["files"]) != {"rules.tsv"}:
            raise CatalogError("unexpected catalog files")
        entry = manifest["files"]["rules.tsv"]
        if (set(entry) != {"bytes", "sha256"} or type(entry["bytes"]) is not int
                or entry["bytes"] != len(bundle.payload)
                or entry["sha256"] != hashlib.sha256(bundle.payload).hexdigest()):
            raise CatalogError("catalog payload size or checksum mismatch")
    except (json.JSONDecodeError, UnicodeError, KeyError, TypeError) as error:
        raise CatalogError("malformed catalog manifest") from error
    return version, decode_rules(bundle.payload)


class CatalogStore:
    """One SQLite transaction commits content, last-known-good pointer and remote high-water mark."""

    def __init__(self, database, public_key, openssl):
        if not openssl:
            raise CatalogError("set DOMAIN_RESEARCH_OPENSSL or provide OpenSSL on PATH")
        self.database = database
        self.public_key = public_key
        self.openssl = openssl
        with self.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS snapshot (version INTEGER PRIMARY KEY, manifest BLOB NOT NULL, "
                       "signature BLOB NOT NULL, payload BLOB NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS state (singleton INTEGER PRIMARY KEY CHECK(singleton = 1), "
                       "highest INTEGER NOT NULL, active INTEGER REFERENCES snapshot, previous INTEGER REFERENCES snapshot)")
            db.execute("CREATE TABLE IF NOT EXISTS user_exception (domain TEXT PRIMARY KEY)")
            db.execute("INSERT OR IGNORE INTO state VALUES (1, 0, NULL, NULL)")

    @contextmanager
    def transaction(self, *, write=True):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def validate(self, bundle):
        return validate_bundle(bundle, self.public_key, self.openssl)

    def prepare(self, source, cancelled=lambda: False):
        check_cancelled(cancelled)
        bundle = Bundle(read_bounded(source / "manifest.json", MANIFEST_LIMIT),
                        read_bounded(source / "manifest.sig", 64), read_bounded(source / "rules.tsv", RULES_LIMIT))
        self.validate(bundle)
        check_cancelled(cancelled)
        return bundle

    def activate(self, bundle, cancelled=lambda: False):
        check_cancelled(cancelled)
        version, _ = self.validate(bundle)
        with self.transaction() as db:
            highest, _, _ = self.state(db)
            if version <= highest:
                raise CatalogError("catalog version is at or below the remote high-water mark")
            db.execute("INSERT INTO snapshot VALUES (?, ?, ?, ?)",
                       (version, bundle.manifest, bundle.signature, bundle.payload))
            db.execute("UPDATE state SET highest=?, previous=active, active=? WHERE singleton=1", (version, version))
            db.execute("DELETE FROM snapshot WHERE version NOT IN "
                       "(SELECT active FROM state UNION SELECT previous FROM state WHERE previous IS NOT NULL)")
            check_cancelled(cancelled)
        return version

    def restore_previous(self):
        with self.transaction() as db:
            _, active, previous = self.state(db)
            if previous is None:
                raise CatalogError("no previous validated catalog")
            self.load(db, previous)
            db.execute("UPDATE state SET active=?, previous=? WHERE singleton=1", (previous, active))
        return previous

    @staticmethod
    def state(db):
        return db.execute("SELECT highest, active, previous FROM state WHERE singleton=1").fetchone()

    def status(self):
        with self.transaction(write=False) as db:
            return self.state(db)

    def load(self, db, version):
        fields = db.execute("SELECT manifest, signature, payload FROM snapshot WHERE version=?", (version,)).fetchone()
        if fields is None:
            raise CatalogError("active catalog data missing")
        actual, rules = self.validate(Bundle(*fields))
        if actual != version:
            raise CatalogError("stored version does not match authenticated manifest")
        return rules

    def add_user_exception(self, domain):
        if not canonical_synthetic_name(domain):
            raise CatalogError("invalid synthetic user exception")
        with self.transaction() as db:
            db.execute("INSERT OR IGNORE INTO user_exception VALUES (?)", (domain,))

    def lookup(self, domain):
        with self.transaction(write=False) as db:
            _, active, _ = self.state(db)
            rules = self.load(db, active) if active is not None else []
            rules.extend(Rule(base, "exact", "allow") for base, in db.execute("SELECT domain FROM user_exception"))
        return SuffixIndex(rules, Policy()).lookup(domain)
