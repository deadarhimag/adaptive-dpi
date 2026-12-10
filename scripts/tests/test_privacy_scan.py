import json
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from stat import S_IFLNK
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from evidence_export import export_member, profile_patterns
from privacy_scan import ANDROID_TEST_AVD_LINES, file_id, scan_archive, scan_bytes, scan_candidate, scan_history, scan_index, scan_worktree


class PrivacyScanTest(unittest.TestCase):
    def categories(self, lines, profile=(), name="sample.txt"):
        return {item["category"] for item in scan_bytes(name, lines.encode(), profile_patterns(profile))}

    def repo(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name)
        self.git(folder, "init", "-q")
        return folder

    def git(self, folder, *args):
        subprocess.run(["git", "-C", str(folder), "-c", "user.name=Synthetic Auditor", "-c",
                        "user.email=fixture" + "@" + "example.invalid", *args],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)

    def test_structured_personal_data_without_returning_values(self):
        findings = self.categories("\n".join((
            "phone: " + "+1 202 555 0100", "coordinates: " + "12.3456, 34.5678",
            "IMEI: " + "123456789012345", "android_id: " + "1234deadbeef5678",
            "SSID: " + "DemoHome", "city: " + "DemoDistrict",
            "MAC " + ":".join(("02", "00", "00", "00", "00", "01")),
            "full name: " + "Synthetic Identity", "my " + "carrier tuned the route",
        )))
        self.assertTrue({"phone", "coordinates", "subscriber-identifier", "android-identifier",
                         "device-or-network-identifier", "regional-profile-context", "mac",
                         "personal-identity", "personal-context"} <= findings)

    def test_local_path_and_known_tokens_are_detected(self):
        body = "\n".join(("C" + ":\\Users\\fixture\\repo", "Q" + ":\\workspace\\src",
                          "gh" + "p_" + "X"*36, "-----BEGIN " + "PRIVATE KEY-----",
                          "https://" + "person:" + "password" + chr(64) + "service.example/"))
        self.assertTrue({"home-path", "absolute-local-path", "token", "key", "url-credential"} <= self.categories(body))

    def test_synthetic_and_attribution_controls(self):
        body = "\n".join(("https://developer.android.com/reference", "192.0.2.44", "2001:db8::1",
                          "127.0.0.1", "serial: synthetic-android-a",
                          "fixture" + "@" + "users.noreply.github.com"))
        self.assertEqual(self.categories(body), set())
        self.assertEqual(self.categories("Copyright Test Author <fixture" + chr(64) + "example.invalid>", name="LICENSE"), set())
        self.assertEqual(self.categories("Contact fixture" + chr(64) + "example.invalid"), {"email"})

    def test_fixture_path_exception_is_limited(self):
        address = ".".join(("10", "0", "2", "2"))
        self.assertEqual(self.categories(address, name=".github/scripts/test-diagnostics-on-emulator.sh"), set())
        self.assertEqual(self.categories(address, name="notes.txt"), {"private-network-literal"})
        root = Path(__file__).resolve().parents[2]
        private_address = ".".join(("192", "168", "50", "30")).encode()
        for name, (fingerprint, approved_lines) in ANDROID_TEST_AVD_LINES.items():
            raw = (root / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual(sha256(raw).hexdigest(), fingerprint)
            for number in approved_lines:
                self.assertIn(address.encode(), raw.splitlines()[number - 1])
            for contents in (raw, raw.replace(b"\n", b"\r\n")):
                self.assertEqual(scan_bytes(name, contents, ()), [])
            self.assertEqual(scan_bytes("source/" + name, raw, (), archive_member=True), [])
            private_profile = profile_patterns([address])
            self.assertEqual({row["category"] for row in scan_bytes(name, raw, private_profile)}, {"local-profile"})
            for modified_name, modified in (
                (name + ".bak", raw), ("production/" + name, raw), (name, raw + b"\n"),
                (name, raw.replace(address.encode(), private_address)),
                (name, raw + b"// " + private_address + b"\n"),
            ):
                self.assertIn("private-network-literal", {x["category"] for x in scan_bytes(modified_name, modified, ())})


    def test_profile_unicode_in_json_and_path_outputs_opaque_id(self):
        value = "МеткаПрофиля"
        body = json.dumps({"label": value.upper()})
        self.assertEqual(self.categories(body, (value,), "sample.json"), {"local-profile"})
        name = f"notes/{value}/local.txt"
        identifier = file_id(name, profile_patterns([value]))
        self.assertTrue(identifier.startswith("path-sha256:"))
        self.assertNotIn(value, identifier)

    def test_force_staged_private_path_fails_without_reading_values(self):
        root = self.repo()
        local = root / ".local"
        local.mkdir()
        name = ".local/empty-profile.json"
        (root / name).write_text("[]", encoding="utf-8")
        self.git(root, "add", "-f", "--", name)
        for scan in (scan_worktree, scan_index):
            with self.subTest(scan=scan.__name__):
                result = scan(root, ())
                self.assertEqual(len(result["findings"]), 1)
                finding = result["findings"][0]
                self.assertEqual(finding["category"], "private-local-path")
                self.assertTrue(finding["file"].startswith("path-sha256:"))
                self.assertNotIn(name, json.dumps(result))

    def test_decoded_json_structures_detect_identity_coordinates_and_unicode(self):
        raw = {"outer": [{"phone": "+1 202 555 0100", "coordinates": [12.34, 56.78],
                          "full name": "Synthetic Audit", "ssid": "ИмяСети"}]}
        self.assertEqual(self.categories(json.dumps(raw), name="candidate.json"),
                         {"phone", "coordinates", "personal-identity", "device-or-network-identifier"})

        duplicate = '{"outer":{"field":"placeholder","field":"placeholder"}}'
        self.assertEqual(self.categories(duplicate, name="candidate.json"), {"invalid-json"})

    def test_json_scalar_fields_and_named_coordinates(self):
        raw = {"location": {"lat": "12.3456", "lon": -45.6789},
               "sim": {"subscriber_id": int("123456789012345")},
               "device": {"adbSerial": "Q2", "account_name": "ResearchLogin", "android-id": "1234" + "deadbeef5678"},
               "contact": {"phoneNumber": "+1 202 555 0100", "fullName": "Example Person"}}
        self.assertEqual(self.categories(json.dumps(raw), name="candidate.json"),
                         {"coordinates", "subscriber-identifier", "android-identifier", "device-or-network-identifier",
                          "phone", "personal-identity"})

    def test_xml_attributes_named_properties_and_entity_decoding(self):
        raw = """<record xmlns:diag="urn:fixture">
        <diag:network latitude="12.3456" longitude="-45.6789" />
        <property name="serial" value="&#x51;2" />
        <diag:androidId>1234deadbeef5678</diag:androidId>
        <application fullName="Example Person" />
        <message>&#x4c;ocalProfileMarker</message>
        </record>"""
        self.assertEqual(self.categories(raw, ("LocalProfileMarker",), "record.xml"),
                         {"coordinates", "android-identifier", "device-or-network-identifier",
                          "personal-identity", "local-profile"})

    def test_paths_in_text_and_escaped_structured_values(self):
        windows = "Q" + ":\\workspace\\synthetic\\build.log"
        unc = "\\" * 2 + "example-server" + "\\test-share\\log.txt"
        linux = "/" + "opt" + "/synthetic/build.log"
        mac = "/" + "private" + "/var/" + "tmp/synthetic/build.log"
        for path in (windows, unc, linux, mac):
            with self.subTest(path_kind=(path[:1], path.count("\\"))):
                self.assertEqual(self.categories(path), {"absolute-local-path"})
                self.assertEqual(self.categories(json.dumps({"outputPath": path}), name="paths.json"),
                                 {"absolute-local-path"})
        self.assertEqual(self.categories("https://example.invalid" + mac), set())

    def test_structured_synthetic_values_and_false_coordinates(self):
        fixture = {"serial": "synthetic-a", "username": "[REDACTED]", "hostname": "[LOCAL_HOST]",
                   "points": [{"latitude": 91.1, "longitude": 200.1}, {"lat": True, "lon": 12.3},
                              {"lat": 1.2}, {"lon": 4.5}], "targetPath": "workspace/fixture"}
        self.assertEqual(self.categories(json.dumps(fixture), name="sample.json"), set())
        self.assertEqual(self.categories('<record hostname="[LOCAL_HOST]" serial="fixture-a" />', name="sample.xml"), set())

    def test_invalid_or_unsupported_structured_payloads(self):
        self.assertEqual(self.categories('{"numeric": NaN}', name="bad.json"), {"invalid-json"})
        self.assertEqual(self.categories(r'{"value": "\ud800"}', name="bad.json"), {"invalid-json"})
        self.assertEqual(self.categories("<report>", name="bad.xml"), {"invalid-xml"})
        dtd = "<!" + "DOCTYPE report [<!ENTITY fixture 'value'>]><report>&fixture;</report>"
        self.assertEqual(self.categories(dtd, name="unsafe.xml"), {"unsupported-xml"})

    def test_path_locations_are_opaque_when_unsafe(self):
        names = ("../outside.txt", "records/../outside.txt", "/absolute/item.txt", "records/line\tbreak.txt",
                 "records//alias.txt", "records/aux.txt", "records/item.txt.")
        for name in names:
            with self.subTest(name=name):
                row, = scan_bytes(name, b"public", (), archive_member=True)
                self.assertEqual(row["category"], "sensitive-file-name")
                self.assertTrue(row["file"].startswith("path-sha256:"))

    def test_wrapper_exception_is_bound_to_approved_bytes_at_exact_nonarchive_path(self):
        name = "gradle/wrapper/gradle-wrapper.jar"
        buffer = BytesIO()
        with ZipFile(buffer, "w") as archive:
            archive.writestr("fixture.txt", "synthetic")
        approved = buffer.getvalue()
        with patch("privacy_scan.WRAPPER_JAR_SHA256", sha256(approved).hexdigest(), create=True):
            self.assertEqual(scan_bytes(name, approved, ()), [])
            self.assertEqual(scan_bytes("copy/" + name, approved, ())[0]["category"], "opaque-binary")
            self.assertEqual(scan_bytes(name, approved, (), archive_member=True)[0]["category"], "nested-archive")
            for replacement in (approved[:-1], approved + b"x", b"synthetic plaintext", b""):
                with self.subTest(size=len(replacement)):
                    findings = scan_bytes(name, replacement, ())
                    self.assertEqual([item["category"] for item in findings], ["untrusted-wrapper-jar"])
                    self.assertTrue(all(item["risk"] == "high" for item in findings))

    def test_wrapper_substitution_is_independently_detected_in_worktree_and_index(self):
        folder = self.repo()
        name = "gradle/wrapper/gradle-wrapper.jar"
        file = folder / name
        file.parent.mkdir(parents=True)
        approved = b"\x00synthetic approved fixture"
        file.write_bytes(approved)
        self.git(folder, "add", name)
        with patch("privacy_scan.WRAPPER_JAR_SHA256", sha256(approved).hexdigest(), create=True):
            self.assertEqual(scan_worktree(folder, ())["recognizedBinary"], 1)
            self.assertEqual(scan_index(folder, ())["findings"], [])
            file.write_bytes(approved + b"x")
            result = scan_worktree(folder, ())
            self.assertEqual(result["recognizedBinary"], 0)
            self.assertEqual([item["category"] for item in result["findings"]], ["untrusted-wrapper-jar"])
            self.assertEqual(scan_index(folder, ())["findings"], [])
            self.git(folder, "add", name)
            self.assertEqual([item["category"] for item in scan_index(folder, ())["findings"]], ["untrusted-wrapper-jar"])

    def test_separate_git_index_retains_unpublished_content(self):
        folder = self.repo()
        file = folder / "data.txt"
        file.write_text("temporary-profile-value", encoding="utf-8")
        self.git(folder, "add", "data.txt")
        file.write_text("public rules", encoding="utf-8")
        profile = profile_patterns(["temporary-profile-value"])
        self.assertEqual(scan_worktree(folder, profile)["findings"], [])
        self.assertEqual(scan_index(folder, profile)["findings"][0]["category"], "local-profile")

    def test_history_is_read_only_keeps_old_revisions_and_omits_identity(self):
        folder = self.repo()
        file = folder / "notes.txt"
        file.write_text("test-private-profile", encoding="utf-8")
        self.git(folder, "add", "notes.txt")
        self.git(folder, "commit", "-qm", "first")
        self.git(folder, "tag", "baseline")
        file.write_text("public rules", encoding="utf-8")
        self.git(folder, "commit", "-qam", "second")
        result = scan_history(folder, profile_patterns(["test-private-profile"]))
        self.assertEqual(result["commitCount"], 2)
        data = next(row for row in result["findings"] if row["category"] == "local-profile")
        self.assertEqual(len(data["commits"]), 1)
        self.assertIn("refs/tags/baseline", data["refs"])
        self.assertNotIn("test-private-profile", json.dumps(result))
        self.assertNotIn("Synthetic Auditor", json.dumps(result))

    def test_annotated_tag_identity_and_message_are_audited_without_values(self):
        folder = self.repo()
        self.git(folder, "commit", "--allow-empty", "-qm", "first")
        self.git(folder, "tag", "-am", "fixture-private-tag", "qualified")
        self.git(folder, "tag", "-am", "nested annotation", "alias", "qualified")
        findings = scan_history(folder, profile_patterns(["fixture-private-tag"]))
        self.assertEqual(findings["annotatedTagObjects"], 2)
        self.assertIn("git-tagger-email", {row["category"] for row in findings["findings"]})
        tagged = next(row for row in findings["findings"] if row["category"] == "local-profile")
        self.assertEqual(tagged["refs"], ["refs/tags/alias", "refs/tags/qualified"])
        self.assertNotIn("fixture-private-tag", json.dumps(findings))

    def archive(self, filename, body):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "review.zip"
        item, data = export_member(filename, body.encode(), (), origin="local/input")
        with ZipFile(path, "w") as archive:
            archive.writestr(item["path"], data)
            archive.writestr("manifest.json", json.dumps({"schemaVersion": 2, "files": [item]}))
        return path

    def test_archive_scans_structures_and_rejects_nested_payloads(self):
        clean = self.archive("public/summary.txt", "https://developer.android.com/")
        suspect = self.archive("tests/records.txt", "SSID: " + "DemoWork")
        nested = self.archive("tests/records.zip", "opaque synthetic archive fixture")
        self.assertEqual(scan_archive(clean, (), ())["findings"], [])
        self.assertEqual(scan_archive(suspect, (), ())["findings"][0]["category"], "device-or-network-identifier")
        self.assertEqual(scan_archive(nested, (), ())["findings"][0]["category"], "nested-archive")

    def test_archive_rejects_nonportable_aliases_and_symlinks(self):
        link = ZipInfo("records/latest.txt")
        link.create_system = 3
        link.external_attr = (S_IFLNK | 0o777) << 16
        for name, entry in (("Records/REPORT.txt", "Records/REPORT.txt"), (link.filename, link)):
            with self.subTest(kind=type(entry).__name__):
                path = self.archive("records/report.txt", "public fixture")
                first = export_member("records/report.txt", b"public fixture", (), origin="local/input")
                second = export_member(name, b"public fixture", (), origin="local/input")
                with ZipFile(path, "w") as archive:
                    archive.writestr(first[0]["path"], first[1])
                    archive.writestr(entry, second[1])
                    archive.writestr("manifest.json", json.dumps({"schemaVersion": 2, "files": [first[0], second[0]]}))
                with self.assertRaisesRegex(ValueError, "archive member set"):
                    scan_archive(path, (), ())

    def test_candidate_key_filename_is_blocked_even_when_opaque(self):
        folder = self.repo()
        candidate = folder / "material.pfx"
        candidate.write_bytes(b"\x00")
        self.assertEqual(scan_candidate(candidate, ())["findings"][0]["category"], "key-material-file")
