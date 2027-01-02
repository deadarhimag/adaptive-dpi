from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from xml.etree import ElementTree as ET


spec = importlib.util.spec_from_file_location("app", Path(__file__).with_name("verify-app-jvm-evidence.py"))
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)


class AppEvidenceTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.evidence = self.root / "evidence/app-unit"
        self.evidence.mkdir(parents=True)
        self.directory = self.root / app.REPORTS
        self.directory.mkdir(parents=True)
        self.tree = "a" * 40
        source = self.evidence.parent / "source-receipt.json"
        source.write_text(json.dumps({"tree": self.tree}), encoding="utf-8")
        self.identity = {"tree": self.tree, "task": app.TASK,
                         "sourceReceiptSha256": hashlib.sha256(source.read_bytes()).hexdigest()}
        self.save("started", {**self.identity,
                              "startedUtc": (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat()})
        self.catalog = app.read(app.CATALOG)["classes"]

    def save(self, name, data):
        (self.evidence / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")

    def reports(self, fail=False):
        for index, (klass, methods) in enumerate(self.catalog.items()):
            failures = int(fail and index == 0)
            suite = ET.Element("testsuite", name=klass, tests=str(len(methods)),
                               failures=str(failures), errors="0", skipped="0")
            for number, method in enumerate(methods):
                node = ET.SubElement(suite, "testcase", classname=klass, name=method)
                if failures and number == 0:
                    ET.SubElement(node, "failure", message="must not enter the safe summary")
            ET.ElementTree(suite).write(self.directory / f"TEST-{klass}.xml")

    def terminal(self, code, **changes):
        files = app.junit.inventory(self.directory)
        self.save("result", {**self.identity, "exitCode": code, "utc": datetime.now(timezone.utc).isoformat(),
                             "junitFiles": [{"file": name, "bytes": evidence["size"], "sha256": evidence["sha256"]}
                                            for name, evidence in files.items()], **changes})

    def inspect(self):
        return app.inspect(self.root, self.evidence, self.tree)

    def test_existing_aggregate_receipt_checks_actual_app_execution(self):
        pair = "b" * 64
        targets = ["testDebugUnitTest", ":engine:test"]
        self.save("started", {"tree": self.tree, "targets": targets, "pairReceiptSha256": pair,
                              "startedUtc": (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat()})
        self.reports()
        files = app.junit.inventory(self.directory)
        records = [{"path": (app.REPORTS / name).as_posix(), "bytes": evidence["size"],
                    "sha256": evidence["sha256"]} for name, evidence in files.items()]
        result = {**self.identity, "tasks": targets, "pairReceiptSha256": pair, "exitCode": 0,
                  "utc": datetime.now(timezone.utc).isoformat(), "normalWorker": True,
                  "modules": {"app": {"xmlDirectory": app.REPORTS.as_posix(), "suites": records}},
                  "actualTasks": [f"> Task {app.TASK}"]}
        self.save("result", result)
        self.assertEqual(self.inspect()["result"], "passed")
        self.save("result", {**result, "actualTasks": [f"> Task {app.TASK} UP-TO-DATE"]})
        self.assertEqual(self.inspect()["result"], "task-unconfirmed")

    def test_exact_fresh_pass(self):
        self.reports()
        self.terminal(0)
        self.assertEqual(self.inspect()["result"], "passed")
        self.assertEqual(self.inspect()["counts"], {"passed": 11})

    def test_equal_exit_distinguishes_test_failure_and_missing_xml(self):
        self.terminal(1)
        self.assertEqual(self.inspect()["result"], "xml-missing")
        self.reports(fail=True)
        self.terminal(1)
        result = self.inspect()
        self.assertEqual(result["result"], "test-failure")
        self.assertEqual(result["exitCode"], 1)
        self.assertEqual(len(result["nonpassing"]), 1)
        self.assertNotIn("must not enter", json.dumps(result))

    def test_missing_terminal_never_accepts_complete_xml(self):
        self.reports()
        result = self.inspect()
        self.assertEqual(result["result"], "terminal-missing")
        self.assertIn("startedUtc", result)
        self.assertNotIn("terminalUtc", result)

    def test_changed_identity_or_stale_xml_cannot_pass(self):
        self.reports()
        self.terminal(0, tree="b" * 40)
        self.assertEqual(self.inspect()["result"], "identity-mismatch")
        self.terminal(0)
        report = next(self.directory.glob("TEST-*.xml"))
        os.utime(report, (1_700_000_000, 1_700_000_000))
        self.assertEqual(self.inspect()["result"], "xml-stale")


if __name__ == "__main__":
    unittest.main()
