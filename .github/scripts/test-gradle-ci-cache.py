import importlib.util
from pathlib import Path
import tempfile
import unittest
from xml.etree import ElementTree as ET


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(file))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


android = load("android", "verify-android-test-results.py")
layout = load("layout", "verify-gradle-cache-layout.py")
PROPERTIES = Path(__file__).parents[2] / "gradle/wrapper/gradle-wrapper.properties"


class CacheReadyTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.suite = ET.Element("testsuite", tests="46", errors="0", skipped="0", failures="0")
        for selected in android.selected_methods():
            klass, method = selected.split("#")
            ET.SubElement(self.suite, "testcase", classname=klass, name=method)
        self.consent = self.root / "consent.log"
        self.release = self.root / "release.txt"
        self.consent.write_text(
            f"INSTRUMENTATION_STATUS: class={android.CONSENT_CLASS}\n"
            f"INSTRUMENTATION_STATUS: test={android.CONSENT_METHOD}\n"
            "INSTRUMENTATION_STATUS_CODE: 1\nINSTRUMENTATION_STATUS_CODE: 0\n"
            "OK (1 test)\nINSTRUMENTATION_CODE: -1\n", encoding="utf-8"
        )

    def write(self):
        ET.ElementTree(self.suite).write(self.root / "TEST-base.xml")

    def cache_ready(self, outcome="success", *, cleanup=0):
        status = 1 if outcome == "failure" else 0
        self.release.write_text(f"test_status {status}\nFIXTURE_RELEASE closed\navd absent\n"
                                f"cleanup_status {cleanup}\n", encoding="utf-8")
        return android.verify_cache_ready(self.root, self.release, outcome)

    def test_completed_success_qualifies_and_can_seed_cache(self):
        self.write()
        self.assertEqual(self.cache_ready(), 46)
        self.assertEqual(android.verify(self.root, self.consent)["executed"], 47)

    def test_assertion_failure_can_seed_cache_but_fails_qualification(self):
        self.suite.set("failures", "1")
        failure = ET.SubElement(self.suite[0], "failure")
        for header in ("java.lang.AssertionError: controlled failure", "junit.framework.AssertionFailedError"):
            with self.subTest(header=header):
                failure.text = header + "\n\tat test.example.Probe.check(Probe.kt:42)"
                self.write()
                self.assertEqual(self.cache_ready("failure"), 46)
                with self.assertRaises(ValueError):
                    android.verify(self.root, self.consent)

    def test_non_assertion_failure_rejects_seed(self):
        self.suite.set("failures", "1")
        ET.SubElement(self.suite[0], "failure").text = "java.io.IOException: device disconnected"
        self.write()
        with self.assertRaisesRegex(ValueError, "assertion failure"):
            self.cache_ready("failure")

    def test_assertion_class_prefix_rejects_seed(self):
        self.suite.set("failures", "1")
        failure = ET.SubElement(self.suite[0], "failure")
        for exception_class in ("java.lang.AssertionErrorFake", "junit.framework.AssertionFailedErrorFake"):
            with self.subTest(exception_class=exception_class):
                failure.text = exception_class + ": controlled failure"
                self.write()
                with self.assertRaisesRegex(ValueError, "assertion failure"):
                    self.cache_ready("failure")

    def test_missing_and_wrong_catalog_cannot_seed(self):
        with self.assertRaises(ValueError):
            self.cache_ready()
        first_method = self.suite[0].get("name")
        self.suite[0].set("name", "unexpectedMethod")
        self.write()
        with self.assertRaises(ValueError):
            self.cache_ready()
        self.suite[0].set("name", first_method)
        summary = next(case for case in self.suite
                       if case.get("name") == "vpnJournalSummarySeparatesMeasuredPartialAndUnknownInBothThemes")
        self.suite.remove(summary)
        self.suite.set("tests", "45")
        self.write()
        with self.assertRaises(ValueError):
            self.cache_ready()

    def test_duplicated_result_cannot_seed(self):
        self.suite[1].attrib = self.suite[0].attrib.copy()
        self.write()
        with self.assertRaises(ValueError):
            self.cache_ready()

    def test_unfinished_result_cannot_seed(self):
        for kind in ("error", "skipped"):
            with self.subTest(kind=kind):
                element = ET.SubElement(self.suite[0], kind)
                self.write()
                with self.assertRaises(ValueError):
                    self.cache_ready()
                self.suite[0].remove(element)

    def test_inconsistent_summary_cannot_seed(self):
        self.suite.set("tests", "47")
        self.write()
        with self.assertRaises(ValueError):
            self.cache_ready()

    def test_external_failure_or_unreleased_avd_cannot_seed(self):
        self.write()
        with self.assertRaises(ValueError):
            self.cache_ready("failure")
        with self.assertRaises(ValueError):
            self.cache_ready(cleanup=1)
        self.cache_ready()
        with self.release.open("a", encoding="utf-8") as file:
            file.write("cleanup_status 1\n")
        with self.assertRaises(ValueError):
            android.verify_cache_ready(self.root, self.release, "success")


class LayoutTest(unittest.TestCase):
    def test_empty_missing_metadata_and_wrong_wrapper_reject_exact_hit(self):
        with tempfile.TemporaryDirectory() as work:
            home = Path(work)
            installation, archive = layout.wrapper_installation(home, PROPERTIES)
            dist = installation / "gradle-fixture"
            with self.assertRaises(ValueError):
                layout.verify(home, PROPERTIES)
            (dist / "bin").mkdir(parents=True)
            (dist / "bin/gradle").touch()
            (dist / "lib").mkdir()
            (dist / "lib/gradle-launcher-fixture.jar").touch()
            marker = installation / (archive + ".ok")
            marker.touch()
            modules = home / "caches/modules-2"
            (modules / "files-2.1").mkdir(parents=True)
            with self.assertRaises(ValueError):
                layout.verify(home, PROPERTIES)
            (modules / "metadata-2.107").mkdir()
            layout.verify(home, PROPERTIES)
            marker.unlink()
            with self.assertRaises(ValueError):
                layout.verify(home, PROPERTIES)


if __name__ == "__main__":
    unittest.main()
