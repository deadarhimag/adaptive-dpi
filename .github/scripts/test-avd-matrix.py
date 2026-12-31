"""Различающие синтетические контроли AVM01 без Gradle, Android и сети."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from runpy import run_path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree as ET


SCRIPTS = Path(__file__).resolve().parent
CHECKER = SCRIPTS / "verify-avd-matrix.py"
VERIFY = run_path(str(CHECKER))["verify_matrix"]


def synthetic_summaries(directory):
    base = run_path(str(SCRIPTS / "verify-android-test-results.py"))
    suite = ET.Element("testsuite")
    for selector in base["selected_methods"]():
        classname, method = selector.split("#")
        ET.SubElement(suite, "testcase", classname=classname, name=method)
    ET.ElementTree(suite).write(directory / "TEST-Basic.xml", encoding="utf-8")
    consent = directory / "consent.log"
    consent.write_text(
        f"INSTRUMENTATION_STATUS: class={base['CONSENT_CLASS']}\n"
        f"INSTRUMENTATION_STATUS: test={base['CONSENT_METHOD']}\n"
        "INSTRUMENTATION_STATUS_CODE: 1\nINSTRUMENTATION_STATUS_CODE: 0\n"
        "OK (1 test)\nINSTRUMENTATION_CODE: -1\n", encoding="utf-8")
    extended = run_path(str(SCRIPTS / "verify-extended-transport-results.py"))
    report = directory / "extended.xml"
    extended["write_junit"](report, dict.fromkeys(sorted(extended["TESTS"]), 0), None)
    return {"basic": base["verify"](directory, consent), "extended": extended["verify_junit"](report)}


class AvdMatrixTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.path = self.directory / "matrix.json"
        self.identity = {"revision": "a" * 40, "tree": "b" * 40, "runId": 17, "runAttempt": 2,
                         "appSha256": "c" * 64, "androidTestSha256": "d" * 64}
        self.matrix = {"schemaVersion": 1, "identity": self.identity, "receipts": {}}
        self.summaries = synthetic_summaries(self.directory)
        self.receipts = {}
        self.image_evidence = {
            "api": 37, "abi": "x86_64", "checkedAt": "2000-01-01T00:00:00Z",
            "catalogs": [{"source": "https://dl.google.com/android/repository/sys-img/android/sys-img2-3.xml",
                          "sha256": "e" * 64}],
            "status": "available", "image": "system-images;android-37;default;x86_64",
        }
        self.save_image_evidence()
        for slot in ("29-basic", "34-basic", "34-extended", "36-basic", "37-basic"):
            api, suite = slot.split("-")
            self.receipts[slot] = {
                "api": int(api), "image": f"system-images;android-{api};default;x86_64", "suite": suite,
                "variant": "debug", "identity": self.identity, "result": self.summaries[suite], "outcome": "success",
            }
            self.save_receipt(slot)

    def write(self, name, data):
        payload = (json.dumps(data) + "\n").encode()
        (self.directory / name).write_bytes(payload)
        return sha256(payload).hexdigest()

    def save_receipt(self, slot, **fields):
        self.matrix["receipts"][slot] = self.write(f"{slot}.json", {**self.receipts[slot], **fields})

    def save_image_evidence(self, **fields):
        self.matrix["api37ImageSha256"] = self.write("api37-image.json", {**self.image_evidence, **fields})

    def verify(self):
        self.write(self.path.name, self.matrix)
        return VERIFY(self.path, SCRIPTS)

    def test_full_matrix(self):
        result = self.verify()
        self.assertEqual({slot: receipt["executed"] for slot, receipt in result["receipts"].items()},
                         {"29-basic": 46, "34-basic": 46, "34-extended": 8, "36-basic": 46, "37-basic": 46})
        self.assertEqual(result["identity"], self.identity)
        self.assertEqual(result["api37Image"]["status"], "available")

    def test_each_required_api_must_have_basic_receipt(self):
        for slot in ("29-basic", "34-basic", "36-basic"):
            with self.subTest(slot=slot):
                digest = self.matrix["receipts"].pop(slot)
                with self.assertRaisesRegex(ValueError, f"отсутствуют.*{slot}"):
                    self.verify()
                self.matrix["receipts"][slot] = digest

    def test_api_and_image_match_slot(self):
        for fields in ({"api": 36}, {"api": "29"}, {"image": "system-images;android-36;default;x86_64"}):
            with self.subTest(fields=fields):
                self.save_receipt("29-basic", **fields)
                with self.assertRaisesRegex(ValueError, "29-basic: неверная идентичность API"):
                    self.verify()

    def test_variant_and_suite_match_slot(self):
        for fields in ({"variant": "release"}, {"suite": "extended"}):
            with self.subTest(fields=fields):
                self.save_receipt("29-basic", **fields)
                with self.assertRaisesRegex(ValueError, "29-basic: неверная идентичность варианта или набора"):
                    self.verify()

    def test_mixed_revision_tree_run_attempt_and_apk_are_distinct(self):
        changes = {"revision": "f" * 40, "tree": "f" * 40, "runId": 18, "runAttempt": 1,
                   "appSha256": "f" * 64, "androidTestSha256": "f" * 64}
        for key, value in changes.items():
            with self.subTest(key=key):
                self.save_receipt("36-basic", identity={**self.identity, key: value})
                with self.assertRaisesRegex(ValueError, f"36-basic: расходится {key}"):
                    self.verify()

    def test_api34_extended_receipt_is_required(self):
        self.matrix["receipts"].pop("34-extended")
        with self.assertRaisesRegex(ValueError, "отсутствуют.*34-extended"):
            self.verify()

    def test_partial_or_foreign_suite_cannot_be_counted(self):
        result = deepcopy(self.summaries["extended"])
        result["tests"][0] = "unexpectedMethod"
        for invalid in (result, self.summaries["basic"], {**self.summaries["extended"], "skipped": 1}):
            with self.subTest(invalid=invalid):
                self.save_receipt("34-extended", result=invalid)
                with self.assertRaisesRegex(ValueError, "34-extended: итог набора"):
                    self.verify()

    def test_api37_is_required_when_official_image_is_available(self):
        self.matrix["receipts"].pop("37-basic")
        with self.assertRaisesRegex(ValueError, "отсутствуют.*37-basic"):
            self.verify()

    def test_positive_extended_summary_does_not_override_unsuccessful_step(self):
        for outcome in ("failure", "cancelled", None):
            with self.subTest(outcome=outcome):
                self.save_receipt("34-extended", outcome=outcome)
                with self.assertRaisesRegex(ValueError, "34-extended: нет успешного итога всего шага"):
                    self.verify()

    def test_api37_can_be_absent_with_official_negative_input(self):
        self.matrix["receipts"].pop("37-basic")
        self.save_image_evidence(status="unavailable", image=None, coverage="all-compatible-official-images")
        result = self.verify()
        self.assertNotIn("37-basic", result["receipts"])
        self.assertEqual(result["api37Image"]["status"], "unavailable")

    def test_api37_absence_without_official_input_is_rejected(self):
        self.matrix["receipts"].pop("37-basic")
        for fields, error in (
            ({"status": "unknown", "image": None}, "не определена"),
            ({"status": "unavailable", "image": None,
              "catalogs": [{"source": "https://example.org/catalog.xml", "sha256": "e" * 64}]}, "официальному каталогу"),
            ({"status": "unavailable", "image": None, "abi": "arm64-v8a"}, "Неверный профиль"),
            ({"status": "unavailable", "image": None, "coverage": "partial"}, "не определена"),
            ({"status": "unavailable", "image": None}, "не определена"),
        ):
            with self.subTest(fields=fields):
                self.save_image_evidence(**fields)
                with self.assertRaisesRegex(ValueError, error):
                    self.verify()
        del self.matrix["api37ImageSha256"]
        with self.assertRaisesRegex(ValueError, "Нужна привязка"):
            self.verify()

    def test_api37_receipt_must_use_the_witnessed_image(self):
        self.save_receipt("37-basic", image="system-images;android-37;google_apis;x86_64")
        with self.assertRaisesRegex(ValueError, "37-basic: неверная идентичность API или образа"):
            self.verify()

    def test_api37_accepts_only_the_documented_decimal_target(self):
        image = "system-images;android-37.0;google_apis_ps16k;x86_64"
        self.save_image_evidence(image=image)
        self.save_receipt("37-basic", image=image)
        self.assertEqual(self.verify()["receipts"]["37-basic"]["image"], image)

        for different in ("android-37.1", "android-37.00", "android-37.0-preview", "android-36.0"):
            with self.subTest(target=different):
                foreign = image.replace("android-37.0", different)
                self.save_image_evidence(image=foreign)
                self.save_receipt("37-basic", image=foreign)
                with self.assertRaisesRegex(ValueError, "Доступность официального образа API 37 не определена"):
                    self.verify()

        self.save_image_evidence(image=image)
        for foreign in (image.replace("x86_64", "arm64-v8a"),
                        image.replace("google_apis_ps16k", "google_apis"),
                        image.replace("android-37.0", "android-37")):
            with self.subTest(receipt=foreign):
                self.save_receipt("37-basic", image=foreign)
                with self.assertRaisesRegex(ValueError, "37-basic: неверная идентичность API или образа"):
                    self.verify()

    def test_api37_positive_receipt_conflicts_with_negative_input(self):
        self.save_image_evidence(status="unavailable", image=None, coverage="all-compatible-official-images")
        with self.assertRaisesRegex(ValueError, "лишние.*37-basic"):
            self.verify()

    def test_digest_mismatch_in_either_input_is_rejected(self):
        for filename in ("34-extended.json", "api37-image.json"):
            with self.subTest(filename=filename):
                path = self.directory / filename
                original = path.read_bytes()
                path.write_bytes(original + b" ")
                with self.assertRaisesRegex(ValueError, f"{filename}: SHA-256"):
                    self.verify()
                path.write_bytes(original)

    def test_duplicate_matrix_key_is_rejected(self):
        self.verify()
        path = self.path
        path.write_text('{"schemaVersion":2,' + path.read_text(encoding="utf-8")[1:], encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Повтор поля JSON"):
            VERIFY(path, SCRIPTS)

    def test_cli_reports_success_or_nonzero_without_summary(self):
        self.verify()
        command = [sys.executable, "-X", "utf8", "-B", str(CHECKER), str(self.path)]
        good = subprocess.run(command, capture_output=True, encoding="utf-8", check=True)
        self.assertEqual(len(json.loads(good.stdout)["receipts"]), 5)
        self.matrix["receipts"].pop("34-extended")
        self.write(self.path.name, self.matrix)
        bad = subprocess.run(command, capture_output=True, encoding="utf-8")
        self.assertEqual(bad.returncode, 1)
        self.assertFalse(bad.stdout)
        self.assertIn("34-extended", bad.stderr)


if __name__ == "__main__":
    unittest.main()
