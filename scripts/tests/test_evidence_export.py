import json
from pathlib import Path
import sys
import tempfile
import unittest
import warnings
from zipfile import ZipFile, ZipInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from evidence_export import digest, export_member, identity, load_private_profile, profile_patterns, verify_export


PROFILE = ["IdentityFixture"]
LINT = (b'<issues format="6"><issue id="One" severity="Warning">'
        b'<location file="' + b"C" + b":/Us" + b'ers/IdentityFixture/fixture/file.kt"/></issue></issues>')


class EvidenceExportTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.archive = self.root / "evidence.zip"

    def member(self, check="lint"):
        return export_member(f"evidence/{digest(LINT)}.xml", LINT, profile_patterns(PROFILE),
                             origin="local/lint.xml", check=check)

    def zip(self, member, *, files=None, extra=None):
        record, data = member
        with ZipFile(self.archive, "w") as archive:
            archive.writestr(record["path"], data)
            archive.writestr("manifest.json", json.dumps({"schemaVersion": 2, "files": files or [record]}))
            if extra:
                archive.writestr(*extra)

    def test_export_commits_own_name_hash_and_scope_without_local_original(self):
        record, sanitized = self.member()
        self.assertIn(digest(sanitized), record["path"])
        self.assertNotIn(digest(LINT), record["path"])
        self.assertEqual(record["original"], identity(LINT))
        self.assertEqual(record["relation"], "redacted")
        self.assertTrue(record["limitation"])
        self.zip((record, sanitized))
        result = verify_export(self.archive, private_values=PROFILE)
        self.assertEqual((result["originalsVerified"], result["originalsUnavailable"]), (0, 1))
        self.assertEqual(result["redacted"], 1)
        self.assertEqual(result["lint"][0]["severities"], {"Warning": 1})
        self.assertTrue(result["lint"][0]["policyPassed"])

    def test_local_proof_matches_original_without_mutating_its_bytes(self):
        local = self.root / "lint.xml"
        local.write_bytes(LINT)
        self.zip(self.member())
        verified = verify_export(self.archive, private_values=PROFILE, originals={"local/lint.xml": local})
        self.assertEqual(verified["originalsVerified"], 1)
        self.assertEqual(local.read_bytes(), LINT)
        local.write_bytes(LINT + b"\n")
        with self.assertRaisesRegex(ValueError, "local original"):
            verify_export(self.archive, originals={"local/lint.xml": local})

    def test_changed_export_bytes_rejected_even_with_valid_zip_crc(self):
        record, sanitized = self.member()
        self.zip((record, sanitized.replace(b"Warning", b"Fatal  ")))
        with self.assertRaisesRegex(ValueError, "export hash or size"):
            verify_export(self.archive)

    def test_privacy_scan_catches_private_data_in_payload_and_manifest(self):
        record, sanitized = self.member()
        # A coherent manifest with the original bytes still fails the privacy scan.
        record.update(identity(LINT), relation="identical", limitation=None)
        self.zip((record, LINT))
        with self.assertRaisesRegex(ValueError, "privacy scan"):
            verify_export(self.archive, private_values=PROFILE)
        record, sanitized = self.member()
        record["origin"] = "notes/IdentityFixture.xml"
        self.zip((record, sanitized))
        with self.assertRaisesRegex(ValueError, "privacy scan"):
            verify_export(self.archive, private_values=PROFILE)

    def test_required_profile_rejects_missing_and_empty_files(self):
        path = self.root / "private-values.json"
        self.assertEqual(load_private_profile(path), [])
        with self.assertRaises(FileNotFoundError):
            load_private_profile(path, required=True)
        path.write_text("[]", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "empty"):
            load_private_profile(path, required=True)
        path.write_text(json.dumps(PROFILE), encoding="utf-8")
        self.assertEqual(load_private_profile(path, required=True), PROFILE)

    def test_export_rejects_private_member_or_origin_even_if_empty(self):
        with self.assertRaisesRegex(ValueError, "private local"):
            export_member(".local/profile.json", b"[]", (), origin="fixture.json")
        record, data = self.member()
        record["path"] = "source/.LOCAL/profile.xml"
        self.zip((record, data))
        with self.assertRaisesRegex(ValueError, "invalid archive member set"):
            verify_export(self.archive)
        record, data = self.member()
        record["origin"] = ".local/example.xml"
        self.zip((record, data))
        with self.assertRaisesRegex(ValueError, "private local"):
            verify_export(self.archive)

    def test_semantics_detect_attempt_to_scrub_a_required_lint_field(self):
        with self.assertRaisesRegex(ValueError, "lint XML"):
            export_member("lint.xml", LINT, profile_patterns(["Warning"]), origin="local/lint.xml", check="lint")

    def test_duplicate_and_unmanifested_names_fail_closed(self):
        record, sanitized = self.member()
        self.zip((record, sanitized), extra=("hidden.txt", b"unmanifested"))
        with self.assertRaisesRegex(ValueError, "exact archive"):
            verify_export(self.archive)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            self.zip((record, sanitized), extra=(record["path"], sanitized))
        with self.assertRaisesRegex(ValueError, "invalid archive member"):
            verify_export(self.archive)

    def test_original_named_as_the_unchanged_export_is_rejected(self):
        record, sanitized = self.member()
        record["path"] = f"evidence/{digest(LINT)}.xml"
        self.zip((record, sanitized))
        with self.assertRaisesRegex(ValueError, "original/export relationship"):
            verify_export(self.archive)

    def test_lint_policy_is_recomputed_independently_of_archive_claims(self):
        bad = LINT.replace(b"Warning", b"Error")
        member = export_member("lint.xml", bad, profile_patterns(PROFILE), origin="local/lint.xml", check="lint")
        member[0]["claimedPassing"] = True
        self.zip(member)
        result = verify_export(self.archive)
        self.assertFalse(result["lint"][0]["policyPassed"])
        self.assertEqual(result["lint"][0]["severities"], {"Error": 1})

    def test_container_rejects_archive_comment_extra_and_appended_bytes(self):
        record, data = self.member()
        for variant in ("comment", "extra", "append", "prefix"):
            with self.subTest(variant=variant), ZipFile(self.archive, "w") as archive:
                member = ZipInfo(record["path"])
                if variant == "comment":
                    archive.comment = b"IdentityFixture"
                elif variant == "extra":
                    member.extra = b"\x77\x77\x04\x00fake"
                archive.writestr(member, data)
                archive.writestr("manifest.json", json.dumps({"schemaVersion": 2, "files": [record]}))
            if variant == "append":
                self.archive.write_bytes(self.archive.read_bytes() + b"IdentityFixture")
            elif variant == "prefix":
                self.archive.write_bytes(b"IdentityFixture" + self.archive.read_bytes())
            with self.subTest(variant=variant), self.assertRaisesRegex(ValueError, "ZIP"):
                verify_export(self.archive)

    def test_replay_rejects_forged_redaction_with_the_same_lint_counts(self):
        local = self.root / "lint.xml"
        local.write_bytes(LINT)
        record, sanitized = self.member()
        changed = sanitized.replace(b'id="One"', b'id="Two"')
        record.update(identity(changed), path=f"evidence/{digest(changed)}.xml")
        self.zip((record, changed))
        self.assertEqual(verify_export(self.archive)["originalsVerified"], 0)
        with self.assertRaisesRegex(ValueError, "local original"):
            verify_export(self.archive, private_values=PROFILE, originals={"local/lint.xml": local})

    def test_xml_quotes_and_unicode_profile_are_redacted_and_unsafe_original_rejected(self):
        source = "<testsuite hostname='SyntheticHost'>МАРКЕР</testsuite>".encode()
        member = export_member("sample.xml", source, profile_patterns(["Маркер"]), origin="local/sample.xml")
        self.assertEqual(member[1], b"<testsuite hostname='[LOCAL_HOST]'>[REDACTED]</testsuite>")
        self.zip(member)
        self.assertEqual(verify_export(self.archive)["redacted"], 1)
        member[0].update(identity(source), relation="identical", limitation=None)
        self.zip((member[0], source))
        with self.assertRaisesRegex(ValueError, "xml-hostname"):
            verify_export(self.archive)
        with self.assertRaisesRegex(ValueError, "profile"):
            verify_export(self.archive, private_values=["Маркер"])
