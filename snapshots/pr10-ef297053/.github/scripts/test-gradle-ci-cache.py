import importlib.util
import os
from pathlib import Path
import subprocess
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
        self.suite = ET.Element("testsuite", tests="51", errors="0", skipped="0", failures="0")
        for selected in android.selected_methods():
            klass, method = selected.split("#")
            ET.SubElement(self.suite, "testcase", classname=klass, name=method)
        self.consent = self.root / "consent.log"
        self.release = self.root / "release.txt"
        status = (
            "INSTRUMENTATION_STATUS: id=AndroidJUnitRunner\n"
            "INSTRUMENTATION_STATUS: numtests=1\n"
            "INSTRUMENTATION_STATUS: current=1\n"
            f"INSTRUMENTATION_STATUS: class={android.CONSENT_CLASS}\n"
            f"INSTRUMENTATION_STATUS: test={android.CONSENT_METHOD}\n"
        )
        self.consent.write_text(
            status + "INSTRUMENTATION_STATUS_CODE: 1\n"
            + status + "INSTRUMENTATION_STATUS_CODE: 0\n"
            + "INSTRUMENTATION_RESULT: stream=\nOK (1 test)\nINSTRUMENTATION_CODE: -1\n", encoding="utf-8"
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
        self.assertEqual(self.cache_ready(), 51)
        self.assertEqual(android.verify(self.root, self.consent)["executed"], 52)

    def test_assertion_failure_can_seed_cache_but_fails_qualification(self):
        self.suite.set("failures", "1")
        failure = ET.SubElement(self.suite[0], "failure")
        for header in ("java.lang.AssertionError: controlled failure", "junit.framework.AssertionFailedError"):
            with self.subTest(header=header):
                failure.text = header + "\n\tat test.example.Probe.check(Probe.kt:42)"
                self.write()
                self.assertEqual(self.cache_ready("failure"), 51)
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
        self.suite[0].set("name", "unexpectedMethod")
        self.write()
        with self.assertRaises(ValueError):
            self.cache_ready()
        self.suite.remove(self.suite[0])
        self.suite.set("tests", "50")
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
        self.suite.set("tests", "52")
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



class GradleSummaryTest(unittest.TestCase):
    def run_wrapper(self, scenario):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            scripts = root / ".github/scripts"
            scripts.mkdir(parents=True)
            for name in ("run-gradle-ci.sh", "ci-progress.sh"):
                content = Path(__file__).with_name(name).read_text(encoding="utf-8")
                (scripts / name).write_text(content, encoding="utf-8", newline="\n")
            (root / "runner").mkdir()
            (root / "bin").mkdir()
            commit = "a" * 40
            stubs = {
                "bin/git": f"#!/usr/bin/env bash\nprintf '%s\\n' '{commit}'\n",
                "bin/rm": '#!/usr/bin/env bash\n'
                          'if [[ "$SCENARIO" == cleanup ]]; then exit 1; fi\n'
                          'exec /usr/bin/rm "$@"\n',
                "gradlew": '#!/usr/bin/env bash\n'
                           'case "$SCENARIO" in\n'
                           '  success) exit 0 ;;\n'
                           '  attributed|cleanup) printf "unit-tests:test-engine\\n" > "$ADPI_GRADLE_CI_RECEIPT" ;;\n'
                           '  stopped) kill -KILL "$PPID"; exit 137 ;;\n'
                           'esac\n'
                           'exit 1\n',
            }
            for name, body in stubs.items():
                target = root / name
                target.write_text(body, encoding="utf-8", newline="\n")
                target.chmod(0o700)
            env = dict(os.environ, GITHUB_ACTIONS="true", GITHUB_SHA=commit,
                       GITHUB_RUN_ID="1", GITHUB_RUN_ATTEMPT="1", GITHUB_JOB="fake",
                       RUNNER_TEMP="runner", GITHUB_STEP_SUMMARY="summary.md", SCENARIO=scenario)
            result = subprocess.run(
                ["bash", "--noprofile", "--norc", "-c",
                 'export PATH="$PWD/bin:$PATH"; exec bash .github/scripts/run-gradle-ci.sh'],
                cwd=root, env=env, encoding="utf-8", capture_output=True, timeout=20,
            )
            return result, (root / "summary.md").read_text(encoding="utf-8")

    def test_equal_exit_preserves_first_failure_and_secondary_cleanup(self):
        for scenario, stage in (("cleanup", "test-engine"), ("no-result", "unknown")):
            with self.subTest(scenario=scenario):
                result, summary = self.run_wrapper(scenario)
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"exit `1` · task attribution `{stage}`", summary)
                self.assertIn(f"::error title=GradleBuild::stage={stage}", result.stderr)
                self.assertRegex(summary, r"`unit-tests` start UTC `\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ`")
                self.assertRegex(summary, r"`unit-tests` terminal UTC .*actual elapsed `\d+s`")
                self.assertIn("`cleanup` start UTC", summary)
                self.assertIn("`cleanup` terminal UTC", summary)
                self.assertEqual("secondary-failure" in summary, scenario == "cleanup")
                self.assertLess(summary.index("First failure"), summary.index("`cleanup` start"))

    def test_stopped_before_exit_retains_start_without_terminal(self):
        result, summary = self.run_wrapper("stopped")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("`unit-tests` start UTC", summary)
        self.assertIn("terminal unconfirmed", summary)
        self.assertNotIn("`unit-tests` terminal UTC", summary)
        self.assertNotIn("First failure", summary)
        self.assertNotIn("`cleanup` terminal UTC", summary)

    def test_success_reports_both_phases_and_cleanup(self):
        result, summary = self.run_wrapper("success")
        self.assertEqual(result.returncode, 0)
        for phase in ("unit-tests", "lint-apk", "cleanup"):
            self.assertIn(f"`{phase}` start UTC", summary)
            self.assertIn(f"`{phase}` terminal UTC", summary)
        self.assertIn("No per-phase time limit", summary)
        self.assertNotIn("First failure", summary)


if __name__ == "__main__":
    unittest.main()
