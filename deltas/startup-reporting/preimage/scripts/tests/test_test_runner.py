from contextlib import ExitStack, contextmanager, redirect_stdout
import io
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
import stat
import shutil
import socket
import subprocess
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import test_runner as runner


BASELINE = {"commit": "a" * 40, "tree": "b" * 40, "branch": "test", "status": ""}
CATALOG = runner.read(runner.CATALOG)["checks"]
CHECK = CATALOG[0]
ENVIRONMENT = {"os": "Windows", "tools": {"python": {"present": True, "ready": True}}}
EXPECTED = CHECK["expectedTests"]
EXPECTED_CASES = runner.python_cases(CHECK)


def report_with_passes(count):
    return {"ran": count, "passed": EXPECTED_CASES[:count],
            "failures": [], "errors": [], "skipped": [], "expectedFailures": [], "unexpectedSuccesses": []}


@contextmanager
def file_aliases():
    """Use real Linux links and model their lstat/readlink interface on Windows."""
    if sys.platform == "linux":
        yield lambda path, target: path.symlink_to(target)
        return
    targets = {}
    lstat, readlink = Path.lstat, os.readlink

    def add(path, target):
        if not path.exists():
            path.write_bytes(b"")
        targets[path] = target, lstat(path).st_ino

    def inspect(path):
        info = lstat(path)
        if path not in targets or targets[path][1] != info.st_ino:
            return info
        return SimpleNamespace(st_mode=stat.S_IFLNK | 0o777, st_dev=info.st_dev, st_ino=info.st_ino,
                               st_mtime_ns=info.st_mtime_ns, st_ctime_ns=info.st_ctime_ns)

    with patch.object(Path, "lstat", inspect), patch.object(os, "readlink", lambda path: (
            targets[Path(path)][0] if Path(path) in targets else readlink(path))):
        yield add


class AndroidLocalEvidenceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        workflow = (runner.ROOT / ".github/workflows/android-build.yml").read_text(encoding="utf-8")
        cls.plan = runner.android_launch_plan(runner.read(runner.CATALOG), workflow, "android-local")

    def setUp(self):
        self.binding = {
            "planSha256": self.plan["planSha256"], "step": "hosted_export", "case": "hosted-export",
            "id": "00000000-0000-4000-8000-000000000001", "sourceKind": "operator",
            "checkout": "a" * 40, "tree": "b" * 40, "controllerSha256": "c" * 64,
            "appApkSha256": "d" * 64, "testApkSha256": "e" * 64, "buildInfoSha256": "f" * 64,
        }
        self.progress = {
            "phase": "instrumentation", "observedAt": "2027-01-01T10:00:04Z", "phaseAt": "2027-01-01T10:00:02Z",
            "lastCompleted": {"phase": "install", "at": "2027-01-01T10:00:01Z"},
        }
        self.receipt = {
            "binding": self.binding.copy(), "session": None, "verified": False, "coverage": "unconfirmed",
            "progress": self.progress, "terminal": None, "manifestSha256": None,
        }
        self.terminal = {
            "test": "PASS", "cleanup": "DONE", "exit": 0,
            "installedPair": {key: self.binding[key] for key in ("appApkSha256", "testApkSha256")},
        }

    def finished(self, terminal, **updates):
        return {
            **self.receipt, "session": "a" * 32, "verified": True, "coverage": "full", "manifestSha256": "b" * 64,
            "progress": {**self.progress, "phase": "end", "phaseAt": "2027-01-01T10:00:03Z"},
            "terminal": terminal, **updates,
        }

    def test_assignment_and_interrupted_progress_are_not_results(self):
        before = runner.verify_android_local(self.plan, self.binding, None)
        self.assertEqual("not_started", before["executionStatus"])
        self.assertFalse(before["success"])
        for phase in ("instrumentation", "end"):
            with self.subTest(phase=phase):
                progress = {**self.progress, "phase": phase}
                report = runner.verify_android_local(self.plan, self.binding, {**self.receipt, "progress": progress})
                self.assertEqual("observed", report["executionStatus"])
                self.assertEqual(progress, report["progress"])
                self.assertIsNone(report["terminal"])
                self.assertFalse(report["success"])
                self.assertEqual("unconfirmed", report["coverage"])
        with self.assertRaisesRegex(ValueError, "unverified"):
            runner.verify_android_local(self.plan, self.binding, {**self.receipt, "terminal": self.terminal})
        future = {**self.progress, "phaseAt": "2027-01-01T10:00:05Z"}
        with self.assertRaisesRegex(ValueError, "observation"):
            runner.verify_android_local(self.plan, self.binding, {**self.receipt, "progress": future})
        failure = {"phase": "instrumentation", "kind": "test", "at": "2027-01-01T10:00:03Z"}
        stopping = {**self.progress, "phase": "cleanup", "phaseAt": "2027-01-01T10:00:04Z", "primaryFailure": failure}
        report = runner.verify_android_local(self.plan, self.binding, {**self.receipt, "progress": stopping})
        self.assertEqual(failure, report["progress"]["primaryFailure"])
        self.assertEqual("cleanup", report["progress"]["phase"])
        self.assertIsNone(report["terminal"])
        finished = self.finished(self.terminal)
        finished["progress"]["primaryFailure"] = failure
        inconsistent = runner.verify_android_local(self.plan, self.binding, finished)
        self.assertFalse(inconsistent["success"])
        self.assertEqual(["primary-failure-observed"], inconsistent["limitations"])
        stopping["primaryFailure"] = {**failure, "kind": "private text"}
        with self.assertRaisesRegex(ValueError, "primary failure"):
            runner.verify_android_local(self.plan, self.binding, {**self.receipt, "progress": stopping})

    def test_operator_target_requires_full_independent_receipt(self):
        target = {"slot": "B", "profileSha256": "8" * 64}
        assignment = {**self.binding, "target": target}
        receipt = self.finished(self.terminal, binding=assignment)
        proof = (assignment, receipt, receipt["manifestSha256"])
        target_result = runner.verify_android_local(self.plan, assignment, receipt, target_proof=proof)
        self.assertTrue(target_result["success"])
        self.assertEqual(target_result["targetVerification"], {"status": "confirmed"})
        legacy = self.finished(self.terminal)
        self.assertFalse(runner.verify_android_local(self.plan, self.binding, legacy, require_target=True)["success"])
        self.assertTrue(runner.verify_android_local(self.plan, self.binding, legacy)["success"])
        self.assertIsNone(runner.verify_android_local(self.plan, assignment, None, target_proof=proof)["terminal"])

        scope = {"kind": "android-qualification", "planSha256": self.plan["planSha256"],
                 "input": {name: assignment[name] for name in runner.ANDROID_QUALIFICATION_INPUT}}
        profiles = {assignment["id"]: proof}
        variations = (
            (receipt, {}, "operator-authority-missing"),
            ({**receipt, "manifestSha256": "9" * 64}, profiles, "operator-manifest-mismatch"),
            ({**receipt, "terminal": {**self.terminal, "test": "NOT_PASSED"}}, profiles,
             "operator-receipt-mismatch"),
            ({**receipt, "terminal": {**self.terminal, "cleanup": "UNKNOWN"}}, profiles,
             "operator-receipt-mismatch"),
        )
        for changed, proofs, reason in variations:
            with self.subTest(reason=reason, terminal=changed["terminal"]):
                result = runner.verify_android_qualification(
                    self.plan, {**scope, "attempts": [{"assignment": assignment, "receipt": changed, "retryOf": None}]},
                    require_target=True, target_proofs=proofs,
                )
                step = next(row for row in result["steps"] if row["id"] == assignment["step"])
                self.assertEqual(step["status"], "unconfirmed")
                self.assertFalse(result["operatorComplete"])
                self.assertEqual(step["attempts"][0]["terminal"], changed["terminal"])
                self.assertEqual(step["attempts"][0]["targetVerification"]["reason"], reason)

        wrong = {**assignment, "target": {"slot": "C", "profileSha256": "9" * 64}}
        different = runner.verify_android_local(self.plan, wrong, {**receipt, "binding": wrong}, target_proof=proof)
        self.assertEqual(different["targetVerification"]["reason"], "operator-assignment-mismatch")
        self.assertFalse(different["success"])

    def test_operator_target_proof_reads_exact_pinned_public_bytes(self):
        assignment = {**self.binding, "target": {"slot": "A", "profileSha256": "8" * 64}}
        receipt = self.finished(self.terminal, binding=assignment)
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            paths = [folder / "assignment.json", folder / "receipt.json"]
            for path, record in zip(paths, (assignment, receipt)):
                path.write_text(json.dumps({"schemaVersion": 1, **record}), encoding="utf-8")
            pins = [item for path in paths for item in (path, runner.hashlib.sha256(path.read_bytes()).hexdigest())]
            pins.append(receipt["manifestSha256"])
            self.assertEqual(runner.read_android_target_proofs([pins]),
                             {assignment["id"]: (assignment, receipt, receipt["manifestSha256"])})
            with self.assertRaisesRegex(ValueError, "duplicate"):
                runner.read_android_target_proofs([pins, pins])
            paths[1].write_text(json.dumps({"schemaVersion": 1, **receipt, "coverage": "partial"}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "independent pin"):
                runner.read_android_target_proofs([pins])

    def test_operator_target_retry_needs_released_predecessor(self):
        target = {"slot": "B", "profileSha256": "8" * 64}
        first = {**self.binding, "target": target}
        second = {**first, "id": "00000000-0000-4000-8000-000000000002"}
        terminal = self.finished(self.terminal, binding=second, manifestSha256="7" * 64,
                                 progress={**self.progress, "phase": "end",
                                           "phaseAt": "2027-01-01T10:00:07Z",
                                           "observedAt": "2027-01-01T10:00:08Z"})
        not_passed = self.finished({**self.terminal, "test": "NOT_PASSED"}, binding=first)
        reserved = {**self.receipt, "binding": first, "progress": {
            "phase": "reserved", "observedAt": "2027-01-01T10:00:00Z",
            "phaseAt": None, "lastCompleted": None,
        }}
        scope = {"kind": "android-qualification", "planSha256": self.plan["planSha256"],
                 "input": {name: first[name] for name in runner.ANDROID_QUALIFICATION_INPUT}}
        variations = (
            ({**self.receipt, "binding": first}, False, "unconfirmed"),
            ({**not_passed, "terminal": {**not_passed["terminal"], "cleanup": "UNKNOWN"}}, False, "unconfirmed"),
            (not_passed, False, "unconfirmed"),
            (not_passed, True, "passed"),
            (reserved, False, "passed"),
        )
        for previous, attested, status in variations:
            with self.subTest(previous=previous["terminal"], attested=attested, status=status):
                proofs = {second["id"]: (second, terminal, terminal["manifestSha256"])}
                if attested:
                    proofs[first["id"]] = (first, previous, previous["manifestSha256"])
                bundle = {**scope, "attempts": [{"assignment": first, "receipt": previous, "retryOf": None},
                                               {"assignment": second, "receipt": terminal, "retryOf": first["id"]}]}
                result = runner.verify_android_qualification(self.plan, bundle, require_target=True,
                                                             target_proofs=proofs)
                step = next(row for row in result["steps"] if row["id"] == first["step"])
                self.assertEqual(step["status"], status)
                self.assertEqual(step.get("unreleasedRetryPredecessors", []),
                                 [first["id"]] if status == "unconfirmed" else [])
                self.assertEqual(step["attempts"][0]["terminal"], previous["terminal"])
                self.assertTrue(step["attempts"][1]["success"])
                self.assertEqual(step["attempts"][1]["terminal"]["test"], "PASS")

    def test_rejects_mismatched_attempt_and_plan(self):
        for key, changed in (
                ("planSha256", "0" * 64), ("step", "device_tests"),
                ("id", "00000000-0000-4000-8000-000000000002"), ("case", "other-case"),
                ("checkout", "0" * 40), ("tree", "0" * 40), ("controllerSha256", "0" * 64),
                ("appApkSha256", "0" * 64), ("testApkSha256", "0" * 64), ("buildInfoSha256", "0" * 64),
                ("sourceKind", "synthetic")):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "different assignment"):
                runner.verify_android_local(self.plan, self.binding,
                                            {**self.receipt, "binding": {**self.binding, key: changed}})
        for change in ({"planSha256": "0" * 64}, {"step": "kernel_ops_pcap"}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "operator step and plan"):
                runner.verify_android_local(self.plan, {**self.binding, **change}, None)
        finished = self.finished(self.terminal, session=None)
        with self.assertRaisesRegex(ValueError, "terminal provenance"):
            runner.verify_android_local(self.plan, self.binding, finished)

    def test_preserves_terminal_verdicts_and_gates_step_success(self):
        finished = runner.verify_android_local(self.plan, self.binding, self.finished(self.terminal))
        self.assertTrue(finished["success"])
        self.assertEqual("finished", finished["executionStatus"])
        for change, expected in (
                ({"test": "NOT_PASSED", "exit": 47, "cleanup": "UNKNOWN"},
                 ["test-not-passed", "release-unconfirmed", "exit-not-confirmed-zero"]),
                ({"cleanup": "UNKNOWN"}, ["release-unconfirmed"]),
                ({"exit": None}, ["exit-not-confirmed-zero"]),
                ({"installedPair": None}, ["installed-pair-unconfirmed"]),
                ({"installedPair": {**self.terminal["installedPair"], "testApkSha256": "0" * 64}},
                 ["installed-pair-mismatch"])):
            with self.subTest(change=change):
                terminal = {**self.terminal, **change}
                result = runner.verify_android_local(self.plan, self.binding, self.finished(terminal))
                self.assertEqual(terminal, result["terminal"])
                self.assertEqual(expected, result["limitations"])
                self.assertFalse(result["success"])
        saf = {**self.binding, "case": "pr10-saf-process"}
        with self.assertRaisesRegex(ValueError, "full HostedExport"):
            runner.verify_android_local(self.plan, saf, self.finished(self.terminal, binding=saf))
        partial = runner.verify_android_local(self.plan, saf, self.finished(self.terminal, binding=saf, coverage="partial"))
        self.assertFalse(partial["success"])
        self.assertEqual("partial", partial["coverage"])
        diagnoses = []
        for check in ("large-text-export", "saf-registration"):
            receipt = self.finished({**self.terminal, "test": "NOT_PASSED"})
            receipt["progress"].update(checks={check: "failed", "saf-process": "skipped"},
                                       primaryFailure={"phase": "instrumentation", "kind": "test",
                                                       "at": self.progress["phaseAt"], "check": check,
                                                       "fact": {"assertion": "oracle-result",
                                                                "expected": "PASS", "observed": "FAIL"}})
            result = runner.verify_android_local(self.plan, self.binding, receipt)
            self.assertFalse(result["success"])
            diagnosis = result["diagnosis"]
            self.assertEqual({"expected": 0, "observed": 0}, diagnosis["processExit"])
            self.assertEqual({"expected": "PASS", "observed": "NOT_PASSED"}, diagnosis["scenario"])
            self.assertEqual({"expected": "DONE", "observed": "DONE"}, diagnosis["release"])
            self.assertIn({"id": "saf-process", "expected": "passed", "observed": "skipped"}, diagnosis["checks"])
            self.assertEqual(check, diagnosis["primaryFailure"]["check"])
            diagnoses.append(diagnosis)
        self.assertNotEqual(*diagnoses)
        receipt["progress"]["phase"] = "cleanup"
        receipt["progress"]["checks"]["saf-process"] = "failed"
        receipt["progress"]["secondaryFailures"] = [
            {"phase": "cleanup", "kind": "cleanup", "at": self.progress["observedAt"], "check": "saf-process"},
        ]
        receipt["progress"]["events"] = [
            {"phase": "instrumentation", "event": "start", "at": "2027-01-01T10:00:01Z",
             "check": "saf-registration", "limitMs": 8000},
            {"phase": "instrumentation", "event": "failure", "at": self.progress["phaseAt"],
             "check": "saf-registration", "elapsedMs": 1000},
            {"phase": "cleanup", "event": "failure", "at": self.progress["observedAt"], "check": "saf-process"},
        ]
        partial = {**receipt, "verified": False, "terminal": None, "manifestSha256": None, "coverage": "unconfirmed"}
        diagnosis = runner.verify_android_local(self.plan, self.binding, partial)["diagnosis"]
        self.assertEqual("saf-registration", diagnosis["primaryFailure"]["check"])
        self.assertEqual("saf-process", diagnosis["secondaryFailures"][0]["check"])
        self.assertIsNone(diagnosis["release"]["observed"])
        self.assertEqual(8000, diagnosis["events"][0]["limitMs"])
        self.assertEqual(1000, diagnosis["events"][1]["elapsedMs"])
        self.assertNotIn("elapsedMs", diagnosis["events"][0])
        earlier = {"phase": "instrumentation", "event": "failure", "check": "large-text-export",
                   "at": "2027-01-01T10:00:00Z"}
        partial["progress"]["events"].insert(0, earlier)
        partial["progress"]["checks"]["large-text-export"] = "failed"
        with self.assertRaisesRegex(ValueError, "contradicts the first failure event"):
            runner.verify_android_local(self.plan, self.binding, partial)
        del partial["progress"]["checks"]["large-text-export"]
        partial["progress"]["events"].pop(0)
        partial["progress"]["events"].reverse()
        with self.assertRaisesRegex(ValueError, "event order"):
            runner.verify_android_local(self.plan, self.binding, partial)
        partial["progress"]["events"].reverse()
        partial["progress"]["checks"]["saf-process"] = "passed"
        with self.assertRaisesRegex(ValueError, "unconfirmed check"):
            runner.verify_android_local(self.plan, self.binding, partial)
        partial["progress"]["checks"]["saf-process"] = "failed"
        partial["progress"]["checks"]["unregistered-name"] = "failed"
        with self.assertRaisesRegex(ValueError, "check outcomes"):
            runner.verify_android_local(self.plan, self.binding, partial)
        del partial["progress"]["checks"]["unregistered-name"]
        partial["progress"]["events"][0]["check"] = "basic-results"
        with self.assertRaisesRegex(ValueError, "progress event"):
            runner.verify_android_local(self.plan, self.binding, partial)
        partial["progress"]["events"][0]["check"] = "saf-registration"
        for fact, error in (
                ({"assertion": "private-probe-label", "expected": "PASS", "observed": "FAIL"}, "identifier"),
                ({"assertion": "oracle-result", "expected": "PASS", "observed": "private-token"}, "value")):
            partial["progress"]["events"][0]["fact"] = fact
            with self.assertRaisesRegex(ValueError, error):
                runner.verify_android_local(self.plan, self.binding, partial)
        del partial["progress"]["events"][0]["fact"]
        partial["progress"]["secondaryFailures"][0]["at"] = "2027-01-01T10:00:00Z"
        with self.assertRaisesRegex(ValueError, "failure order"):
            runner.verify_android_local(self.plan, self.binding, partial)
        partial["progress"]["secondaryFailures"] = []
        partial["progress"].update(phase="end", phaseAt="2027-01-01T10:00:03Z")
        with self.assertRaisesRegex(ValueError, "event order"):
            runner.verify_android_local(self.plan, self.binding, partial)

    def test_source_only_assignment_binds_tree_and_receipt_without_checkout(self):
        source = {"kind": "source-only", "baseTree": "a" * 40, "receiptSha256": "b" * 64}
        binding = {**self.binding, "checkout": None, "sourceRevision": source}
        waiting = runner.verify_android_local(self.plan, binding, None)
        self.assertIsNone(waiting["checkout"])
        self.assertFalse(waiting["success"])
        self.assertEqual(source, waiting["sourceRevision"])
        self.assertEqual(binding["tree"], waiting["tree"])
        terminal = self.finished(self.terminal, binding=binding)
        accepted = runner.verify_android_local(self.plan, binding, terminal)
        self.assertTrue(accepted["success"])
        self.assertEqual(source, accepted["sourceRevision"])

        for foreign in (
                {**binding, "tree": "f" * 40},
                {**binding, "sourceRevision": {**source, "baseTree": "f" * 40}},
                {**binding, "sourceRevision": {**source, "receiptSha256": "f" * 64}},
                self.binding):
            with self.subTest(foreign=foreign), self.assertRaisesRegex(ValueError, "different assignment"):
                runner.verify_android_local(self.plan, binding, self.finished(self.terminal, binding=foreign))
        for invalid in (
                {**binding, "checkout": self.binding["checkout"]},
                {**binding, "sourceKind": "synthetic"},
                {**binding, "sourceRevision": None},
                {**binding, "sourceRevision": {**source, "kind": "ancestor"}},
                {**binding, "sourceRevision": {**source, "path": "unapproved"}},
                {**binding, "sourceRevision": {**source, "receiptSha256": "b" * 40}},
                {**self.binding, "checkout": None}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                runner.verify_android_local(self.plan, invalid, None)

    def test_scope_progress_preserves_process_uid_and_release_as_separate_observations(self):
        binding = {**self.binding, "step": "application_scope_tests", "case": "pr10-scope"}
        fact = {"scopeStages": {"scope-filter": "PASS", "fixture-ready": "PASS",
                                "instrumentation": "PASS", "uid-capture": "TIMEOUT",
                                "fixture-release": "PASS", "verification": "SKIP"},
                "scopePassivePreflight": "PASS", "scopeFixtureReleased": True,
                "qualificationExits": {"scope-instrumentation": 0}}
        receipt = {"binding": binding, "session": None, "verified": False, "coverage": "unconfirmed",
                   "terminal": None, "manifestSha256": None,
                   "progress": {**self.progress, "phase": "cleanup", "scenarioEvidence": fact}}
        result = runner.verify_android_local(self.plan, binding, receipt)
        self.assertFalse(result["success"])
        self.assertEqual(fact, result["diagnosis"]["scenarioEvidence"])
        self.assertEqual([], result["diagnosis"]["events"])
        self.assertIsNone(result["diagnosis"]["scenario"]["observed"])
        self.assertIsNone(result["diagnosis"]["release"]["observed"])
        for invalid in ({**fact, "scopeStages": {"private": "PASS"}},
                        {**fact, "scopeFixtureReleased": 1},
                        {**fact, "scopeFixtureReleased": False},
                        {**fact, "qualificationExits": {"scope-instrumentation": False}}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                runner.verify_android_local(self.plan, binding, {**receipt, "progress": {
                    **receipt["progress"], "scenarioEvidence": invalid}})

    def test_startup_bars_marker_preserves_false_and_keeps_process_success_separate(self):
        binding = {**self.binding, "step": "startup_appearance", "case": "pr10-startup-appearance"}
        bars = {"check": "SYSTEM_BARS_VISIBLE", "theme": "DARK", "expected": True, "insets": "PRESENT",
                "statusVisible": True, "navigationVisible": False, "configuredMode": "THREE_BUTTON"}
        fact = {"qualificationAppearanceFailure": "ltr:live-bars", "appearanceBars": bars,
                "qualificationExits": {"ltr-appearance": 0}}
        receipt = self.finished({**self.terminal, "test": "NOT_PASSED", "exit": 0}, binding=binding)
        receipt["progress"]["scenarioEvidence"] = fact
        result = runner.verify_android_local(self.plan, binding, receipt)
        self.assertEqual(fact, result["diagnosis"]["scenarioEvidence"])
        self.assertEqual({"expected": 0, "observed": 0}, result["diagnosis"]["processExit"])
        self.assertEqual({"expected": "PASS", "observed": "NOT_PASSED"}, result["diagnosis"]["scenario"])
        self.assertFalse(result["success"])
        self.assertIsNone(result["diagnosis"]["primaryFailure"])
        self.assertFalse(result["diagnosis"]["scenarioEvidence"]["appearanceBars"]["navigationVisible"])
        live_bars = {**bars, "check": "LIVE_SYSTEM_BARS", "focused": False, "styleMatches": None, "limitMs": 10000}
        live_fact = {**fact, "appearanceBars": live_bars}
        live = {**receipt, "progress": {**receipt["progress"], "scenarioEvidence": live_fact}}
        diagnostic = runner.verify_android_local(self.plan, binding, live)
        self.assertEqual(live_bars, diagnostic["diagnosis"]["scenarioEvidence"]["appearanceBars"])
        self.assertEqual([], diagnostic["diagnosis"]["events"])
        self.assertFalse(diagnostic["success"])
        visible = {**live_bars, "focused": True, "styleMatches": True, "navigationVisible": True}
        completed = {**live, "progress": {**live["progress"], "scenarioEvidence": {
            **live_fact, "appearanceBars": visible}}}
        still_failed = runner.verify_android_local(self.plan, binding, completed)
        self.assertFalse(still_failed["success"])
        self.assertEqual("NOT_PASSED", still_failed["diagnosis"]["scenario"]["observed"])
        self.assertEqual(visible, still_failed["diagnosis"]["scenarioEvidence"]["appearanceBars"])

        for changed in ({"limitMs": 9999}, {"limitMs": "10000"}, {"styleMatches": "UNKNOWN"}, {"focused": 1}):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                runner.verify_android_local(self.plan, binding, {**receipt, "progress": {**receipt["progress"],
                    "scenarioEvidence": {**fact, "appearanceBars": {**live_bars, **changed}}}})

        for invalid in ({**fact, "qualificationAppearanceFailure": "ltr:direction"},
                        {**fact, "appearanceBars": {**bars, "configuredMode": "private"}},
                        {**fact, "appearanceBars": {**bars, "insets": "ABSENT"}},
                        {"scopeStages": {"instrumentation": "PASS"}}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                runner.verify_android_local(self.plan, binding, {**receipt, "progress": {
                    **receipt["progress"], "scenarioEvidence": invalid}})

        terminal_bars = {"side": "ltr", "statusCode": -2, "bars": {**visible, "navigationVisible": False}}
        terminal_fact = {"appearanceTerminalBars": terminal_bars, "qualificationExits": {"ltr-appearance": 0}}
        terminal_only = {**receipt, "progress": {**receipt["progress"], "scenarioEvidence": terminal_fact}}
        diagnostic = runner.verify_android_local(self.plan, binding, terminal_only)
        self.assertEqual(terminal_fact, diagnostic["diagnosis"]["scenarioEvidence"])
        self.assertIsNone(diagnostic["diagnosis"]["primaryFailure"])
        self.assertIn("startup-method-failure-observed", diagnostic["limitations"])
        self.assertNotIn("qualificationAppearanceFailure", diagnostic["diagnosis"]["scenarioEvidence"])
        self.assertFalse(diagnostic["success"])
        phase_only = {**terminal_fact, "qualificationAppearanceFailure": "ltr:live-bars"}
        same_phase = {**terminal_only, "progress": {**terminal_only["progress"], "scenarioEvidence": phase_only}}
        self.assertEqual(phase_only, runner.verify_android_local(self.plan, binding, same_phase)
                         ["diagnosis"]["scenarioEvidence"])
        for invalid in (
            {**terminal_fact, "qualificationAppearanceFailure": "rtl:live-bars",
             "qualificationExits": {"ltr-appearance": 0, "rtl-appearance": 0}},
            {**terminal_fact, "qualificationAppearanceFailure": "ltr:direction"},
            {**terminal_fact, "qualificationAppearanceFailure": "ltr:first-window"},
            {**terminal_fact, "appearanceTerminalBars": {**terminal_bars, "statusCode": 0}},
            {**terminal_fact, "appearanceTerminalBars": {**terminal_bars, "side": "rtl"}},
            {**terminal_fact, "appearanceTerminalBars": {**terminal_bars, "bars": bars}},
            {**terminal_fact, "qualificationAppearanceFailure": "ltr:live-bars", "appearanceBars": live_bars},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                runner.verify_android_local(self.plan, binding, {**receipt, "progress": {
                    **receipt["progress"], "scenarioEvidence": invalid}})

        unexpected_pass = {**terminal_only, "terminal": {**self.terminal, "test": "PASS"}}
        self.assertFalse(runner.verify_android_local(self.plan, binding, unexpected_pass)["success"])
        with self.assertRaises(ValueError):
            runner.verify_android_scenario_evidence(terminal_fact, "application_scope_tests")
        summary = runner.verify_android_qualification(self.plan, {
            "kind": "android-qualification", "planSha256": self.plan["planSha256"],
            "input": {key: binding[key] for key in runner.ANDROID_QUALIFICATION_INPUT},
            "attempts": [{"assignment": binding, "receipt": terminal_only, "retryOf": None}],
        })
        step = next(step for step in summary["steps"] if step["id"] == "startup_appearance")
        self.assertEqual("not-passed", step["status"])
        self.assertEqual(terminal_fact, step["attempts"][0]["diagnosis"]["scenarioEvidence"])


    def test_operator_retains_closed_basic_shutdown_and_hosted_click_observations(self):
        before = {"terminal": "MATCHED", "shutdownPhase": "BEFORE_TCP_ATTEMPT", "userStopAccepted": False,
                  "state": "Stopping", "diagnostic": "VpnUnexpectedStop", "networkEvent": "LOST"}
        after = {**before, "shutdownPhase": "AFTER_TEST_STOP_REQUEST", "userStopAccepted": True,
                 "networkEvent": "UNAVAILABLE"}
        basic = {"stage": "TCP_COUNTERS", "session": 1, "shutdown": before}
        unavailable = {**basic, "shutdown": {"terminal": "UNAVAILABLE", "networkEvent": "LOST"}}
        snapshot = {**basic, "snapshot": "PRESENT", **dict.fromkeys(runner.BASIC_COUNTERS, "EXACT"),
                    "shutdown": after}
        older_path = {"tcpSource": "OTHER_ADDRESS", "observation": "OTHER_INSTANCE", "running": False,
                      **dict.fromkeys(runner.BASIC_TCP_PATH_COUNTERS, "EXACT")}
        related_path = {"tcpSource": "TUN_ADDRESS", "observation": "BASELINE_INSTANCE", "running": True,
                        **dict.fromkeys(runner.BASIC_TCP_PATH_COUNTERS, "ABOVE")}
        no_growth = {**snapshot, "tcpPath": older_path, "finalCounters": {
            "final": "MATCHED", **dict.fromkeys(runner.BASIC_FINAL_COUNTERS, "EXACT")}}
        grew = {**snapshot, "tcpPath": related_path, "finalCounters": {
            "final": "MATCHED", **dict.fromkeys(runner.BASIC_FINAL_COUNTERS, "ABOVE")}}
        absent = {"stage": "TCP_COUNTERS", "session": 2, "snapshot": "ABSENT",
                  "tcpPath": {"tcpSource": "UNAVAILABLE", "observation": "ABSENT"},
                  "finalCounters": {"final": "UNFINALIZED"}}
        same = {"phase": "cancel", "stage": "DOWNLOADS_ROOT", "window": "SAME", "node": "SAME"}
        changed = {**same, "phase": "save", "node": "DIFFERENT"}
        vanished = {**same, "window": "VANISHED", "node": "UNAVAILABLE"}
        for step, case, kind, observations in (
            ("device_tests", "pr10-basic", "basicTunShutdown", (basic, unavailable, no_growth, grew, absent)),
            ("hosted_export", "pr10-hosted-export", "hostedDownloadsClick", (same, changed, vanished)),
        ):
            binding = {**self.binding, "step": step, "case": case}
            input_fields = {key: binding[key] for key in runner.ANDROID_QUALIFICATION_INPUT}
            for value in observations:
                with self.subTest(kind=kind, value=value):
                    fact = {kind: value}
                    terminal = {**self.terminal, "test": "NOT_PASSED"}
                    receipt = self.finished(terminal, binding=binding, coverage="partial")
                    receipt["progress"]["scenarioEvidence"] = fact
                    report = runner.verify_android_local(self.plan, binding, receipt)
                    self.assertFalse(report["success"])
                    self.assertEqual(fact, report["diagnosis"]["scenarioEvidence"])
                    self.assertIsNone(report["diagnosis"]["primaryFailure"])
                    self.assertEqual("DONE", report["terminal"]["cleanup"])
                    summary = runner.verify_android_qualification(self.plan, {
                        "kind": "android-qualification", "planSha256": self.plan["planSha256"],
                        "input": input_fields, "attempts": [{"assignment": binding, "receipt": receipt, "retryOf": None}],
                    })
                    closed = next(row for row in summary["steps"] if row["id"] == step)
                    self.assertEqual("not-passed", closed["status"])
                    self.assertEqual(fact, closed["attempts"][0]["diagnosis"]["scenarioEvidence"])
            passing = self.finished(self.terminal, binding=binding)
            self.assertTrue(runner.verify_android_local(self.plan, binding, passing)["success"])
            passing["progress"]["scenarioEvidence"] = {kind: observations[0]}
            with self.assertRaisesRegex(ValueError, "verified negative terminal"):
                runner.verify_android_local(self.plan, binding, passing)
            interrupted = {**self.receipt, "binding": binding,
                           "progress": {**self.progress, "scenarioEvidence": {kind: observations[0]}}}
            with self.assertRaisesRegex(ValueError, "verified negative terminal"):
                runner.verify_android_local(self.plan, binding, interrupted)
            del interrupted["progress"]["scenarioEvidence"]
            partial = runner.verify_android_local(self.plan, binding, interrupted)
            self.assertIsNone(partial["terminal"])
            self.assertNotIn("scenarioEvidence", partial["diagnosis"])

        for step, data in (
            ("hosted_export", {"basicTunShutdown": basic}),
            ("device_tests", {"hostedDownloadsClick": same}),
            ("device_tests", {"basicTunShutdown": {**basic, "session": True}}),
            ("device_tests", {"basicTunShutdown": {**basic, "stage": "UDP_ECHO_COUNTERS"}}),
            ("device_tests", {"basicTunShutdown": {**basic, "shutdown": {**before, "networkEvent": "unknown"}}}),
            ("device_tests", {"basicTunShutdown": {**basic, "shutdown": {**before, "userStopAccepted": 0}}}),
            ("device_tests", {"basicTunShutdown": {**basic, "shutdown": {**before, "terminal": "UNAVAILABLE"}}}),
            ("device_tests", {"basicTunShutdown": {**no_growth, "sentBytes": "RAW"}}),
            ("device_tests", {"basicTunShutdown": {**no_growth, "tcpPath": {**older_path, "running": 1}}}),
            ("device_tests", {"basicTunShutdown": {**absent, "sentBytes": "EXACT"}}),
            ("device_tests", {"basicTunShutdown": {**absent, "tcpPath": older_path}}),
            ("device_tests", {"basicTunShutdown": {**grew, "tcpPath": {**older_path, "observation": "UNMATCHED"}}}),
            ("device_tests", {"basicTunShutdown": {**absent, "finalCounters": {"final": "ABSENT", "sent": "EXACT"}}}),
            ("hosted_export", {"hostedDownloadsClick": {**same, "window": "VANISHED"}}),
            ("hosted_export", {"hostedDownloadsClick": {**same, "phase": "chooser"}}),
            ("hosted_export", {"hostedDownloadsClick": {**same, "rawLine": "private"}}),
        ):
            with self.subTest(step=step, data=data), self.assertRaises(ValueError):
                runner.verify_android_scenario_evidence(data, step)
        binding = {**self.binding, "step": "hosted_export", "case": "pr10-saf-process"}
        wrong_profile = self.finished({**self.terminal, "test": "NOT_PASSED"}, binding=binding, coverage="partial")
        wrong_profile["progress"]["scenarioEvidence"] = {"hostedDownloadsClick": same}
        with self.assertRaisesRegex(ValueError, "verified negative terminal"):
            runner.verify_android_local(self.plan, binding, wrong_profile)

    def test_operator_recovery_release_uses_authority_and_keeps_interrupted_test_unknown(self):
        source = {"kind": "source-only", "baseTree": "1" * 40, "receiptSha256": "2" * 64}
        binding = {**self.binding, "checkout": None, "sourceRevision": source}
        inputs = {key: binding[key] for key in runner.ANDROID_QUALIFICATION_INPUT | {"sourceRevision"}}
        release_sha = "9" * 64
        interrupted = {"assignment": binding, "receipt": {**self.receipt, "binding": binding}, "retryOf": None}
        operator_steps = [step["id"] for step in self.plan["steps"] if step["route"] == "android-operator"]
        subsequent = []
        for number, step in enumerate(operator_steps, 2):
            next_binding = {**binding, "step": step, "case": "pr10-" + step.replace("_", "-"),
                            "id": f"00000000-0000-4000-8000-{number:012d}"}
            finished = self.finished(self.terminal, binding=next_binding, manifestSha256=f"{number:064x}",
                                      progress={**self.progress, "phase": "end",
                                                "phaseAt": "2027-01-01T10:00:09Z",
                                                "observedAt": "2027-01-01T10:00:09Z"})
            subsequent.append({"assignment": next_binding, "receipt": finished,
                               "retryOf": binding["id"] if step == binding["step"] else None})
        bundle = {"schemaVersion": 1, "kind": "android-qualification", "planSha256": self.plan["planSha256"],
                  "input": inputs, "attempts": [interrupted, *subsequent]}
        projection = {"schemaVersion": 1, "kind": "android-recovery-release", "assignmentId": binding["id"],
                      "releaseVerified": True, "releaseReceiptSha256": release_sha,
                      "observedAt": "2027-01-01T10:00:07Z",
                      **{key: binding[key] for key in runner.ANDROID_BINDING_DIGESTS | {"checkout", "tree", "sourceRevision"}}}
        held = {"assignmentId": binding["id"], "observation": "held-by-assignment", "verifiedRelease": False}
        with tempfile.TemporaryDirectory() as work, patch.object(runner, "run") as launch:
            root = Path(work)
            bundle_path, release_path, lock_path = [root / name for name in ("bundle.json", "release.json", "lock.json")]

            def read_back(*, doc=bundle, release=projection, lock=None, pins=None, trusted_lock_sha=None, unverified=None):
                runner.save(bundle_path, doc)
                runner.save(release_path, release)
                _, digest = runner.read_builder_receipt(release_path)
                args = ["test_runner.py", "--verify-android-local", str(bundle_path)]
                if pins is not None:
                    args += ["--android-recovery-release", str(release_path),
                             digest if pins[0] is None else pins[0], pins[1]]
                if unverified is not None:
                    args += ["--android-recovery-unverified", unverified]
                if lock is not None:
                    runner.save(lock_path, lock)
                    _, lock_sha = runner.read_builder_receipt(lock_path)
                    args += ["--android-recovery-lock", str(lock_path), trusted_lock_sha or lock_sha]
                with patch.object(sys, "argv", args), redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(1, runner.main())
                return json.loads(output.getvalue())

            def hosted(report):
                return next(row for row in report["steps"] if row["id"] == "hosted_export")

            legacy = read_back()
            self.assertFalse(legacy["operatorComplete"])
            self.assertNotIn("recoveryReleaseVerification", legacy)
            self.assertEqual("unconfirmed", hosted(legacy)["status"])
            self.assertEqual([binding["id"]], hosted(legacy)["unreleasedRetryPredecessors"])
            self.assertEqual("PASS", hosted(legacy)["attempts"][1]["terminal"]["test"])
            confirmed = read_back(pins=(None, release_sha), lock={**held, "observedAt": "2027-01-01T10:00:06Z"})
            step = hosted(confirmed)
            self.assertEqual("unconfirmed", step["status"])
            self.assertFalse(confirmed["operatorComplete"])
            self.assertFalse(confirmed["success"])
            self.assertEqual([binding["id"]], step["unresolvedRecoveredAttempts"])
            original, later = step["attempts"]
            self.assertIsNone(original["terminal"])
            self.assertFalse(original["success"])
            self.assertEqual("UNKNOWN", original["recoveryRelease"]["test"])
            self.assertIs(original["recoveryRelease"]["verifiedRelease"], True)
            self.assertEqual(release_sha, original["recoveryRelease"]["releaseReceiptSha256"])
            self.assertEqual("instrumentation", original["diagnosis"]["lastObservedPhase"])
            self.assertEqual("PASS", later["terminal"]["test"])
            self.assertTrue(later["success"])
            self.assertIs(confirmed["savedLockObservation"]["historical"], True)
            self.assertEqual(binding["id"], confirmed["savedLockObservation"]["assignmentId"])

            for started, expected in (("2027-01-01T10:00:08Z", "passed"),
                                      (projection["observedAt"], "unconfirmed"),
                                      ("2027-01-01T10:00:06Z", "unconfirmed")):
                with self.subTest(started=started):
                    retry = next(item for item in subsequent if item["retryOf"] == binding["id"])
                    retry_progress = {**retry["receipt"]["progress"], "lastCompleted": None,
                                      "events": [{"phase": "instrumentation", "event": "start", "at": started}]}
                    changed = {**retry, "receipt": {**retry["receipt"], "progress": retry_progress}}
                    with_retry = {**bundle, "attempts": [interrupted, *[changed if item is retry else item
                                                                         for item in subsequent]]}
                    retried = read_back(doc=with_retry, pins=(None, release_sha))
                    step = hosted(retried)
                    self.assertEqual(expected, step["status"])
                    self.assertEqual("UNKNOWN", step["attempts"][0]["recoveryRelease"]["test"])
                    self.assertIsNone(step["attempts"][0]["terminal"])
                    self.assertEqual("PASS", step["attempts"][1]["terminal"]["test"])
                    self.assertEqual(expected == "passed", retried["operatorComplete"])
                    self.assertFalse(retried["success"])

            retry = next(item for item in subsequent if item["retryOf"] == binding["id"])
            earlier = "2027-01-01T10:00:06Z"
            after_release = "2027-01-01T10:00:08Z"
            middle_binding = retry["assignment"]
            final_binding = {**middle_binding, "id": "00000000-0000-4000-8000-000000000033"}
            final_progress = {**retry["receipt"]["progress"], "phaseAt": "2027-01-01T10:00:13Z",
                              "observedAt": "2027-01-01T10:00:13Z", "lastCompleted": None,
                              "events": [{"phase": "instrumentation", "event": "start",
                                          "at": "2027-01-01T10:00:11Z"}]}
            final = {"assignment": final_binding, "retryOf": middle_binding["id"],
                     "receipt": {**retry["receipt"], "binding": final_binding, "progress": final_progress,
                                 "manifestSha256": "4" * 64}}
            for middle_events, expected in (([{"phase": "instrumentation", "event": "start", "at": earlier}], "unconfirmed"),
                                            ([{"phase": "instrumentation", "event": "start", "at": after_release}], "passed")):
                with self.subTest(middle_events=middle_events):
                    middle_progress = {**retry["receipt"]["progress"], "lastCompleted": None, "events": middle_events}
                    middle = {**retry, "receipt": {**retry["receipt"], "progress": middle_progress,
                                                  "terminal": {**self.terminal, "test": "NOT_PASSED"}}}
                    transitive = {**bundle, "attempts": [interrupted, middle, final,
                                                        *[item for item in subsequent if item is not retry]]}
                    chained = read_back(doc=transitive, pins=(None, release_sha))
                    step = hosted(chained)
                    self.assertEqual(expected, step["status"])
                    self.assertEqual("NOT_PASSED", step["attempts"][1]["terminal"]["test"])
                    self.assertEqual("PASS", step["attempts"][2]["terminal"]["test"])
                    self.assertIsNone(step["attempts"][0]["terminal"])

            middle_progress = {**retry["receipt"]["progress"], "phaseAt": "2027-01-01T10:00:10Z",
                               "observedAt": "2027-01-01T10:00:18Z", "lastCompleted": None,
                               "events": [{"phase": "instrumentation", "event": "start", "at": after_release}]}
            middle = {**retry, "receipt": {**retry["receipt"], "progress": middle_progress,
                                          "terminal": {**self.terminal, "test": "NOT_PASSED"}}}
            for start_c, expected in (("2027-01-01T10:00:09Z", "unconfirmed"),
                                      ("2027-01-01T10:00:10Z", "unconfirmed"),
                                      ("2027-01-01T10:00:11Z", "passed")):
                with self.subTest(start_c=start_c):
                    progress_c = {**final_progress, "phaseAt": "2027-01-01T10:00:15Z",
                                  "observedAt": "2027-01-01T10:00:15Z",
                                  "events": [{"phase": "instrumentation", "event": "start", "at": start_c}]}
                    changed_c = {**final, "receipt": {**final["receipt"], "progress": progress_c}}
                    adjacent = {**bundle, "attempts": [interrupted, middle, changed_c,
                                                      *[item for item in subsequent if item is not retry]]}
                    chained = read_back(doc=adjacent, pins=(None, release_sha))
                    step = hosted(chained)
                    self.assertEqual(expected, step["status"])
                    self.assertEqual("PASS", step["attempts"][2]["terminal"]["test"])
                    self.assertEqual("UNKNOWN", step["attempts"][0]["recoveryRelease"]["test"])
                    self.assertFalse(chained["success"])

                    pending_binding = {**final_binding, "id": "00000000-0000-4000-8000-000000000044"}
                    pending = {"assignment": pending_binding, "receipt": None, "retryOf": middle_binding["id"]}
                    linked_c = {**changed_c, "retryOf": pending_binding["id"]}
                    reserve = {**self.receipt, "binding": pending_binding, "progress": {
                        "phase": "reserved", "phaseAt": "2027-01-01T10:00:05Z",
                        "observedAt": "2027-01-01T10:00:05Z", "lastCompleted": None}}
                    for pending_receipt in (None, reserve):
                        intervening = {**adjacent, "attempts": [interrupted, middle,
                                                              {**pending, "receipt": pending_receipt}, linked_c,
                                                              *[item for item in subsequent if item is not retry]]}
                        result = read_back(doc=intervening, pins=(None, release_sha))
                        checked = hosted(result)
                        self.assertEqual("unconfirmed", checked["status"])
                        self.assertEqual("not_started", checked["attempts"][2]["executionStatus"])
                        self.assertIsNone(checked["attempts"][2]["terminal"])
                        self.assertEqual("PASS", checked["attempts"][3]["terminal"]["test"])
                        self.assertEqual("UNKNOWN", checked["attempts"][0]["recoveryRelease"]["test"])

            clean_end = {**final["receipt"]["progress"], "phaseAt": "2027-01-01T10:00:15Z",
                         "observedAt": "2027-01-01T10:00:15Z", "events": [
                             {"phase": "instrumentation", "event": "start", "at": "2027-01-01T10:00:11Z"}]}
            clean_final = {**final, "receipt": {**final["receipt"], "progress": clean_end}}
            bad_terminal = {**middle["receipt"]["terminal"], "cleanup": "UNKNOWN"}
            observed_middle = {**middle["receipt"], "manifestSha256": None, "session": None,
                               "verified": False, "terminal": None, "coverage": "unconfirmed",
                               "progress": {**middle_progress, "phase": "instrumentation", "phaseAt": after_release}}
            early = {"phase": "guest", "kind": "executor", "at": earlier}
            early_failure = {**middle["receipt"], "progress": {**middle_progress, "primaryFailure": early}}
            early_guest = {**clean_final["receipt"], "progress": {**clean_end, "events": [
                {"phase": "guest", "event": "start", "at": "2027-01-01T10:00:09Z"}, *clean_end["events"]]}}
            for middle_receipt, final_receipt in (({**middle["receipt"], "terminal": bad_terminal}, clean_final["receipt"]),
                                                   (observed_middle, clean_final["receipt"]),
                                                   (early_failure, clean_final["receipt"]),
                                                   (middle["receipt"], early_guest)):
                with self.subTest(middle_receipt=middle_receipt, final_receipt=final_receipt):
                    open_chain = {**bundle, "attempts": [interrupted, {**middle, "receipt": middle_receipt},
                                                        {**clean_final, "receipt": final_receipt},
                                                        *[item for item in subsequent if item is not retry]]}
                    unproven = hosted(read_back(doc=open_chain, pins=(None, release_sha)))
                    self.assertEqual("unconfirmed", unproven["status"])
                    self.assertEqual("PASS", unproven["attempts"][2]["terminal"]["test"])

            successor_progress = {**retry["receipt"]["progress"], "lastCompleted": None,
                                  "events": [{"phase": "instrumentation", "event": "start", "at": after_release}]}
            successor = {**retry, "receipt": {**retry["receipt"], "progress": successor_progress}}
            late_read = {**self.progress, "observedAt": "2027-01-01T10:00:11Z"}
            for extra, expected in (({}, "passed"),
                                    ({"events": [{"phase": "instrumentation", "event": "observed",
                                                  "at": after_release}]}, "unconfirmed"),
                                    ({"phaseAt": None, "lastCompleted": None}, "unconfirmed")):
                with self.subTest(extra=extra):
                    late_a = {**interrupted, "receipt": {**interrupted["receipt"], "progress": {**late_read, **extra}}}
                    coherent = {**bundle, "attempts": [late_a, successor,
                                      *[item for item in subsequent if item is not retry]]}
                    observed = read_back(doc=coherent, pins=(None, release_sha))
                    step = hosted(observed)
                    self.assertEqual(expected, step["status"])
                    self.assertEqual("2027-01-01T10:00:11Z", step["attempts"][0]["observedAt"])
                    self.assertIsNone(step["attempts"][0]["terminal"])
                    self.assertEqual("PASS", step["attempts"][1]["terminal"]["test"])
                    self.assertEqual("confirmed" if expected == "passed" else "unconfirmed",
                                     observed["recoveryReleaseVerification"]["status"])
                    no_release = hosted(read_back(doc=coherent))
                    self.assertEqual("unconfirmed", no_release["status"])
                    self.assertEqual("PASS", no_release["attempts"][1]["terminal"]["test"])

            for bad, reason in (
                ({"assignmentId": "foreign"}, "assignment-not-found"),
                ({"controllerSha256": "1" * 64}, "assignment-input-mismatch"),
                ({"buildInfoSha256": "1" * 64}, "assignment-input-mismatch"),
                ({"appApkSha256": "1" * 64}, "assignment-input-mismatch"),
                ({"tree": "1" * 40}, "assignment-input-mismatch"),
                ({"sourceRevision": {**source, "receiptSha256": "0" * 64}}, "assignment-input-mismatch"),
                ({"planSha256": "1" * 64}, "assignment-input-mismatch"),
                ({"observedAt": self.progress["phaseAt"]}, "stale-release-observation"),
                ({"releaseVerified": 1}, "invalid-recovery-evidence"),
                ({"releaseReceiptSha256": "1" * 64}, "invalid-recovery-evidence"),
            ):
                with self.subTest(bad=bad):
                    checked = read_back(release={**projection, **bad}, pins=(None, release_sha))
                    self.assertEqual({"status": "unconfirmed", "reason": reason}, checked["recoveryReleaseVerification"])
                    self.assertIsNone(hosted(checked)["attempts"][0]["terminal"])
            for clock in ({}, {"observedAt": projection["observedAt"]},
                          {"observedAt": "2027-01-01T10:00:08Z"}):
                result = read_back(pins=(None, release_sha), lock={**held, **clock})
                self.assertEqual("lock-observation-not-earlier", result["recoveryReleaseVerification"]["reason"])
            foreign_lock = read_back(pins=(None, release_sha),
                                     lock={**held, "assignmentId": later["id"], "observedAt": "2027-01-01T10:00:06Z"})
            self.assertEqual("lock-assignment-mismatch", foreign_lock["recoveryReleaseVerification"]["reason"])
            self.assertEqual("unconfirmed", hosted(foreign_lock)["status"])
            bad_lock = read_back(pins=(None, release_sha), lock={**held, "observedAt": "2027-01-01T10:00:06Z"},
                                 trusted_lock_sha="0" * 64)
            self.assertEqual("invalid-recovery-evidence", bad_lock["recoveryReleaseVerification"]["reason"])
            contradictory = {**interrupted, "receipt": self.finished({**self.terminal, "test": "NOT_PASSED"},
                                                                        binding=binding)}
            report = read_back(doc={**bundle, "attempts": [contradictory, *subsequent]}, pins=(None, release_sha))
            self.assertEqual("attempt-not-open-unknown", report["recoveryReleaseVerification"]["reason"])
            self.assertEqual("NOT_PASSED", hosted(report)["attempts"][0]["terminal"]["test"])
            changed_pin = read_back(pins=("0" * 64, release_sha))
            self.assertEqual("invalid-recovery-evidence", changed_pin["recoveryReleaseVerification"]["reason"])
            no_authority = read_back(unverified="operator-authority-missing")
            self.assertEqual("operator-authority-missing", no_authority["recoveryReleaseVerification"]["reason"])
            reserved = {**self.progress, "phase": "reserved", "lastCompleted": None}
            check = "large-text-export"
            early_event = {"phase": "reserved", "event": "observed", "at": self.progress["phaseAt"]}
            oracle_result = {**early_event, "check": check,
                             "fact": {"assertion": "oracle-result", "expected": "PASS", "observed": "PASS"}}
            for events, expected in (([], "passed"), ([early_event], "passed"), ([oracle_result], "unconfirmed"),
                                     ([{**early_event, "event": "failure"}], "unconfirmed"),
                                     ([{**early_event, "elapsedMs": 1}], "unconfirmed"),
                                     ([{"phase": "instrumentation", "event": "start",
                                        "at": self.progress["phaseAt"]}], "unconfirmed")):
                with self.subTest(reserved_events=events):
                    previous = {**interrupted, "receipt": {**interrupted["receipt"],
                                                           "progress": {**reserved, "events": events}}}
                    step = hosted(read_back(doc={**bundle, "attempts": [previous, *subsequent]}))
                    self.assertEqual(expected, step["status"])
                    self.assertEqual("PASS", step["attempts"][1]["terminal"]["test"])
                    self.assertEqual("observed" if expected == "unconfirmed" else "not_started",
                                     step["attempts"][0]["executionStatus"])
                    self.assertEqual(events, step["attempts"][0]["diagnosis"]["events"])
                    if expected == "unconfirmed":
                        self.assertIn("progress-phase-conflicts-with-operations", step["attempts"][0]["limitations"])

            late_fact = {**oracle_result, "at": after_release, "fact": {**oracle_result["fact"], "observed": "FAIL"}}
            witnessed = {"phase": "instrumentation", "event": "start", "at": self.progress["phaseAt"]}
            for progress, reason in (
                ({**self.progress, "observedAt": "2027-01-01T10:00:11Z", "events": [witnessed, late_fact]},
                 "stale-release-observation"),
                ({**reserved, "checks": {check: "passed"}}, "missing-attempt-operation-time"),
                ({**reserved, "events": [witnessed], "checks": {check: "failed"}}, "missing-attempt-operation-time"),
                ({**reserved, "events": [oracle_result], "checks": {check: "passed"}}, None),
            ):
                with self.subTest(progress=progress):
                    preceding = {**interrupted, "receipt": {**interrupted["receipt"], "progress": progress}}
                    checked = read_back(doc={**bundle, "attempts": [preceding, *subsequent]}, pins=(None, release_sha))
                    step = hosted(checked)
                    self.assertEqual("unconfirmed", step["status"])
                    self.assertEqual("observed", step["attempts"][0]["executionStatus"])
                    self.assertEqual(reason, checked["recoveryReleaseVerification"].get("reason"))
                    self.assertEqual("PASS", step["attempts"][1]["terminal"]["test"])
            for held_back in (foreign_lock, bad_lock, changed_pin, no_authority):
                step = hosted(held_back)
                self.assertEqual("unconfirmed", step["status"])
                self.assertEqual([binding["id"]], step["unconfirmedRecoveryAttempts"])
                self.assertEqual("PASS", step["attempts"][1]["terminal"]["test"])
                self.assertFalse(held_back["operatorComplete"])
                self.assertFalse(held_back["success"])
            launch.assert_not_called()

    def test_operator_qualification_keeps_scope_inputs_and_retries_visible(self):
        steps = [row["id"] for row in self.plan["steps"] if row["route"] == "android-operator"]
        inputs = {key: self.binding[key] for key in runner.ANDROID_QUALIFICATION_INPUT}

        def attempt(step, serial, *, passed=True, retry=None, change=None):
            binding = {**self.binding, "step": step, "case": "pr10-" + step.replace("_", "-"),
                       "id": f"00000000-0000-4000-8000-{serial:012d}", **(change or {})}
            terminal = {**self.terminal, "test": "PASS" if passed else "NOT_PASSED", "exit": 0}
            receipt = self.finished(terminal, binding=binding)
            receipt["manifestSha256"] = f"{serial:064x}"
            return {"assignment": binding, "receipt": receipt, "retryOf": retry}

        def inspect(attempts):
            return runner.verify_android_qualification(self.plan, {
                "kind": "android-qualification", "planSha256": self.plan["planSha256"],
                "input": inputs, "attempts": attempts})

        complete = [attempt(step, index) for index, step in enumerate(steps, 1)]
        subset = inspect(complete[:5])
        self.assertFalse(subset["operatorComplete"])
        self.assertFalse(subset["success"])
        self.assertEqual(5, sum(row["status"] == "passed" for row in subset["steps"]))
        self.assertEqual(3, sum(row["status"] == "missing" for row in subset["steps"]))
        all_operator = inspect(complete)
        self.assertTrue(all_operator["operatorComplete"])
        self.assertFalse(all_operator["success"])
        self.assertEqual(3, sum(row["status"] == "outside-operator-evidence" for row in all_operator["steps"]))

        failed = attempt(steps[0], 50, passed=False)
        failed_id = failed["assignment"]["id"]
        recovered = attempt(steps[0], 51, retry=failed_id)
        ambiguous = inspect([failed, complete[0], *complete[1:]])
        self.assertFalse(ambiguous["operatorComplete"])
        self.assertEqual("ambiguous-attempts", next(row for row in ambiguous["steps"] if row["id"] == steps[0])["status"])
        resolved = inspect([failed, recovered, *complete[1:]])
        self.assertTrue(resolved["operatorComplete"])
        step = next(row for row in resolved["steps"] if row["id"] == steps[0])
        self.assertEqual([failed_id], step["earlierNonPassingAttempts"])
        self.assertEqual({"test": "NOT_PASSED", "exit": 0, "cleanup": "DONE"},
                         {key: step["attempts"][0]["terminal"][key] for key in ("test", "exit", "cleanup")})
        other_build = "0" * 64 if inputs["buildInfoSha256"] != "0" * 64 else "1" * 64
        different = attempt(steps[0], 52, change={"buildInfoSha256": other_build})
        wrong_input = inspect([different, *complete[1:]])
        matched = next(row for row in wrong_input["steps"] if row["id"] == steps[0])
        self.assertFalse(wrong_input["operatorComplete"])
        self.assertEqual("input-mismatch", matched["status"])
        self.assertEqual(["buildInfoSha256"], matched["attempts"][0]["inputDifferences"])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            inspect([complete[0], complete[0]])
        with self.assertRaisesRegex(ValueError, "retry"):
            inspect([complete[0], attempt(steps[0], 53, retry=complete[0]["assignment"]["id"])])
        reused = {**complete[1], "receipt": {**complete[1]["receipt"],
                                             "manifestSha256": complete[0]["receipt"]["manifestSha256"]}}
        with self.assertRaisesRegex(ValueError, "reuses a terminal manifest"):
            inspect([complete[0], reused])
        earlier = {**recovered, "receipt": {**recovered["receipt"], "progress": {
            **recovered["receipt"]["progress"], "phaseAt": "2000-01-01T10:00:00Z",
            "observedAt": "2000-01-01T10:00:00Z", "lastCompleted": None}}}
        with self.assertRaisesRegex(ValueError, "earlier than its predecessor"):
            inspect([failed, earlier])

        awaiting = attempt(steps[0], 54, retry=failed_id)
        awaiting["receipt"] = None
        awaiting_id = awaiting["assignment"]["id"]
        stale = {**earlier, "retryOf": awaiting_id}
        with self.assertRaisesRegex(ValueError, "earlier than its predecessor"):
            inspect([failed, awaiting, stale])
        later = attempt(steps[0], 55, retry=awaiting_id)
        chain = inspect([failed, awaiting, later])
        current = next(row for row in chain["steps"] if row["id"] == steps[0])
        self.assertEqual("passed", current["status"])
        self.assertEqual([failed_id, awaiting_id], current["earlierNonPassingAttempts"])
        self.assertIsNone(current["attempts"][1]["observedAt"])


        saved = {**complete[0], "assignment": {"schemaVersion": 1, **complete[0]["assignment"]},
                 "receipt": {"schemaVersion": 1, **complete[0]["receipt"]}}
        self.assertEqual("passed", next(row["status"] for row in inspect([saved])["steps"] if row["id"] == steps[0]))
        with self.assertRaisesRegex(ValueError, "schema"):
            inspect([{**saved, "receipt": {**saved["receipt"], "schemaVersion": True}}])
        with tempfile.TemporaryDirectory() as work, patch.object(runner, "run") as launch:
            evidence = Path(work) / "qualification.json"
            runner.save(evidence, {"schemaVersion": 1, "kind": "android-qualification",
                                   "planSha256": self.plan["planSha256"], "input": inputs, "attempts": [saved]})
            with patch.object(sys, "argv", ["test_runner.py", "--verify-android-local", str(evidence)]),                     redirect_stdout(io.StringIO()) as output:
                self.assertEqual(1, runner.main())
            report = json.loads(output.getvalue())
            self.assertEqual("android-operator-qualification", report["scope"])
            self.assertFalse(report["success"])
            launch.assert_not_called()


    def test_cli_validates_schema_without_launching(self):
        binding = {**self.binding, "sourceKind": "synthetic"}
        with tempfile.TemporaryDirectory() as work, patch.object(runner, "run") as launch, \
                patch.object(runner.subprocess, "run") as subprocess_run:
            planned = Path(work) / "binding.json"
            captured = Path(work) / "receipt.json"
            runner.save(planned, {"schemaVersion": 1, **binding})
            runner.save(captured, {"schemaVersion": 1, **self.finished(self.terminal, binding=binding)})
            args = ["test_runner.py", "--verify-android-local", str(planned), str(captured)]
            with patch.object(sys, "argv", args), redirect_stdout(io.StringIO()) as output:
                self.assertEqual(1, runner.main())
            report = json.loads(output.getvalue())
            self.assertEqual(["synthetic-evidence"], report["limitations"])
            self.assertEqual("unconfirmed", report["coverage"])
            self.assertEqual("full", report["reportedCoverage"])
            captured.write_text('{"schemaVersion":1,"schemaVersion":1}', encoding="utf-8")
            with patch.object(sys, "argv", args), patch("sys.stderr", new_callable=io.StringIO) as error:
                self.assertEqual(1, runner.main())
            self.assertEqual("duplicate Android evidence field", error.getvalue().strip())
            launch.assert_not_called()
            subprocess_run.assert_not_called()


class RunnerTest(unittest.TestCase):
    def test_builder_receipt_aliases_do_not_substitute_oracles_for_terminal(self):
        tree = "a" * 40
        source = "b" * 64
        common = {"actualTree": tree, "baseTree": "c" * 40, "sourceOnly": True,
                  "sourceReceiptSha": source, "sourceReceiptSha256": source, "utc": "2027-01-01T10:00:00Z"}
        with tempfile.TemporaryDirectory() as work:
            root = Path(work) / ("pr10-aaaaaaaa-00000000-0000-4000-8000-000000000001") / "evidence"
            apk = root / "apk-build" / "pair-and-dex-result.json"
            jvm = root / "jvm-tests" / "result.json"
            apk.parent.mkdir(parents=True)
            jvm.parent.mkdir(parents=True)
            base = {**common, "builderSlotReleased": True, "builderSlotReleasedAfterAssemble": True,
                    "build": {"exitCode": 0, "gradleJvmExitCode": 0,
                              "terminalSummary": ["BUILD SUCCESSFUL in 1s"]}, "dex": {"exitCode": 0}}
            runner.save(apk, base)
            ok = runner.verify_builder_receipt(apk)
            self.assertTrue(ok["phaseSuccess"])
            self.assertFalse(ok["qualificationPhaseComplete"])
            self.assertEqual(source, ok["sourceReceiptSha256"])
            self.assertIsNone(ok["terminal"]["finishedAt"])
            no_exit = {**base, "build": {"exitCode": None, "terminalSummary": ["BUILD SUCCESSFUL in 1s"]}}
            runner.save(apk, no_exit)
            partial = runner.verify_builder_receipt(apk)
            self.assertFalse(partial["phaseSuccess"])
            self.assertIsNone(partial["terminal"]["directExitCode"])
            self.assertEqual("successful", partial["terminal"]["logOutcome"])
            self.assertEqual("passed", partial["oracles"]["dex"])
            self.assertIs(partial["slot"]["released"], True)
            runner.save(apk, {**base, "build": {"exitCode": 0, "terminalSummary": ["BUILD FAILED in 1s"]}})
            contradictory = runner.verify_builder_receipt(apk)
            self.assertEqual("conflicting", contradictory["terminal"]["status"])
            self.assertFalse(contradictory["phaseSuccess"])

            for conflict in ({**base, "sourceReceiptSha256": "f" * 64},
                             {**base, "builderSlotReleasedAfterAssemble": False},
                             {**base, "build": {"exitCode": 1, "gradleJvmExitCode": 0}}):
                with self.subTest(conflict=conflict):
                    runner.save(apk, conflict)
                    with self.assertRaisesRegex(ValueError, "conflicting"):
                        runner.verify_builder_receipt(apk)
            task = ":app:compileDebugUnitTestJavaWithJavac"
            runner.save(jvm, {**common, "exitCode": 1, "firstFailingTask": task, "builderSlotReleased": True,
                              "modules": {"app": {"state": "NOT_RUN", "junitXmlFiles": 0}}})
            compile_failure = runner.verify_builder_receipt(jvm)
            self.assertFalse(compile_failure["phaseSuccess"])
            self.assertEqual("not-run", compile_failure["oracles"]["junitXml"])
            self.assertEqual({"stage": "compile-before-xml", "task": task}, compile_failure["terminal"]["firstFailure"])
            runner.save(jvm, {**common, "status": "BLOCKED", "exitCode": 0, "freshXmlVerified": True,
                              "firstFailingTask": task, "builderSlotReleased": True,
                              "modules": {"app": {"state": "NOT_RUN", "junitXmlFiles": 0}}})
            conflicted = runner.verify_builder_receipt(jvm)
            self.assertFalse(conflicted["phaseSuccess"])
            self.assertEqual(["junit-xml", "terminal"], conflicted["conflicts"])
            self.assertEqual({"freshVerified": True, "allModulesNotRun": True}, conflicted["junitXmlObservations"])
            self.assertEqual("compile-before-xml", conflicted["terminal"]["firstFailure"]["stage"])
            self.assertIs(conflicted["slot"]["released"], True)

            runner.save(jvm, {**common, "exitCode": 0, "freshXmlVerified": True,
                              "builderSlotReleasedAfterAssemble": True})
            self.assertIsNone(runner.verify_builder_receipt(jvm)["slot"]["released"])

    def test_durable_builder_receipt_keeps_recorded_phases_and_checks_bound_slot(self):
        identity = {"schemaVersion": 1, "attemptId": "00000000-0000-4000-8000-000000000001",
                    "phase": "jvm", "actualTree": "a" * 40, "baseTree": "b" * 40,
                    "sourceReceiptSha256": "c" * 64}
        start = "2027-01-01T10:00:00Z"
        finish = "2027-01-01T10:00:05Z"
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            launch = root / "gradle-start.json"
            terminal_file = root / "gradle-terminal.json"
            slot_file = root / "slot-release.json"
            aggregate = root / "gradle-receipt.json"
            runner.save(launch, {**identity, "startedUtc": start})
            active = runner.verify_builder_receipt(launch)
            self.assertEqual("started", active["terminal"]["state"])
            self.assertIsNone(active["terminal"]["directExitCode"])
            self.assertIsNone(active["slot"]["released"])
            self.assertFalse(active["phaseSuccess"])

            terminal = {"state": "exited", "startedUtc": start, "finishedUtc": finish, "exitCode": 0,
                        "logSha256": "d" * 64, "firstFailure": None}
            runner.save(terminal_file, {**identity, "terminal": terminal})
            stopped = runner.verify_builder_receipt(terminal_file)
            self.assertEqual(0, stopped["terminal"]["directExitCode"])
            self.assertIsNone(stopped["slot"]["released"])
            self.assertFalse(stopped["phaseSuccess"])

            digest = runner.read_builder_receipt(terminal_file)[1]
            slot = {"released": True, "checkedUtc": "2027-01-01T10:00:06Z",
                    "evidence": {"kind": "windows-tasklist-after-child", "status": "empty",
                                 "matchingProcesses": 0}}
            released = {**identity, "terminalSha256": digest, "slot": slot}
            runner.save(slot_file, released)
            self.assertIs(runner.verify_builder_receipt(slot_file)["slot"]["released"], True)
            source = {key: identity[key] for key in ("actualTree", "baseTree", "sourceReceiptSha256")}
            binding = {**identity, "terminalSha256": digest}
            xml = root / "junit-xml-result.json"
            events = root / "method-events-result.json"
            module_counts = {"app": 11, "engine": 88, "vpn": 186}
            xml_observation = {"status": "PASS", "modules": {module: {
                "tests": count, "expectedTests": count, "catalogExact": True, "fresh": True}
                for module, count in module_counts.items()}}
            runner.save(xml, {**source, **xml_observation})
            oracles = {"dex": {"status": "not_applicable", "receiptSha256": None},
                       "junitXml": {"status": "pass", "receiptSha256": runner.read_builder_receipt(xml)[1]},
                       "methodEvents": {"status": "unavailable", "receiptSha256": None}}
            combined = {**released, "terminal": terminal, "oracles": oracles}
            runner.save(aggregate, combined)
            prior = runner.verify_builder_receipt(aggregate)
            self.assertEqual("unbound", prior["oracleVerification"]["junitXml"])
            self.assertFalse(prior["phaseSuccess"])
            self.assertIsNone(prior["diagnosticCoverageComplete"])
            runner.save(xml, {**binding, **xml_observation})
            oracles["junitXml"]["receiptSha256"] = runner.read_builder_receipt(xml)[1]
            runner.save(aggregate, combined)
            passed = runner.verify_builder_receipt(aggregate)
            self.assertTrue(passed["phaseSuccess"])
            self.assertEqual("unavailable", passed["oracles"]["methodEvents"])
            self.assertFalse(passed["qualificationPhaseComplete"])
            observed = {module: {"status": "observed", "accepted": count, "distinctMethods": count,
                                 "methodsMatchingXml": count, "rejected": 0, "eventMethodsWithoutXml": 0,
                                 "xmlMethodsWithoutEvents": 0} for module, count in module_counts.items()}
            for missing in (1, 0):
                with self.subTest(missing=missing):
                    runner.save(events, {**binding, "status": "PASS", "modules": {**observed, "vpn": {
                        **observed["vpn"], "xmlMethodsWithoutEvents": missing}}})
                    runner.save(aggregate, {**combined, "oracles": {**oracles, "methodEvents": {
                        "status": "pass", "receiptSha256": runner.read_builder_receipt(events)[1]}}})
                    observed_phase = runner.verify_builder_receipt(aggregate)
                    self.assertTrue(observed_phase["phaseSuccess"])
                    self.assertEqual(not missing, observed_phase["diagnosticCoverageComplete"])
                    self.assertEqual(not missing, observed_phase["qualificationPhaseComplete"])
            reference = runner.read_builder_receipt(aggregate)[0]
            other = {**identity, "attemptId": "00000000-0000-4000-8000-000000000002"}
            runner.save(terminal_file, {**other, "terminal": terminal})
            other_digest = runner.read_builder_receipt(terminal_file)[1]
            runner.save(slot_file, {**released, **other, "terminalSha256": other_digest})
            runner.save(aggregate, {**reference, **other, "terminalSha256": other_digest})
            replayed = runner.verify_builder_receipt(aggregate)
            self.assertEqual("conflicting", replayed["oracleVerification"]["junitXml"])
            self.assertEqual("conflicting", replayed["oracleVerification"]["methodEvents"])
            self.assertFalse(replayed["qualificationPhaseComplete"])
            self.assertEqual(0, replayed["terminal"]["directExitCode"])
            self.assertIs(replayed["slot"]["released"], True)
            runner.save(terminal_file, {**identity, "terminal": terminal})
            runner.save(slot_file, released)
            runner.save(aggregate, reference)
            runner.save(xml, {**source, "status": "PASS"})
            unbound = runner.verify_builder_receipt(aggregate)
            self.assertEqual("conflicting", unbound["oracleVerification"]["junitXml"])
            self.assertFalse(unbound["phaseSuccess"])
            self.assertEqual(0, unbound["terminal"]["directExitCode"])
            self.assertIs(unbound["slot"]["released"], True)

            runner.save(slot_file, {**released, "terminalSha256": "0" * 64})
            with self.assertRaisesRegex(ValueError, "slot does not match"):
                runner.verify_builder_receipt(aggregate)
            runner.save(slot_file, released)
            runner.save(aggregate, {**combined, "oracles": {**oracles, "junitXml": {
                "status": "pass", "receiptSha256": None}}})
            with self.assertRaisesRegex(ValueError, "oracle provenance"):
                runner.verify_builder_receipt(aggregate)

            assemble = {**identity, "phase": "assemble"}
            runner.save(terminal_file, {**assemble, "terminal": terminal})
            digest = runner.read_builder_receipt(terminal_file)[1]
            released = {**assemble, "terminalSha256": digest, "slot": slot}
            runner.save(slot_file, released)
            dex = root / "dex-result.json"
            direct = {**assemble, "status": "PASS", "terminalSha256": digest, "exitCode": 0,
                      "scriptSha256": "1" * 64, "logSha256": "2" * 64,
                      "apkSha256": dict.fromkeys(("app", "androidTest", "release"), "3" * 64)}
            for tied in (True, False):
                with self.subTest(dex_terminal_match=tied):
                    runner.save(dex, {**direct, "terminalSha256": digest if tied else "4" * 64})
                    runner.save(aggregate, {**released, "terminal": terminal, "oracles": {
                        "dex": {"status": "pass", "receiptSha256": runner.read_builder_receipt(dex)[1]},
                        "junitXml": {"status": "not_applicable", "receiptSha256": None},
                        "methodEvents": {"status": "not_applicable", "receiptSha256": None}}})
                    dex_report = runner.verify_builder_receipt(aggregate)
                    self.assertEqual(tied, dex_report["phaseSuccess"])
                    self.assertEqual(tied, dex_report["qualificationPhaseComplete"])
                    self.assertEqual(0, dex_report["terminal"]["directExitCode"])

    def test_lint_builder_reconciles_two_separate_reports_before_qualifying(self):
        identity = {"schemaVersion": 1, "attemptId": "00000000-0000-4000-8000-000000000001",
                    "phase": "lint", "actualTree": "a" * 40, "baseTree": "b" * 40,
                    "sourceReceiptSha256": "c" * 64}
        start = "2027-01-01T10:00:00Z"
        finish = "2027-01-01T10:00:05Z"
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            terminal_file = root / "gradle-terminal.json"
            slot_file = root / "slot-release.json"
            aggregate = root / "lint-result.json"
            (root / "reports").mkdir()
            terminal = {"state": "exited", "startedUtc": start, "finishedUtc": finish, "exitCode": 0,
                        "logSha256": "d" * 64, "firstFailure": None}
            runner.save(terminal_file, {**identity, "terminal": terminal})
            _, terminal_sha = runner.read_builder_receipt(terminal_file)
            linked = {**identity, "terminalSha256": terminal_sha}
            slot = {"released": True, "checkedUtc": "2027-01-01T10:00:06Z",
                    "evidence": {"kind": "windows-tasklist-after-child", "status": "empty", "matchingProcesses": 0}}
            runner.save(slot_file, {**linked, "slot": slot})
            _, slot_sha = runner.read_builder_receipt(slot_file)
            combined = {**linked, "status": "PASS", "directExitCode": 0, "summary": [],
                        "slotReceiptSha256": slot_sha, "slotReleased": True, "dryGraphReceiptSha256": "e" * 64,
                        "preExecutionStop": {}, "tasks": {}, "sourceFilesReverified": 1,
                        "previousReceiptsAndApkHashesUnchanged": True, "legacy3aAnd39ebfHashesVerified": True}

            def oracle(variant, severity="Warning", **changes):
                task = runner.BUILDER_LINT_TASKS[variant]
                xml_bytes = f'<issues format="6"><issue id="Example" severity="{severity}" /></issues>'.encode()
                expected = runner.BUILD_OUTPUTS[task]
                retained = "reports/" + Path(expected).name
                (root / retained).write_bytes(xml_bytes)
                xml = {"original": expected, "retained": retained, "bytes": len(xml_bytes),
                       "sha256": runner.hashlib.sha256(xml_bytes).hexdigest(), "fresh": True}
                policy = severity not in ("Error", "Fatal")
                report = {**linked, "status": "PASS" if policy else "FAIL", "task": task,
                          "gradleTaskSucceeded": True, "xmlFormatValid": True, "policyPassed": policy,
                          "issues": 1, "severities": {severity: 1}, "reports": {"xml": xml, "txt": {}, "html": {}},
                          **changes}
                filename = f"lint-{variant}-result.json"
                runner.save(root / filename, report)
                _, digest = runner.read_builder_receipt(root / filename)
                combined["tasks"][variant] = {"file": filename, "receiptSha256": digest, "xmlSha256": xml["sha256"],
                                             "issues": 1, "severities": {severity: 1}}

            def verify():
                runner.save(aggregate, combined)
                return runner.verify_builder_receipt(aggregate)

            oracle("debug")
            oracle("release")
            passed = verify()
            self.assertTrue(passed["qualificationPhaseComplete"])
            self.assertEqual(passed["tasks"]["debug"]["xmlSha256"], passed["tasks"]["release"]["xmlSha256"])
            self.assertNotEqual(passed["tasks"]["debug"]["receiptSha256"], passed["tasks"]["release"]["receiptSha256"])
            oracle("release", task=":app:lintDebug")
            crossed = verify()
            self.assertEqual("passed", crossed["tasks"]["debug"]["status"])
            self.assertEqual("unconfirmed", crossed["tasks"]["release"]["status"])
            self.assertFalse(crossed["qualificationPhaseComplete"])

            oracle("release", terminalSha256="0" * 64)
            self.assertEqual("unconfirmed", verify()["tasks"]["release"]["status"])
            oracle("release", severity="Error")
            denied = verify()
            self.assertFalse(denied["qualificationPhaseComplete"])
            self.assertEqual("not-passed", denied["tasks"]["release"]["status"])
            self.assertEqual({"Error": 1}, denied["tasks"]["release"]["severities"])
            self.assertEqual(0, denied["terminal"]["directExitCode"])
            self.assertIs(denied["slot"]["released"], True)

            oracle("release")
            (root / "reports/lint-results-release.xml").unlink()
            missing = verify()
            self.assertFalse(missing["qualificationPhaseComplete"])
            self.assertEqual("missing-task-evidence", missing["tasks"]["release"]["reason"])
            runner.save(slot_file, {**linked, "slot": slot, "terminalSha256": "1" * 64})
            with self.assertRaisesRegex(ValueError, "slot does not match"):
                verify()

    def test_android_ci_plan_requires_known_unique_registration(self):
        workflow = (runner.ROOT / ".github/workflows/android-build.yml").read_text(encoding="utf-8")
        catalog = runner.read(runner.CATALOG)["checks"]
        sections = workflow.split("      - name: ")
        host = next("      - name: " + section for section in sections
                    if "\n        id: host_runner_tests\n" in section)
        guest = next("      - name: " + section for section in sections
                     if "\n        id: device_tests\n" in section)
        plan_call = "          ci_progress_run_host_stage plan python3 -B scripts/test_runner.py --validate-plan\n"
        host_call = "          ci_progress_run_host_stage registered-tests python3 -B scripts/test_runner.py --portable-host ci\n"
        untracked = "      - name: Preparation\n        id: preparation\n        run: printf setup\n"
        plan = runner.android_ci_plan(catalog, workflow)
        self.assertEqual(plan, runner.android_ci_plan(catalog, workflow.replace(host, host + untracked, 1)))
        self.assertEqual(11, len(plan["steps"]))
        self.assertEqual(["CHECK-1B-HOST"], plan["steps"][0]["local"])
        self.assertTrue(all(step["executionStatus"] == "not_started" for step in plan["steps"]))
        for invalid in (
            host.replace("        # test-plan: CHECK-1B-HOST\n", ""),
            host.replace("CHECK-1B-HOST", "CHECK-UNKNOWN"),
            host.replace("CHECK-1B-HOST", "CHECK-1B-HOST CHECK-1B-HOST"),
            host.replace("CHECK-1B-HOST", "CHECK-1B-CI"),
            host.replace("--portable-host ci", "--portable-host quick"),
            host.replace(plan_call + host_call, host_call + plan_call),
            host.replace(plan_call, ""),
            host.replace(host_call, host_call + host_call),
            host.replace("host_stage plan ", "host_stage registered-tests "),
            host.replace("ci_progress_run_host_stage registered-tests ", ""),
            host.replace("source .github/scripts/ci-progress.sh", "source other.sh"),
            host.replace("          ci_progress host finish-pass run\n", ""),
            host.replace("        run: |\n", "        if: false\n        run: |\n"),
            host.replace("        run: |\n", "        shell: bash {0}\n        run: |\n"),
            host.replace("        run: |\n", "        continue-on-error: true\n        run: |\n"),
            host + host,
            "",
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.assertNotEqual(host, invalid)
                runner.android_ci_plan(catalog, workflow.replace(host, invalid, 1))

        local = runner.android_local_plan(catalog, workflow)
        self.assertEqual([step["id"] for step in plan["steps"]], [step["id"] for step in local["steps"]])
        self.assertTrue(all(step["coverage"] == "unconfirmed" for step in local["steps"]))
        by_id = {step["id"]: step for step in local["steps"]}
        self.assertEqual("linux-host", by_id["kernel_ops_pcap"]["route"])
        self.assertIn("uid-and-trace-receipts", by_id["application_scope_tests"]["requires"])
        for step in local["steps"]:
            with self.subTest(step=step["id"]):
                self.assertEqual(int(step["route"] == "android-operator"), step["requires"].count("release-receipt"))
        self.assertIn("syn-blackhole", by_id["extended_transport_tests"]["requires"])
        self.assertIn("self-target-saf", by_id["hosted_export"]["requires"])
        self.assertIn("chooser-save-cancel", by_id["hosted_export"]["requires"])
        for unmatched in (workflow.replace("id: hosted_session_export\n", "id: another_export\n"),
                          workflow.replace(guest, guest + guest.replace("id: device_tests", "id: additional_guest"), 1)):
            with self.assertRaisesRegex(ValueError, "no local launch assessment"):
                runner.android_local_plan(catalog, unmatched)
        for step, required, changed in (
                ("hosted_export", "CHECK-1B-CI", "CHECK-1B-HOST"),
                ("device_tests", "CHECK-1B-AVD CHECK-1B-CI", "CHECK-1B-CI")):
            registration = f"id: {step}\n        # test-plan: {required}\n"
            altered = workflow.replace(registration, f"id: {step}\n        # test-plan: {changed}\n", 1)
            self.assertNotEqual(workflow, altered)
            for inspect in (runner.android_ci_plan, runner.android_local_plan):
                with self.subTest(step=step, inspect=inspect.__name__), self.assertRaisesRegex(ValueError, step):
                    inspect(catalog, altered)

    def test_selected_plan_and_doctor_use_the_execution_selection(self):
        commands = ("--plan", "--doctor")
        tool = {"present": True, "ready": True}
        environment = {"os": "Windows", "tools": {"git": tool, "python": tool}}
        plans = []
        for command in commands:
            with patch.object(sys, "argv", ["test_runner.py", command, "--only", "CHECK-PRIVACY"]), \
                    patch.object(runner, "invocation_environment", return_value=(BASELINE, environment, None)) as probe, \
                    patch.object(runner, "run") as execute, redirect_stdout(io.StringIO()) as output:
                self.assertEqual(runner.main(), 0)
                execute.assert_not_called()
                self.assertEqual(probe.call_count, int(command == "--doctor"))
                plans.append(json.loads(output.getvalue()))
        self.assertEqual(plans[0]["plan"], plans[1]["plan"])
        self.assertEqual(plans[0]["plan"]["selected"], ["CHECK-PRIVACY", "CHECK-PRIVACY-WORKTREE"])
        self.assertEqual(plans[0]["executionStatus"], "not_started")
        self.assertTrue(plans[1]["scenarioReady"])

    def test_selected_plan_rejects_duplicate_requests_before_probing(self):
        args = ["test_runner.py", "--plan", "--only", CHECK["id"], CHECK["id"]]
        with patch.object(sys, "argv", args), patch.object(runner, "invocation_environment") as probe, \
                patch("sys.stderr", new_callable=io.StringIO) as error:
            self.assertEqual(runner.main(), 1)
            self.assertIn("duplicate selected check ID", error.getvalue())
            probe.assert_not_called()

    def test_reconciliation_requires_one_pass_for_every_planned_check(self):
        passed = {"id": "A", "status": "passed"}
        check = {"id": "B", "status": "passed"}
        for rows, field, keys in (
                ([passed, check], "notPassed", []),
                ([passed], "missing", ["B"]),
                ([passed, passed, check], "duplicate", ["A"]),
                ([passed, check, {**check, "id": "C"}], "unexpected", ["C"]),
                ([passed, {**check, "status": "not_started"}], "notPassed", ["B"]),
                ([passed, {**check, "status": "collection_error"}], "notPassed", ["B"])):
            with self.subTest(rows=rows):
                result = runner.reconcile_checks(["A", "B"], rows)
                self.assertEqual(result[field], keys)
                self.assertEqual(result["success"], not keys)
        with self.assertRaisesRegex(ValueError, "duplicate expected"):
            runner.reconcile_checks(["A", "A"], [passed])

    def test_run_proves_plan_and_retained_executor_result(self):
        def scenario(check, directory, environment, revision, run_id):
            partial = runner.read(directory.parent / "summary.json")
            self.assertEqual(partial["activeCheck"], check["id"])
            self.assertFalse(partial["success"])
            return {"status": "passed", "exitCode": 0, "execution": {"status": "passed", "exitCode": 0},
                    "collection": {"status": "complete"}, "evidence": {"success": True},
                    "origin": runner.origin_for(revision, run_id)}

        destination = Path(tempfile.mkdtemp()) / "result"
        self.addCleanup(shutil.rmtree, destination.parent)
        with patch.object(runner, "invocation_environment", return_value=(BASELINE, ENVIRONMENT, None)), \
                patch.object(runner, "source_revision", return_value=BASELINE), \
                patch.object(runner, "scenario_outcome", side_effect=scenario), redirect_stdout(io.StringIO()):
            self.assertEqual(runner.run_checks([CHECK], {CHECK["id"]}, destination, {}), 0)
        path = destination / "summary.json"
        saved = runner.read(path)
        self.assertTrue(runner.verify_run(path, saved, [CHECK], [CHECK], None)["success"])
        with self.assertRaisesRegex(ValueError, "does not match"):
            runner.verify_run(path, {**saved, "checks": []}, [CHECK], [CHECK], None)
        with self.assertRaisesRegex(ValueError, "does not match"):
            runner.verify_run(path, {**saved, "checks": saved["checks"] * 2}, [CHECK], [CHECK], None)
        forged = dict(saved, observedAt="private observation", success=False)
        forged["checks"] = [{**saved["checks"][0], "status": "failed", "startedAt": "private start",
                             "elapsedMs": {"private": "path"},
                             "evidence": {"complete": False, "nonPassingCases": {"UnknownSuite.unregisteredCase": "errors"}}}]
        forged["reconciliation"], _ = runner.run_verdict(forged)
        for active in ("unregistered-id", {"private": "token"}):
            with self.assertRaisesRegex(ValueError, "active check"):
                runner.verify_run(path, {**forged, "activeCheck": active}, [CHECK], [CHECK], None)
        concealed = runner.verify_run(path, forged, [CHECK], [CHECK], None)["diagnosis"]
        self.assertIsNone(concealed["observedAt"])
        self.assertIsNone(concealed["checks"][0]["startedAt"])
        self.assertIsNone(concealed["checks"][0]["checkElapsedMs"])
        self.assertEqual({}, concealed["checks"][0]["nonPassingCases"])
        (destination / CHECK["id"] / "result.json").unlink()
        with self.assertRaises(FileNotFoundError):
            runner.verify_run(path, saved, [CHECK], [CHECK], None)

    def test_interruption_keeps_the_started_check_open_and_never_passes(self):
        with tempfile.TemporaryDirectory() as work:
            destination = Path(work) / "result"
            path = destination / "summary.json"

            def interrupt_preparation(*args):
                saved = runner.read(path)
                self.assertEqual(saved["phase"], "preparation")
                report = runner.verify_run(path, saved, [CHECK], [CHECK], None)
                self.assertFalse(report["finished"] or report["success"])
                self.assertEqual(report["reconciliation"]["notPassed"], [CHECK["id"]])
                raise KeyboardInterrupt

            with patch.object(runner, "invocation_environment", side_effect=interrupt_preparation), \
                    patch.object(runner, "scenario_outcome") as scenario:
                with self.assertRaises(KeyboardInterrupt):
                    runner.run_checks([CHECK], {CHECK["id"]}, destination, {})
                scenario.assert_not_called()
            self.assertEqual(runner.read(path)["runnerError"], "KeyboardInterrupt")

        with tempfile.TemporaryDirectory() as work, \
                patch.object(runner, "invocation_environment", return_value=(BASELINE, ENVIRONMENT, None)), \
                patch.object(runner, "source_revision", return_value=BASELINE), \
                patch.object(runner, "scenario_outcome", side_effect=KeyboardInterrupt):
            destination = Path(work) / "result"
            with self.assertRaises(KeyboardInterrupt):
                runner.run_checks([CHECK], {CHECK["id"]}, destination, {})
            path = destination / "summary.json"
            saved = runner.read(path)
            self.assertEqual(saved["activeCheck"], CHECK["id"])
            self.assertEqual(saved["runnerError"], "KeyboardInterrupt")
            report = runner.verify_run(path, saved, [CHECK], [CHECK], None)
            self.assertFalse(report["success"])
            diagnosis = report["diagnosis"]["checks"][0]
            self.assertEqual(("passed", "not_started", None),
                             (diagnosis["expected"], diagnosis["observed"], diagnosis["processExit"]))
            self.assertIn("итог процесса не записан", diagnosis["phases"][0]["message"])
            self.assertIsNotNone(diagnosis["startedAt"])
            self.assertIsNone(diagnosis["finishedAt"])
            self.assertIsNone(diagnosis["checkElapsedMs"])
            self.assertEqual(saved["diagnosis"], {key: value for key, value in report["diagnosis"].items()
                                                  if key != "activeExecution"})
            self.assertEqual("unconfirmed", report["diagnosis"]["activeExecution"]["status"])
        with tempfile.TemporaryDirectory() as work, \
                patch.object(runner, "invocation_environment", return_value=(BASELINE, ENVIRONMENT, None)), \
                patch.object(runner, "source_revision", return_value=BASELINE), \
                patch.object(runner, "execute", return_value=(0, False, None)), \
                patch.object(runner, "collect_scenario", side_effect=KeyboardInterrupt):
            destination = Path(work) / "result"
            with self.assertRaises(KeyboardInterrupt):
                runner.run_checks([CHECK], {CHECK["id"]}, destination, {})
            path = destination / "summary.json"
            saved = runner.read(path)
            report = runner.verify_run(path, saved, [CHECK], [CHECK], None)
            self.assertFalse(report["success"])
            process = report["diagnosis"]["activeExecution"]
            self.assertEqual(0, process["exitCode"])
            self.assertGreaterEqual(process["elapsedMs"], 0)
            self.assertIsNone(report["diagnosis"]["checks"][0]["finishedAt"])
            event_path = destination / CHECK["id"] / "execution-progress.json"
            event = runner.read(event_path)
            self.assertEqual(CHECK["id"], event["check"])
            legacy = {key: value for key, value in event.items() if key != "check"}
            for invalid in (
                    {**event, "origin": {**event["origin"], "runId": "0"}},
                    {**event, "check": "CHECK-OTHER"},
                    {**event, "startedAt": "2000-01-01T00:00:00+00:00"},
                    legacy):
                with self.subTest(checkpoint=invalid):
                    runner.save(event_path, invalid)
                    self.assertEqual("unconfirmed", runner.verify_run(path, saved, [CHECK], [CHECK], None)
                                     ["diagnosis"]["activeExecution"]["status"])

    def test_portable_archive_failure_does_not_replace_exit_or_ci_reason(self):
        document = runner.read(runner.CATALOG)
        _, methods = runner.registered_host_suite(document)
        save = runner.save
        for failed, name in ((False, "process.json"), (False, "outcome.json"),
                             (True, "process.json"), (True, "outcome.json")):
            with self.subTest(failed=failed, checkpoint=name), tempfile.TemporaryDirectory() as work:
                output = Path(work) / "portable"
                rows = {field: [] for field in runner.UNITTEST_OUTCOMES}
                rows.update(ran=len(methods), passed=methods[1:] if failed else methods,
                            errors=methods[:1] if failed else [])

                def worker(command, log, environment, *, timeout=None):
                    save(log.parent / "unittest.json", rows)
                    return int(failed), False, None

                def fail_checkpoint(path, payload):
                    if path.name == name:
                        raise OSError("private path")
                    save(path, payload)

                with (patch.object(runner.platform, "system", return_value="Linux"),
                      patch.object(runner.shutil, "which", return_value="bash"),
                      patch.object(runner, "execute", side_effect=worker),
                      patch.object(runner, "save", side_effect=fail_checkpoint),
                      patch.object(runner, "emit_ci_host_failure") as notice,
                      patch.object(sys, "stderr", new_callable=io.StringIO) as error,
                      redirect_stdout(io.StringIO()) as console):
                    self.assertEqual(int(failed), runner.portable_host(document, "ci", {}, archive=output))
                self.assertNotIn("private path", error.getvalue())
                self.assertIn(name, error.getvalue())
                if failed:
                    notice.assert_called_once_with("test-error", {}, case_code="H01", secondary_cleanup=False)
                    self.assertIn("test-error", console.getvalue())
                else:
                    notice.assert_not_called()
                    self.assertIn("PASS", console.getvalue())

    def test_portable_timeout_preserves_separate_cleanup_observation(self):
        with tempfile.TemporaryDirectory() as work, patch.object(runner.subprocess, "Popen") as launch:
            process = launch.return_value
            process.returncode = 47
            process.wait.side_effect = subprocess.TimeoutExpired("synthetic", 1)
            with patch.object(runner, "cancellation_warning", return_value="could not confirm cancellation cleanup"):
                code, cancelled, warning = runner.execute(["synthetic"], Path(work) / "stdout.log", {}, timeout=1)
        self.assertEqual((47, False), (code, cancelled))
        self.assertTrue(runner.executor_timed_out(warning))
        self.assertTrue(runner.host_cleanup_warning(warning))
        self.assertEqual(("worker", True), runner.ci_host_failure(code, cancelled, warning, True, None))

    def test_portable_method_evidence_distinguishes_failure_and_error_before_final_outcome(self):
        class Example(unittest.TestCase):
            def test_assertion(self):
                self.assertEqual("synthetic-noise-that-must-stay-private", "distinct-synthetic-value")

            def test_runtime(self):
                class Unavailable:
                    def __eq__(self, other):
                        raise RuntimeError("synthetic-noise-that-must-stay-private")

                self.assertEqual(Unavailable(), Unavailable())

            def test_interruption(self):
                raise KeyboardInterrupt

        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            archive = root / "archive"
            archive.mkdir()
            tests = [Example(name) for name in ("test_assertion", "test_runtime", "test_interruption")]
            cases = [test.id().split(".", 1)[1] for test in tests]
            runner.save(archive / "invocation.json", {"attempt": "example", "check": "CHECK-1B-HOST", "cases": cases,
                                                      "source": "scripts/tests/test_test_runner.py"})
            (root / "portable-evidence-directory").write_text(str(archive), encoding="utf-8")
            suite = unittest.TestSuite(tests)
            with patch.object(sys, "stderr", new_callable=io.StringIO), self.assertRaises(KeyboardInterrupt):
                runner.run_unittest(suite, root)
            self.assertFalse((root / "unittest.json").is_file())
            data = (archive / "methods.jsonl").read_text(encoding="utf-8")
            records = [json.loads(line) for line in data.splitlines()]
            self.assertNotIn("synthetic-noise", data)
            self.assertEqual(["start", "failure", "finish"] * 2 + ["start"], [row["event"] for row in records])
            first, second = [row for row in records if row["event"] == "failure"]
            self.assertEqual(["failure", "error"], [first["observed"], second["observed"]])
            self.assertEqual(("assertEqual", "equal", "distinct"),
                             (first["assertion"], first["expectedRelation"], first["observedRelation"]))
            self.assertEqual(["AssertionError", "RuntimeError"], [first["failureType"], second["failureType"]])
            self.assertTrue(first["sourceLine"] > 0 and second["sourceLine"] > 0)
            self.assertNotIn("assertion", second)
            self.assertEqual({("example", "CHECK-1B-HOST")}, {(row["attempt"], row["check"]) for row in records})
            self.assertEqual(cases[-1], records[-1]["case"])
            self.assertIsNone(records[-1]["limitMs"])
            self.assertNotIn("elapsedMs", records[-1])

    def test_portable_validator_uses_named_catalog_and_primary_exit(self):
        document = runner.read(runner.CATALOG)
        check, = runner.selected_checks(document, ["CHECK-1B-HOST"])
        group = check["portableQuickClass"]
        expected = [case for case in runner.python_cases(check) if case.startswith(group + ".")]
        for mode in ("complete", "missing", "duplicate", "nonzero", "timeout", "cleanup"):
            def execute(command, log, environment, *, timeout):
                self.assertEqual(timeout, 60)
                self.assertEqual(command[-2:], ["--test-class", group])
                cases = {"missing": expected[:-1], "duplicate": expected + expected[:1]}.get(mode, expected)
                data = {outcome: [] for outcome in runner.UNITTEST_OUTCOMES}
                data.update(passed=cases, ran=len(cases))
                if mode == "cleanup":
                    data.update(passed=cases[1:], failures=cases[:1])
                runner.save(log.parent / "unittest.json", data)
                if mode == "cleanup":
                    return 1, False, "process group remains after leader exit"
                return int(mode == "nonzero"), False, "executor timed out" if mode == "timeout" else None

            with self.subTest(mode=mode), patch.object(runner, "execute", side_effect=execute), \
                    patch.object(runner, "emit_ci_host_failure") as emit, \
                    redirect_stdout(io.StringIO()) as output:
                self.assertEqual(runner.portable_host(document, "quick", {}), int(mode != "complete"))
                self.assertIn("PASS" if mode == "complete" else "FAIL", output.getvalue())
                emit.assert_not_called()
                if mode != "complete":
                    report = json.loads(output.getvalue().splitlines()[0])
                    self.assertEqual(len(expected), report["expectedResults"])
                    if mode == "timeout":
                        self.assertEqual("timeout", report["reason"])
                    if mode == "duplicate":
                        self.assertFalse(report["verifiedCompleteResult"])
                    if mode == "cleanup":
                        self.assertEqual({expected[0]: "failures"}, report["nonPassingCases"])
                        self.assertEqual("unconfirmed", report["cleanup"])

        _, cases = runner.registered_host_suite(document)
        first, second = cases[:2]
        with tempfile.TemporaryDirectory() as work, patch.object(runner, "execute",
                return_value=(1, False, "process group remains after leader exit")), \
                patch.object(runner, "collect_scenario") as collect:
            path = Path(work)
            data = {outcome: [] for outcome in runner.UNITTEST_OUTCOMES}
            data.update(passed=cases[1:], failures=cases[:1], ran=len(cases))
            runner.save(path / "unittest.json", data)
            row = runner.execute_scenario(check, path, {}, BASELINE, "1")
            collect.assert_not_called()
            diagnosis = runner.describe_local_run({"checks": [
                {**row, "id": check["id"], "selected": True, "applicable": True},
            ]})["checks"][0]
            self.assertEqual({first: "failures"}, diagnosis["nonPassingCases"])
            self.assertEqual("unconfirmed", diagnosis["cleanup"])
            self.assertEqual("failed", diagnosis["observed"])
            runner.save(path / "result.json", row)
            self.assertEqual({first: "failures"}, runner.verified_local_cases(check, path, row, row["origin"])["nonPassingCases"])
            replaced = {**data, "passed": [first, *cases[2:]], "failures": [second]}
            runner.save(path / "unittest.json", replaced)
            self.assertTrue(runner.unittest_evidence(path / "unittest.json", len(cases), cases)["complete"])
            self.assertIsNone(runner.verified_local_cases(check, path, row, row["origin"]))
            (path / "unittest.json").write_text(json.dumps(data), encoding="utf-16")
            with self.assertRaises(UnicodeDecodeError):
                runner.unittest_evidence(path / "unittest.json", len(cases), cases)
        self.assertEqual([("H01", first), ("H02", second)], list(runner.host_case_codes(cases).items())[:2])
        hundred_cases = [f"HostCase.test_{position}" for position in range(1, 101)]
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "unittest.json"
            hundredth = {field: [] for field in runner.UNITTEST_OUTCOMES}
            hundredth.update(ran=100, passed=hundred_cases[:-1], failures=hundred_cases[-1:])
            runner.save(path, hundredth)
            self.assertEqual(runner.host_case_codes(hundred_cases)["H100"], hundred_cases[-1])
            self.assertEqual(runner.unittest_evidence(path, 100, hundred_cases, include_host_case=True)["hostCase"],
                             "H100")

        def result(*, failures=(), errors=(), missing=(), skipped=()):
            excluded = set(failures + errors + missing + skipped)
            data = {field: [] for field in runner.UNITTEST_OUTCOMES}
            data.update(passed=[case for case in cases if case not in excluded], failures=list(failures),
                        errors=list(errors), skipped=list(skipped), ran=len(cases) - len(missing))
            return data

        cleanup = "process group remains after leader exit"
        states = (
            ("success", result(), (0, False, None), None, None, False),
            ("first failure", result(failures=(first,)), (1, False, None), "test-failure", "H01", False),
            ("second failure", result(failures=(second,)), (1, False, None), "test-failure", "H02", False),
            ("first error", result(errors=(first,)), (1, False, None), "test-error", "H01", False),
            ("second error", result(errors=(second,)), (1, False, None), "test-error", "H02", False),
            ("multiple", result(failures=(first, second)), (1, False, None), "test-failure", None, False),
            ("mixed", result(failures=(first,), errors=(second,)), (1, False, None), "test-error", None, False),
            ("partial failure", result(failures=(first,), missing=(second,)), (1, False, None), "tests-incomplete", None, False),
            ("skipped", result(skipped=(first,)), (0, False, None), "tests-incomplete", None, False),
            ("no evidence", None, (1, False, None), "result-missing", None, False),
            ("abnormal exit", result(errors=(first,)), (42, False, None), "worker", None, False),
            ("wrong status", result(failures=(first,)), (0, False, None), "verification", None, False),
            ("cleanup", result(), (0, False, cleanup), "worker-cleanup", None, False),
            ("failure with residue", result(failures=(first,)), (1, False, cleanup), "test-failure", "H01", True),
            ("cancelled without residue", None, (None, True, None), "interrupted", None, False),
            ("cancelled with residue", None, (None, True, cleanup), "interrupted", None, True),
        )
        for label, payload, outcome, detail, case_code, secondary in states:
            def execute_ci(command, log, environment, *, timeout):
                self.assertIsNone(timeout)
                self.assertNotIn("--test-class", command)
                if payload is not None:
                    runner.save(log.parent / "unittest.json", payload)
                return outcome

            with self.subTest(state=label), patch.object(runner.platform, "system", return_value="Linux"), \
                    patch.object(runner.shutil, "which", return_value="bash"), \
                    patch.object(runner, "execute", side_effect=execute_ci), \
                    patch.object(runner, "emit_ci_host_failure") as emit, redirect_stdout(io.StringIO()) as output:
                self.assertEqual(runner.portable_host(document, "ci", {}), int(detail is not None))
                self.assertIn("PASS" if detail is None else "FAIL", output.getvalue())
                if detail is None:
                    emit.assert_not_called()
                else:
                    emit.assert_called_once_with(detail, {}, case_code=case_code, secondary_cleanup=secondary)

        def corrupt_result(command, log, environment, *, timeout):
            (log.parent / "unittest.json").write_text("{", encoding="utf-8")
            return 0, False, None

        with patch.object(runner.platform, "system", return_value="Linux"), \
                patch.object(runner.shutil, "which", return_value="bash"), \
                patch.object(runner, "execute", side_effect=corrupt_result), \
                patch.object(runner, "emit_ci_host_failure") as emit:
            with self.assertRaises(ValueError):
                runner.portable_host(document, "ci", {})
            emit.assert_called_once_with("verification", {})

        with patch.object(runner.subprocess, "run", side_effect=subprocess.TimeoutExpired("bash", 5)) as emit:
            runner.emit_ci_host_failure("test-error", {}, case_code="H02", secondary_cleanup=True)
            self.assertEqual(emit.call_args.args[0][-2:], ["test-error", "H02"])
            self.assertIn("ci_progress host secondary worker-cleanup", emit.call_args.args[0][2])
            self.assertEqual(emit.call_args.kwargs["timeout"], 5)
            emit.assert_called_once()

    def start_checkpoint_parent(self, directory, boundary):
        fixture = r"""
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch
import test_runner as runner

root, boundary, mode = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
output, inputs = root / "run", root / "inputs"
catalog = [{"id": name, "kind": "unittest", "systems": ["Windows", "Linux"], "needs": ["python"]}
           for name in ("FIRST", "SECOND")]
baseline = {"commit": "a" * 40, "tree": "b" * 40, "status": ""}
tools = {"os": runner.platform.system(), "tools": {"python": {"present": True, "ready": True}}}

def stop_here():
    (root / "interruption-point").touch()
    time.sleep(20)

def scenario(check, target, *args):
    if mode == "start" and boundary == "active":
        worker = (
            "from pathlib import Path; import sys, time\n"
            "root = Path(sys.argv[1]); deadline = time.monotonic() + 15\n"
            "while not (root / 'release-child').exists() and time.monotonic() < deadline:\n"
            " (root / 'heartbeat').write_text(str(time.monotonic_ns())); time.sleep(0.05)\n"
            "(root / 'child-finished').touch()\n"
        )
        subprocess.Popen([sys.executable, "-B", "-c", worker, str(root)], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 4
        while not (root / "heartbeat").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        stop_here()
    (target / "primary.log").write_text(check["id"])
    return {"status": "failed" if check["id"] == "FIRST" else "passed",
            "collection": {"status": "complete"}}

def snapshot(summary, target):
    checkpoint = target / "checkpoint.json"
    if mode == "start" and boundary == "between" and checkpoint.is_file() and runner.read(checkpoint)["completed"]:
        stop_here()
    original(summary, target)

original = runner.snapshot
with patch.object(runner, "invocation_environment", return_value=(baseline, tools, None)), \
     patch.object(runner, "source_revision", return_value=baseline), \
     patch.object(runner, "scenario_outcome", side_effect=scenario), patch.object(runner, "snapshot", side_effect=snapshot):
    try:
        runner.run(catalog, {"FIRST", "SECOND"}, output, {}, checkpoint_inputs=(inputs,), resume=mode == "resume")
    except (ValueError, OSError) as error:
        print(error)
        sys.exit(2)
"""
        script = directory / "fixture.py"
        script.write_text("import sys\nsys.path.insert(0, " + repr(str(runner.ROOT / "scripts")) + ")\n" + fixture)
        command = [sys.executable, "-B", str(script), str(directory), boundary]
        parent = subprocess.Popen([*command, "start"], stdout=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 8
            while not (directory / "interruption-point").exists():
                self.assertIsNone(parent.poll())
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.02)
            result = subprocess.run([*command, "resume"], capture_output=True, text=True, timeout=8)
            self.assertEqual(result.returncode, 2)
            self.assertIn("another runner holds the checkpoint", result.stdout)
        finally:
            parent.kill()
            self.assertNotEqual(parent.wait(timeout=8), 0)
        return [*command, "resume"]

    def test_checkpoint_resumes_after_real_parent_exit_and_rejects_changed_inputs_or_evidence(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            inputs = root / "inputs"
            inputs.write_bytes(b"frozen")
            command = self.start_checkpoint_parent(root, "between")
            output = root / "run"
            inputs.write_bytes(b"mutated")
            changed = subprocess.run(command, capture_output=True, text=True, timeout=8)
            self.assertEqual(changed.returncode, 2)
            self.assertIn("input identity changed", changed.stdout)
            inputs.write_bytes(b"frozen")

            primary = output / "FIRST/primary.log"
            previous = primary.read_bytes()
            primary.write_bytes(b"damaged")
            invalid = subprocess.run(command, capture_output=True, text=True, timeout=8)
            self.assertEqual(invalid.returncode, 2)
            self.assertIn("checkpoint evidence changed", invalid.stdout)
            primary.write_bytes(previous)
            first_mtime = primary.stat().st_mtime_ns
            continued = subprocess.run(command, capture_output=True, text=True, timeout=8)
            self.assertEqual(continued.returncode, 0)
            self.assertEqual(continued.stdout.splitlines(), ["SECOND passed"])
            self.assertEqual(primary.stat().st_mtime_ns, first_mtime)
            self.assertEqual(runner.read(output / "summary.json")["counts"], {"failed": 1, "passed": 1})

    def test_checkpoint_refuses_inflight_group_after_real_parent_exit(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "inputs").write_bytes(b"frozen")
            try:
                command = self.start_checkpoint_parent(root, "active")
                output = root / "run"
                initial = (output / "summary.json").read_bytes()
                heartbeat = root / "heartbeat"
                previous = heartbeat.stat().st_mtime_ns
                result = subprocess.run(command, capture_output=True, text=True, timeout=8)
                self.assertEqual(result.returncode, 2)
                self.assertIn("no confirmed cleanup", result.stdout)
                deadline = time.monotonic() + 3
                while heartbeat.stat().st_mtime_ns == previous and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertNotEqual(heartbeat.stat().st_mtime_ns, previous)
                self.assertEqual((output / "summary.json").read_bytes(), initial)
                self.assertFalse((output / "SECOND").exists())
            finally:
                (root / "release-child").touch()
                deadline = time.monotonic() + 3
                while (root / "heartbeat").exists() and not (root / "child-finished").exists():
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.02)

    def test_checkpoint_preserves_owned_attempt_only_after_tun_evidence_is_verified(self):
        for identifier in ("CHECK-TEST-LAB-STABILITY", "CHECK-TEST-LAB-TUN-OWNER"):
            with self.subTest(identifier=identifier):
                self.check_preserve_owned_attempt(identifier)

    def check_preserve_owned_attempt(self, identifier):
        check = next(row for row in CATALOG if row["id"] == identifier)
        token = "c" * 32
        run = {"runId": "12", "experimentId": "0000000000000000000000000000000c"}
        binding = {**runner.origin_for(BASELINE, "12"), "experimentId": run["experimentId"],
                   "checkpointAttempt": token}
        for failure in ("live", "foreign", "bad-proof", None):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temporary:
                dest = Path(temporary)
                path = dest / identifier / "tun"
                path.mkdir(parents=True)
                retained = dest / f"interrupted-{identifier}-{token}"
                primary = path / "partial.log"
                primary.write_bytes(b"partial evidence")
                receipt = {"identity": binding if failure != "foreign" else {},
                           "state": "released"}
                runner.save(path / "owner-cleanup.json", receipt)
                state = {"run": run, "active": identifier, "activeOwner": token}
                with patch.object(runner.platform, "system", return_value="Linux"), \
                        patch.object(runner, "checkpoint_owner_gone", return_value=failure != "live"), \
                        patch.object(runner.subprocess, "run", return_value=Mock(returncode=int(failure == "bad-proof"))) as verify:
                    if failure:
                        with self.assertRaisesRegex(ValueError, "no confirmed cleanup"):
                            runner.preserve_cleaned_attempt(dest, state, BASELINE, CATALOG)
                        self.assertEqual(primary.read_bytes(), b"partial evidence")
                        self.assertFalse(retained.exists())
                        continue
                    runner.preserve_cleaned_attempt(dest, state, BASELINE, CATALOG)
                    command = verify.call_args.args[0]
                    self.assertIn("--verify-cleanup", command)
                    self.assertEqual("--long" in command, check["kind"] == "hev-tun")
                    self.assertEqual("--series" in command, check["kind"] == "hev-tun")
                    self.assertIn(check["target"], command)
                self.assertIsNone(state["active"])
                self.assertFalse(path.exists())
                self.assertEqual((retained / "tun/partial.log").read_bytes(), b"partial evidence")
                self.assertEqual(runner.checkpoint_tree(retained), state["retained"][retained.name])

    def test_tun_failure_cleanup_gates_continuation_even_without_checkpoint(self):
        for kind in sorted(runner.TUN_KINDS - {runner.HEV_JVM_KIND}):
            with self.subTest(kind=kind):
                self.check_failed_owned_continuation(kind)

    def check_failed_owned_continuation(self, kind):
        first = {"id": "CHECK-TEST-LAB-STABILITY", "kind": kind, "systems": ["Linux"], "needs": []}
        second = {"id": "CHECK-SYNTHETIC-NEXT", "kind": "unittest", "systems": ["Linux"], "needs": []}
        baseline = {**BASELINE, "sourceArchiveSha256": "c" * 64, "sourceManifestSha256": "d" * 64}
        linux = {"os": "Linux", "abi": "x86_64", "tunDevice": True, "tools": {}}
        for checkpoint in (False, True):
            for failure in ("failed", "exception", "timeout"):
                for cleanup in ("released", "not_started", "unconfirmed"):
                    with self.subTest(checkpoint=checkpoint, failure=failure, cleanup=cleanup), \
                            tempfile.TemporaryDirectory() as temporary:
                        root = Path(temporary)
                        frozen = root / "frozen"
                        frozen.write_text("fixed")
                        observed = []
                        with subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(20)"]) as outsider:
                            try:
                                def scenario(check, target, *args, **kwargs):
                                    (target / "primary.log").write_text(check["id"])
                                    observed.append(check["id"])
                                    if check == second:
                                        return {"status": "passed", "collection": {"status": "complete"}}
                                    if failure == "exception":
                                        raise ValueError("synthetic execution error")
                                    if failure == "timeout":
                                        raise subprocess.TimeoutExpired("synthetic owner", 1)
                                    return {"status": "failed", "collection": {"status": "missing"}}

                                with patch.object(runner, "scenario_outcome", side_effect=scenario), \
                                        patch.object(runner, "invocation_environment", return_value=(baseline, linux, None)), \
                                        patch.object(runner, "source_revision", return_value=baseline), \
                                        patch.object(runner, "owned_cleanup", return_value=cleanup):
                                    code = runner.run([first, second], {first["id"], second["id"]}, root / "run", {},
                                                      allow_lab_tun=True, checkpoint_inputs=(frozen,) if checkpoint else ())
                                summary = runner.read(root / "run/summary.json")
                                self.assertEqual(code, 1)
                                self.assertEqual(summary["checks"][0]["status"], "failed")
                                self.assertEqual(summary["checks"][0]["cleanup"], cleanup)
                                self.assertEqual(observed, [first["id"]] + ([second["id"]] if cleanup != "unconfirmed" else []))
                                self.assertIsNone(outsider.poll())
                                if checkpoint:
                                    state = runner.read(root / "run/checkpoint.json")
                                    self.assertEqual(state["active"], first["id"] if cleanup == "unconfirmed" else None)
                                    self.assertEqual(first["id"] in state["completed"], cleanup != "unconfirmed")
                            finally:
                                outsider.terminate()
                                outsider.wait(timeout=3)

    def test_checkpoint_rejects_live_frozen_changes_and_preserves_affected_result(self):
        for mutation in ("first", "last", "between"):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                frozen = root / "frozen"
                frozen.write_bytes(b"original")
                second = {**CHECK, "id": "SECOND"}
                checks = [CHECK, second]
                baseline = {key: value for key, value in BASELINE.items() if key != "branch"}
                real_snapshot = runner.snapshot

                def change():
                    subprocess.run([sys.executable, "-c",
                                    "import sys; from pathlib import Path; Path(sys.argv[1]).write_bytes(b'changed!')",
                                    str(frozen)], check=True)

                def outcome(check, path, *_args):
                    (path / "primary.log").write_bytes(frozen.read_bytes())
                    if ((mutation == "first" and check is CHECK) or (mutation == "last" and check is second)):
                        change()
                    return {"status": "passed", "collection": {"status": "complete"}}

                def snapshot(data, output):
                    real_snapshot(data, output)
                    if mutation == "between" and data["checks"][0]["status"] == "passed" and frozen.read_bytes() == b"original":
                        change()

                output = root / "run"
                with patch.object(runner, "invocation_environment", return_value=(baseline, ENVIRONMENT, None)), \
                     patch.object(runner, "source_revision", return_value=baseline), \
                     patch.object(runner, "scenario_outcome", side_effect=outcome), \
                     patch.object(runner, "snapshot", side_effect=snapshot):
                    self.assertEqual(runner.run(checks, {CHECK["id"], "SECOND"}, output, {},
                                                checkpoint_inputs=(frozen,)), 1)
                    self.assertTrue(runner.read(output / "checkpoint.json")["invalidInputs"])
                    data = runner.read(output / "summary.json")
                    self.assertFalse(data["success"])
                    self.assertIn("frozen inputs changed", data["inputError"])
                    self.assertEqual((output / CHECK["id"] / "primary.log").read_bytes(), b"original")
                    self.assertEqual((output / "SECOND").exists(), mutation == "last")

    def test_checkpoint_snapshot_uses_no_git_index_or_repeated_tree_content_hash(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            entry = root / "frozen"
            entry.write_bytes(b"packaged")
            baseline = {**BASELINE, "branch": "snapshot", "sourceArchiveSha256": "a" * 64,
                        "sourceManifestSha256": "b" * 64}
            with patch.object(runner.subprocess, "check_output") as git, \
                 patch.object(runner, "digest_file", wraps=runner.digest_file) as digest:
                _, current = runner.checkpoint_identity([CHECK], {CHECK["id"]}, baseline,
                                                        ENVIRONMENT, {}, (root,), None)
                count = digest.call_count
                self.assertTrue(current())
                entry.write_bytes(b"changed")
                self.assertFalse(current())
            git.assert_not_called()
            self.assertEqual(digest.call_count, count)

            cache, checkout = root / "cache", root / "checkout"
            cache.mkdir()
            checkout.mkdir()
            module = cache / "module"
            module.write_bytes(b"frozen Go module")
            manifest = root / "inputs.json"
            runner.save(manifest, {"go": {"cache": str(cache), "checkout": str(checkout)}})
            check = {"id": "QUIC", "needs": ["goInputs"]}
            binding = {}
            with patch.object(runner, "digest_file", wraps=runner.digest_file) as digest:
                identity, current = runner.checkpoint_identity(
                    [check], {"QUIC"}, baseline, ENVIRONMENT, {"ADPI_LAB_INPUTS": str(manifest)}, (), None,
                    go_cache_binding=binding)
                self.assertTrue(current())
                self.assertEqual(sum(call.args == (module,) for call in digest.call_args_list), 1)
            self.assertEqual(binding, {"root": str(cache.resolve()), "sha256": runner.checkpoint_tree(cache),
                                       "checkpointIdentity": identity})

    def test_checkpoint_linux_toolchain_links_track_file_and_chain(self):
        with tempfile.TemporaryDirectory() as temporary, file_aliases() as alias, \
             patch.object(runner.platform, "system", return_value="Linux"):
            root = Path(temporary).resolve() / "toolchain"
            (root / "nested").mkdir(parents=True)
            a, b = root / "a", root / "b"
            a.write_bytes(b"same")
            b.write_bytes(b"same")
            direct, chain = root / "direct", root / "nested/chain"
            alias(direct, "a")
            alias(chain, "../direct")
            check = {"id": "SDK", "needs": ["sdk"]}
            baseline = {key: BASELINE[key] for key in ("commit", "tree", "status")}
            inputs = [check], {"SDK"}, baseline, {"tools": {}}, {"ANDROID_HOME": str(root)}, (), None

            def fingerprints():
                return tuple(runner.checkpoint_tree(root, metadata=mode, toolchain_links=True)
                             for mode in (False, True))

            with patch.object(runner, "digest_file", wraps=runner.digest_file) as digest:
                runner.checkpoint_tree(root, toolchain_links=True)
                self.assertEqual([call.args[0] for call in digest.call_args_list], [a, b])
            identity, current = runner.checkpoint_identity(*inputs)
            self.assertTrue(current())
            self.assertEqual(runner.checkpoint_identity(*inputs)[0], identity)
            previous = fingerprints()
            for mutation in ("equal bytes", "target edited", "new file", "root replaced"):
                with self.subTest(mutation=mutation):
                    if mutation == "equal bytes":
                        direct.unlink()
                        alias(direct, "b")
                    elif mutation == "target edited":
                        b.write_bytes(b"changed")
                    elif mutation == "new file":
                        (root / "new").write_bytes(b"")
                    else:
                        old = root.with_name("old")
                        root.rename(old)
                        (root / "nested").mkdir(parents=True)
                        for name in ("a", "b", "new"):
                            (root / name).write_bytes((old / name).read_bytes())
                        alias(direct, "b")
                        alias(chain, "../direct")
                    self.assertFalse(current())
                    self.assertTrue(all(x != y for x, y in zip(previous, fingerprints())))
                    updated, current = runner.checkpoint_identity(*inputs)
                    self.assertNotEqual(updated, identity)
                    identity, previous = updated, fingerprints()

    def test_checkpoint_linux_toolchain_rejects_bad_links(self):
        cases = {
            "absolute": ("/elsewhere", "relative"),
            "escape": ("../outside", "leaves its root"),
            "intermediate escape": ("hop", "leaves its root"),
            "cycle": ("hop", "cyclic"),
            "missing": ("not-there", "missing"),
            "directory": ("nested", "regular file"),
            "file link traversal": ("hop/../a", "non-directory"),
            "nonexistent directory traversal": ("absent/../a", "missing"),
            "trailing slash on file": ("a/", "non-directory"),
        }
        for kind, (target, message) in cases.items():
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as temporary, file_aliases() as alias:
                outside = Path(temporary).resolve()
                root = outside / "toolchain"
                (root / "nested").mkdir(parents=True)
                (root / "a").write_bytes(b"ordinary")
                if kind in {"cycle", "intermediate escape", "file link traversal"}:
                    hop = {"cycle": "link", "intermediate escape": "../outside",
                           "file link traversal": "a"}[kind]
                    alias(root / "hop", hop)
                alias(root / "link", target)
                with patch.object(runner.platform, "system", return_value="Linux"):
                    check = {"id": "JDK", "needs": ["java"]}
                    baseline = {key: BASELINE[key] for key in ("commit", "tree", "status")}
                    with self.assertRaisesRegex(ValueError, message):
                        runner.checkpoint_identity([check], {"JDK"}, baseline, {"tools": {}},
                                                   {"JAVA_HOME": str(root)}, (), None)
                for mode in (False, True):
                    with self.assertRaisesRegex(ValueError, message):
                        runner.checkpoint_tree(root, metadata=mode, toolchain_links=True)
        with tempfile.TemporaryDirectory() as temporary, file_aliases() as alias:
            root = Path(temporary).resolve()
            (root / "target").write_bytes(b"")
            alias(root / "link", "target")
            for mode in (False, True):
                with self.assertRaisesRegex(ValueError, "must not contain links"):
                    runner.checkpoint_tree(root, metadata=mode)
                with patch.object(os, "readlink", side_effect=PermissionError):
                    with self.assertRaises(PermissionError):
                        runner.checkpoint_tree(root, metadata=mode, toolchain_links=True)
                lstat = Path.lstat
                def unavailable(path):
                    if path == root / "target":
                        raise PermissionError("cannot read target metadata")
                    return lstat(path)
                with patch.object(Path, "lstat", unavailable):
                    with self.assertRaises(PermissionError):
                        runner.checkpoint_tree(root, metadata=mode, toolchain_links=True)
            a = root / "reparse"
            a.write_bytes(b"")
            def reparse(path):
                if path == a:
                    return SimpleNamespace(st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
                return lstat(path)
            with patch.object(Path, "lstat", reparse):
                with self.assertRaisesRegex(ValueError, "must not contain links"):
                    runner.checkpoint_tree(root, toolchain_links=True)
            (root / "real/jdk").mkdir(parents=True)
            alias(root / "parent", "real")
            with self.assertRaisesRegex((FileNotFoundError, ValueError), "parent|ordinary"):
                runner.checkpoint_tree(root / "parent/jdk", toolchain_links=True)
            with self.assertRaisesRegex(ValueError, "ordinary absolute"):
                runner.checkpoint_tree(root / "parent", toolchain_links=True)

    def test_checkpoint_toolchain_resume_and_evidence(self):
        for mutation in ("link replaced", "file replaced", "retarget", "target edited", "evidence", "control"):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as temporary, file_aliases() as alias:
                root = Path(temporary).resolve()
                sdk, output = root / "sdk", root / "run"
                sdk.mkdir()
                a, b, link = sdk / "a", sdk / "b", sdk / "link"
                for file in (a, b, root / "frozen"):
                    file.write_bytes(b"same")
                alias(link, "a")
                check = {**CHECK, "needs": ["sdk"]}
                baseline = {key: BASELINE[key] for key in ("commit", "tree", "status")}
                tools = {"os": "Linux", "tools": {"sdk": {"present": True, "ready": True}}}
                args = [check], {check["id"]}, output, {"ANDROID_HOME": str(sdk)}
                options = {"checkpoint_inputs": (root / "frozen",)}

                def outcome(_check, directory, *_args):
                    (directory / "primary.log").write_bytes(b"ordinary evidence")
                    return {"status": "passed", "collection": {"status": "complete"}}

                with patch.object(runner.platform, "system", return_value="Linux"), \
                     patch.object(runner, "invocation_environment", return_value=(baseline, tools, None)), \
                     patch.object(runner, "source_revision", return_value=baseline), \
                     patch.object(runner, "scenario_outcome", side_effect=outcome) as scenario:
                    self.assertEqual(runner.run(*args, **options), 0)
                    self.assertEqual(runner.run(*args, **options, resume=True), 0)
                    if mutation == "link replaced":
                        link.unlink()
                        link.write_bytes(b"same")
                    elif mutation == "file replaced":
                        b.unlink()
                        alias(b, "a")
                    elif mutation == "retarget":
                        link.unlink()
                        alias(link, "b")
                    elif mutation == "target edited":
                        a.write_bytes(b"changed")
                    elif mutation == "evidence":
                        alias(output / check["id"] / "foreign", "primary.log")
                    else:
                        alias(output / ".checkpoint.json.tmp", "checkpoint.json")
                    with self.assertRaisesRegex(ValueError, "identity changed|must not contain links|ordinary files"):
                        runner.run(*args, **options, resume=True)
                    self.assertEqual(scenario.call_count, 1)

    def test_checkpoint_preflight_runs_full_identity_without_scenarios(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            frozen, output = root / "input", root / "results"
            frozen.write_bytes(b"original")
            baseline = {key: BASELINE[key] for key in ("commit", "tree", "status")}
            with patch.object(runner, "invocation_environment", return_value=(baseline, ENVIRONMENT, None)), \
                 patch.object(runner, "source_revision", return_value=baseline), \
                 patch.object(runner, "checkpoint_identity", wraps=runner.checkpoint_identity) as identify, \
                 patch.object(runner, "digest_file", wraps=runner.digest_file) as digest, \
                 patch.object(runner, "scenario_outcome") as scenario, redirect_stdout(io.StringIO()) as stdout:
                status = runner.run([CHECK], {CHECK["id"]}, output, {}, profile="host",
                                    checkpoint_inputs=(frozen,), checkpoint_preflight=True)
                self.assertEqual(status, 0)
                data = json.loads(stdout.getvalue())
                self.assertEqual(data["scenariosStarted"], 0)
                self.assertEqual(data["applicable"], 1)
                self.assertRegex(data["identity"], "^[0-9a-f]{64}$")
                self.assertIn(frozen, [call.args[0] for call in digest.call_args_list])
                identify.assert_called_once()
                scenario.assert_not_called()
                self.assertFalse(output.exists())
                with patch.object(runner, "checkpoint_identity", return_value=(data["identity"], lambda: False)):
                    with self.assertRaisesRegex(ValueError, "inputs or source changed"):
                        runner.run([CHECK], {CHECK["id"]}, output, {}, profile="host",
                                   checkpoint_inputs=(frozen,), checkpoint_preflight=True)

    def test_checkpoint_allows_a_real_child_to_update_working_cache(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            frozen, work = root / "frozen", root / "working-cache"
            frozen.write_bytes(b"original")
            baseline = {key: value for key, value in BASELINE.items() if key != "branch"}

            def outcome(*_args):
                subprocess.run([sys.executable, "-c",
                                "import sys; from pathlib import Path; Path(sys.argv[1]).write_bytes(b'derived')",
                                str(work)], check=True)
                return {"status": "passed", "collection": {"status": "complete"}}

            output = root / "run"
            with patch.object(runner, "invocation_environment", return_value=(baseline, ENVIRONMENT, None)), \
                 patch.object(runner, "source_revision", return_value=baseline), \
                 patch.object(runner, "scenario_outcome", side_effect=outcome):
                self.assertEqual(runner.run([CHECK], {CHECK["id"]}, output, {}, checkpoint_inputs=(frozen,)), 0)
                self.assertEqual(work.read_bytes(), b"derived")
                work.write_bytes(b"new derived state")
                self.assertEqual(runner.run([CHECK], {CHECK["id"]}, output, {},
                                            checkpoint_inputs=(frozen,), resume=True), 0)

    def test_gradle_timeout_is_recorded_and_retry_requires_exact_success(self):
        wrapper = Mock()
        wrapper.is_file.return_value = True
        expired = {"status": "timeout"}
        success = {"exitCode": 0, "reported": ["8.13"]}
        with patch.object(runner, "wrapper_version", side_effect=[expired, success]) as execute:
            outcome = runner.gradle_readiness(wrapper, {}, "8.13", cached=True, java17=True)
        self.assertTrue(outcome["ready"])
        self.assertEqual([a["status"] for a in outcome["attempts"]], ["timeout", "ready"])
        self.assertEqual([c.args[-1] for c in execute.call_args_list], [12, 30])
        process = Mock(pid=1234)
        process.wait.return_value = 0

        def fake_wrapper(command, **options):
            self.assertEqual(command[-2:], ["--offline", "--version"])
            options["stdout"].write(b"prelude\r\nGradle 8.13\r\n")
            return process

        with patch.object(runner.subprocess, "Popen", side_effect=fake_wrapper):
            with patch.object(runner.os, "killpg", side_effect=ProcessLookupError, create=True) as probe:
                self.assertEqual(runner.wrapper_version(wrapper, {}, 12), success)
                if runner.os.name == "nt":
                    probe.assert_not_called()
                else:
                    probe.assert_called_once_with(process.pid, 0)

            # Проверяем отказ POSIX и на Windows, подменяя ОС только для раннера.
            for group, error in (("remaining", None), ("unconfirmed", PermissionError)):
                probe = Mock(return_value=None, side_effect=error)
                with self.subTest(group=group), patch.object(
                        runner, "os", SimpleNamespace(name="posix", killpg=probe)):
                    outcome = runner.gradle_readiness(wrapper, {}, "8.13", cached=True, java17=True)
                    self.assertFalse(outcome["ready"])
                    self.assertEqual([a["status"] for a in outcome["attempts"]], ["exit-cleanup-unconfirmed"])
                    probe.assert_called_once_with(process.pid, 0)

    def test_gradle_failures_do_not_qualify_a_cached_distribution(self):
        wrapper = Mock()
        wrapper.is_file.return_value = True
        for error, status in (
            ({"exitCode": 1, "reported": ["8.13"]}, "nonzero-exit"),
            ({"exitCode": 0, "reported": ["8.13-rc-1"]}, "wrong-version-output"),
            ({"exitCode": 0, "reported": []}, "wrong-version-output"),
            ({"status": "timeout-cancellation-unconfirmed"}, "timeout-cancellation-unconfirmed"),
            (FileNotFoundError(2, "fixture"), "launch-error"),
            ({"status": "timeout"}, "timeout"),
        ):
            with self.subTest(status=status), patch.object(runner, "wrapper_version", side_effect=[
                    error, {"status": "timeout"}]) as execute:
                result = runner.gradle_readiness(wrapper, {}, "8.13", cached=True, java17=True)
                self.assertFalse(result["ready"])
                self.assertEqual(result["attempts"][-1]["status"], status)
                self.assertEqual(execute.call_count, 2 if status == "timeout" else 1)
        process = Mock()
        process.wait.side_effect = subprocess.TimeoutExpired("wrapper-fixture", 12)
        with (patch.object(runner.subprocess, "Popen", return_value=process),
              patch.object(runner, "stop_process", return_value=False) as cancelled):
            self.assertEqual(runner.wrapper_version(wrapper, {}, 12)["status"],
                             "timeout-cancellation-unconfirmed")
            cancelled.assert_called_once_with(process)
        process.poll.return_value = None
        process.wait.side_effect = None
        with (patch.object(runner.os, "name", "nt"),
              patch.object(runner.subprocess, "run", return_value=Mock(returncode=1))):
            self.assertFalse(runner.stop_process(process))
        process.poll.return_value = 0
        with patch.object(runner.os, "name", "nt"):
            self.assertFalse(runner.stop_process(process))

        with patch.object(runner, "wrapper_version") as execute:
            result = runner.gradle_readiness(wrapper, {}, "8.13", cached=False, java17=True)
            self.assertEqual(result["precondition"], "missing-distribution")
            execute.assert_not_called()

    def test_selection_uses_exact_identifiers_and_full_catalog(self):
        self.assertEqual(runner.select(CATALOG, ["CHECK-1B-HOST"], False), {"CHECK-1B-HOST"})
        self.assertEqual(runner.select(CATALOG, [], True), {check["id"] for check in CATALOG})
        self.assertEqual(runner.eligibility(CHECK, False, ENVIRONMENT, BASELINE)[0], "skipped")

    def test_unknown_id_cannot_launch_any_command(self):
        with self.assertRaisesRegex(ValueError, "unknown check ID"):
            runner.select(CATALOG, ["CHECK-1B-HOST", "CHECK-1B-HOS"], False)

    def test_missing_tool_is_unavailable(self):
        environment = {"os": "Windows", "tools": {"python": {"present": False, "ready": False}}}
        self.assertEqual(runner.eligibility(CHECK, True, environment, BASELINE)[0], "unavailable")

    def test_unsatisfied_preconditions_have_distinct_reasons(self):
        environment = {"os": "Windows", "tools": {"python": {"present": True, "ready": False}}}
        self.assertEqual(runner.eligibility(CHECK, True, environment, BASELINE)[0], "preparation_error")
        for identifier, expected in (("CHECK-1G-PHYSICAL", "authorization_required"),
                                     ("CHECK-1B-CI", "authorization_required"),
                                     ("CHECK-1B-PCAP", "unavailable"),
                                     ("CHECK-1B-AVD", "deferred")):
            with self.subTest(identifier=identifier):
                check = next(entry for entry in CATALOG if entry["id"] == identifier)
                self.assertEqual(runner.eligibility(check, True, ENVIRONMENT, BASELINE)[0], expected)

    def test_dirty_checkout_does_not_launch(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(runner, "revision", return_value={
            **BASELINE, "status": "?? untracked",
        }), patch.object(runner, "inventory", return_value=ENVIRONMENT), patch.object(runner, "execute") as execute:
            run = Path(directory) / "run"
            self.assertEqual(runner.run([CHECK], {CHECK["id"]}, run, {}), 1)
            self.assertEqual(runner.read(run / "summary.json")["checks"][0]["status"], "preparation_error")
            execute.assert_not_called()

    def check_process(self, code, report, *, cancelled=False):
        transcript = "primary output\n"

        def execute(command, log, environment):
            self.assertEqual(environment["GITHUB_SHA"], BASELINE["commit"])
            log.write_text(transcript, encoding="utf-8")
            if report is not None:
                runner.save(log.parent / "unittest.json", report)
            return code, cancelled, None

        with tempfile.TemporaryDirectory() as directory, patch.object(runner, "execute", side_effect=execute):
            path = Path(directory)
            outcome = runner.scenario_outcome(CHECK, path, {}, BASELINE, "1")
            self.assertEqual((path / "process.log").read_text(encoding="utf-8"), transcript)
            return outcome

    def test_zero_exit_with_expected_outcomes_passes(self):
        row = self.check_process(0, report_with_passes(EXPECTED))
        self.assertEqual(row["status"], "passed")
        self.assertEqual(row["evidence"]["ran"], EXPECTED)
        self.assertEqual(row["exitCode"], 0)

    def test_failed_process_remains_failed_even_with_ok_transcript(self):
        row = self.check_process(1, report_with_passes(EXPECTED))
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["evidence"]["ran"], EXPECTED)

    def test_partial_result_keeps_primary_log(self):
        row = self.check_process(0, report_with_passes(EXPECTED - 1))
        self.assertEqual(row["status"], "collection_error")
        self.assertEqual(row["evidence"]["ran"], EXPECTED - 1)
        self.assertEqual(self.check_process(2, None)["status"], "collection_error")

    def test_skips_missing_or_ambiguous_summary_cannot_pass(self):
        positive = report_with_passes(EXPECTED)
        for report in ({**positive, "skipped": ["synthetic.Control.test_skipped"]}, None, []):
            with self.subTest(report=report):
                self.assertEqual(self.check_process(0, report)["status"], "collection_error")

    def test_forged_total_or_duplicate_pass_cannot_substitute_evidence(self):
        positive = report_with_passes(EXPECTED)
        passed = positive["passed"]
        for report in ({"ran": EXPECTED}, {**positive, "passed": passed[:1] + passed[:-1]}):
            with self.subTest(report=report):
                self.assertEqual(self.check_process(0, report)["status"], "collection_error")

    def test_unittest_worker_loads_hyphenated_file_and_records_pass_despite_stderr(self):
        with tempfile.TemporaryDirectory() as directory, patch("sys.stderr", new_callable=io.StringIO) as stream:
            path = Path(directory)
            source = path / "test-runner-noisy-control.py"
            (path / "local_test_dependency.py").write_text("MESSAGE = 'diagnostic'\n", encoding="utf-8")
            source.write_text("import sys, unittest\nclass Control(unittest.TestCase):\n"
                              "    def test_noisy(self):\n        from local_test_dependency import MESSAGE\n"
                              "        print(MESSAGE, file=sys.stderr)\n",
                              encoding="utf-8")
            self.assertEqual(runner.unittest_worker(source, path), 0)
            self.assertIn("... diagnostic\nok", stream.getvalue())
            evidence = runner.unittest_evidence(path / "unittest.json", 1, ["Control.test_noisy"])
            self.assertTrue(evidence["success"])
            self.assertEqual(evidence["outcomes"]["passed"], 1)

    def test_gradle_lock_rejects_overlap_and_releases_after_failure(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(runner, "ROOT", Path(directory)):
            build = {"kind": "build"}
            jvm = {"kind": "jvm"}
            with self.assertRaisesRegex(RuntimeError, "injected"):
                with runner.gradle_lock(build):
                    with self.assertRaises(FileExistsError), runner.gradle_lock(jvm):
                        self.fail("parallel write allowed")
                    raise RuntimeError("injected")
            with runner.gradle_lock(jvm):
                self.assertTrue((Path(directory) / "build/local-test-gradle.lock").is_dir())

    def test_interrupt_cancels_spawned_process_then_saves_partial_result(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "partial.log"
            process = Mock()
            process.wait.side_effect = KeyboardInterrupt
            process.returncode = -1
            with patch.object(runner.subprocess, "Popen", return_value=process), patch.object(
                runner, "stop_process", return_value=True
            ) as stop:
                self.assertEqual(runner.execute(["synthetic-test"], log, {}), (-1, True, None))
                stop.assert_called_once_with(process)
            with patch.object(runner.subprocess, "Popen", return_value=process), patch.object(
                runner, "stop_process", return_value=False
            ):
                self.assertEqual(runner.execute(["synthetic-test"], Path(directory) / "unknown.log", {}),
                                 (-1, True, "could not confirm cancellation cleanup"))
            self.assertTrue(log.is_file())
        self.assertEqual(self.check_process(-1, None, cancelled=True)["status"], "cancelled")

    def test_unconfirmed_cleanup_blocks_preflight_execution_collection_and_resume(self):
        chosen = {**CHECK, "id": "FIRST"}
        independent = {**CHECK, "id": "NEXT"}
        catalog, selected = [chosen, independent], {"FIRST", "NEXT"}
        tools = {**ENVIRONMENT, "tools": {**ENVIRONMENT["tools"], "gradle": {"present": True, "ready": False}}}
        baseline = {**BASELINE, "sourceArchiveSha256": "c" * 64, "sourceManifestSha256": "d" * 64}
        with tempfile.TemporaryDirectory() as work, patch.object(runner, "source_revision", return_value=baseline):
            root = Path(work).resolve()
            frozen = root / "frozen"
            frozen.write_bytes(b"fixture")
            for status, expected_calls in (("timeout", 2), ("timeout-cancellation-unconfirmed", 0),
                                           ("exit-cleanup-unconfirmed", 0), ("cancelled", 0)):
                with self.subTest(preflight=status), patch.object(runner, "inventory", return_value={
                    **tools, "tools": {**tools["tools"], "gradle": {**tools["tools"]["gradle"], "attempts": [{"status": status}]}}
                }), patch.object(runner, "scenario_outcome", return_value={
                    "status": "passed", "collection": {"status": "complete"}
                }) as scenario:
                    dest = root / status
                    self.assertEqual(runner.run(catalog, selected, dest, {}), int(expected_calls == 0))
                    self.assertEqual(scenario.call_count, expected_calls)
                    if not expected_calls:
                        self.assertIn("Gradle preflight", runner.read(dest / "summary.json")["preparationError"])

            preflight_tools = {**tools, "tools": {**tools["tools"], "gradle": {
                "attempts": [{"status": "timeout-cancellation-unconfirmed"}]
            }}}
            report = io.StringIO()
            with (patch.object(runner, "inventory", return_value=preflight_tools), redirect_stdout(report),
                  patch.object(runner, "scenario_outcome") as scenario):
                dest = root / "preflight"
                self.assertEqual(runner.run(catalog, selected, dest, {}, profile="host",
                                             checkpoint_inputs=(frozen,), checkpoint_preflight=True), 1)
                scenario.assert_not_called()
            self.assertFalse(dest.exists())
            self.assertEqual(json.loads(report.getvalue())["scenariosStarted"], 0)

            for cancelled in (False, True):
                with self.subTest(cancelled=cancelled), patch.object(runner, "inventory", return_value=tools), \
                        patch.object(runner, "execute", return_value=(0, cancelled, "unconfirmed fixture")) as process, \
                        patch.object(runner, "collect") as collect:
                    dest = root / str(cancelled)
                    args = (catalog, selected, dest, {})
                    self.assertEqual(runner.run(*args, checkpoint_inputs=(frozen,)), 1)
                    self.assertEqual(process.call_count, 1)
                    collect.assert_not_called()
                    summary = runner.read(dest / "summary.json")
                    self.assertEqual(summary["cleanupError"], "FIRST")
                    self.assertEqual(summary["checks"][0]["execution"]["cleanup"], "unconfirmed")
                    self.assertEqual(summary["checks"][1]["status"], "not_started")
                    self.assertEqual(runner.read(dest / "checkpoint.json")["active"], "FIRST")
                    with self.assertRaisesRegex(ValueError, "no confirmed runner process cleanup"):
                        runner.run(*args, checkpoint_inputs=(frozen,), resume=True)

            with patch.object(runner.os, "name", "posix"), patch.object(
                    runner.os, "killpg", create=True) as inspect_group:
                process = Mock(pid=1234)
                process.poll.return_value = None
                process.wait.return_value = 0
                self.assertFalse(runner.stop_process(process))
                self.assertEqual(inspect_group.call_args.args, (1234, 0))

    def test_cleanup_warning_retains_gradle_backup_and_stops_collector(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve()
            capsule = root / "evidence"
            capture = capsule / "tun"
            capture.mkdir(parents=True)
            identity = {"experimentId": "fixture"}
            runner.save(capture / "status.json", {"identity": identity, "outcome": "passed"})
            for interrupted in (False, True):
                row = {"transportIdentity": identity, "execution": {"status": "passed"},
                       "collection": {"status": "not_started"}}
                with patch.object(runner, "execute", return_value=(0, interrupted, "uncertain verifier")):
                    runner.collect_scenario({"kind": "host-probe", "target": "fixture"}, capsule, {}, row, None)
                self.assertEqual(row["collection"]["status"], "cancelled" if interrupted else "error")
                self.assertEqual(row["collection"]["cleanup"], "unconfirmed")
                self.assertFalse(row["evidence"]["success"])

            build = {"kind": "build", "target": next(iter(runner.BUILD_OUTPUTS))}
            old = root / runner.BUILD_OUTPUTS[build["target"]]
            old.parent.mkdir(parents=True, exist_ok=True)
            old.write_bytes(b"old artifact")
            result = {"status": "failed", "execution": {"cleanup": "unconfirmed"}}
            with patch.object(runner, "ROOT", root), patch.object(runner, "execute_scenario", return_value=result):
                with runner.gradle_lock(build, can_release=lambda: not runner.process_cleanup_unconfirmed(result)):
                    row = runner.scenario_outcome(build, capsule, {}, BASELINE, "1")
            recovery = root / row["retainedBuildOutputs"]
            self.assertFalse(old.exists())
            self.assertEqual((recovery / old.name).read_bytes(), b"old artifact")
            self.assertTrue((root / "build/local-test-gradle.lock").is_dir())

    def test_cancelled_run_keeps_other_checks_not_started_and_summary_consistent(self):
        second = {**CHECK, "id": "SECOND"}
        with tempfile.TemporaryDirectory() as directory, patch.object(runner, "revision", return_value=BASELINE), patch.object(
            runner, "inventory", return_value=ENVIRONMENT
        ), patch.object(runner, "scenario_outcome", return_value={"status": "cancelled"}) as attempt, patch(
            "sys.stdout", new_callable=io.StringIO
        ):
            run = Path(directory) / "run"
            self.assertEqual(runner.run([CHECK, second], {CHECK["id"], second["id"]}, run, {}), 1)
            summary = runner.read(run / "summary.json")
            self.assertFalse(summary["success"])
            self.assertEqual(summary["counts"], {"cancelled": 1, "not_started": 1})
            self.assertEqual(summary["revision"], summary["endRevision"])
            attempt.assert_called_once()

    def test_checkout_change_invalidates_overall_success(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            runner, "revision", side_effect=[BASELINE, BASELINE, {**BASELINE, "status": " M tracked"}]
        ), patch.object(runner, "inventory", return_value=ENVIRONMENT), patch.object(
            runner, "scenario_outcome", return_value={"status": "passed"}
        ), patch("sys.stdout", new_callable=io.StringIO):
            run = Path(directory) / "run"
            self.assertEqual(runner.run([CHECK], {CHECK["id"]}, run, {}), 1)
            self.assertFalse(runner.read(run / "summary.json")["success"])

    def test_python_catalog_detects_substituted_missing_unexpected_and_duplicate_ids(self):
        names = ["Suite.test_one", "Suite.test_two"]
        cases = [
            (names, [], [], [], True),
            (["Outsider.test_one", names[1]], [names[0]], ["Outsider.test_one"], [], False),
            (names[:1], [names[1]], [], [], False),
            (names + ["New.test_three"], [], ["New.test_three"], [], False),
            ([names[0]] * 2, [names[1]], [], [names[0]], False),
            ([], names, [], [], False),
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "unittest.json"
            for observed, missing, unexpected, duplicate, success in cases:
                with self.subTest(observed=observed):
                    runner.save(path, {**report_with_passes(0), "ran": len(observed), "passed": observed})
                    result = runner.unittest_evidence(path, 2, names)
                    self.assertEqual(result["success"], success)
                    self.assertEqual(result["missing"], missing)
                    self.assertEqual(result["unexpected"], unexpected)
                    self.assertEqual(result["duplicate"], duplicate)

    def test_python_catalog_distinguishes_complete_failure_skip_and_invalid_record(self):
        names = ["Suite.test_one", "Suite.test_two"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "unittest.json"
            for field in ("failures", "errors", "skipped"):
                raw = {**report_with_passes(0), "ran": 2, "passed": names[:1], field: names[1:]}
                runner.save(path, raw)
                result = runner.unittest_evidence(path, 2, names)
                self.assertFalse(result["success"])
                self.assertTrue(result["complete"])
                self.assertEqual(result["outcomes"][field], 1)
            runner.save(path, {**raw, "ran": True})
            with self.assertRaises(ValueError):
                runner.unittest_evidence(path, 2, names)

    def test_subtest_failures_belong_to_the_catalogued_parent(self):
        with tempfile.TemporaryDirectory() as directory, patch("sys.stderr", new_callable=io.StringIO):
            path = Path(directory)
            source = path / "test-subbatches.py"
            source.write_text("import unittest\nclass Control(unittest.TestCase):\n"
                              "    def test_batch(self):\n        for case in (1, 2):\n"
                              "            with self.subTest(case=case):\n                self.fail(str(case))\n",
                              encoding="utf-8")
            self.assertEqual(runner.unittest_worker(source, path), 1)
            result = runner.unittest_evidence(path / "unittest.json", 1, ["Control.test_batch"])
            self.assertTrue(result["complete"])
            self.assertFalse(result["success"])
            self.assertEqual(result["outcomes"]["failures"], 1)

    def test_jvm_execution_and_collection_are_independent(self):
        jvm = next(entry for entry in CATALOG if entry["kind"] == "jvm")
        combinations = [
            (0, True, False, "passed", "complete", "passed"),
            (1, True, False, "failed", "complete", "failed"),
            (0, False, False, "passed", "missing", "collection_error"),
            (1, False, False, "failed", "missing", "failed"),
            (-1, True, True, "cancelled", "complete", "cancelled"),
        ]
        for code, complete, cancelled, execution, collection, status in combinations:
            with self.subTest(code=code, complete=complete, cancelled=cancelled), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp)
                gradle = path / "gradle"
                gradle.mkdir()
                (gradle / "jvm-start.json").touch()
                identity = {"commit": BASELINE["commit"], "runId": "1", "attempt": "1"}
                runner.save(gradle / "identity.json", identity)
                runner.save(gradle / "jvm-process.json", {"identity": identity, "exitCode": code})
                proof = {"success": code == 0, "complete": True, "gradleExitCode": code}
                with patch.object(runner, "execute", side_effect=[(code, cancelled, None), (1, False, None)]), \
                        patch.object(runner, "collect", side_effect=None if complete else FileNotFoundError,
                                     return_value=proof):
                    row = runner.scenario_outcome(jvm, path, {}, BASELINE, "1")
                self.assertEqual((row["execution"]["status"], row["collection"]["status"], row["status"]),
                                 (execution, collection, status))
                self.assertEqual(row["execution"]["exitCode"], code)
                self.assertEqual(row["execution"]["gradleExitCode"], code)
                if not complete:
                    self.assertIn("FileNotFoundError", row["collection"]["problem"])

    def test_launch_preparation_error_keeps_collection_not_started(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(runner, "execute", side_effect=OSError):
            row = runner.scenario_outcome(CHECK, Path(tmp), {}, BASELINE, "1")
        self.assertEqual(row["status"], "preparation_error")
        self.assertIsNone(row["execution"]["exitCode"])
        self.assertEqual(row["collection"]["status"], "not_started")

    def test_changed_checkout_before_launch_leaves_scenario_not_started(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            runner, "revision", side_effect=[BASELINE, {**BASELINE, "status": " M tracked"}, BASELINE],
        ), patch.object(runner, "inventory", return_value=ENVIRONMENT), patch.object(runner, "execute") as execute:
            run = Path(tmp) / "run"
            self.assertEqual(runner.run([CHECK], {CHECK["id"]}, run, {}), 1)
            summary = runner.read(run / "summary.json")
            self.assertIn("changed before", summary["revisionError"])
            self.assertEqual(summary["checks"][0]["status"], "not_started")
            execute.assert_not_called()

    def test_success_marker_cannot_substitute_an_old_apk(self):
        build = next(entry for entry in CATALOG if entry["id"] == "CHECK-1B-BUILD")
        with tempfile.TemporaryDirectory() as tmp, patch.object(runner, "ROOT", Path(tmp)):
            workspace = Path(tmp)
            old = workspace / runner.BUILD_OUTPUTS[build["target"]]
            old.parent.mkdir(parents=True)
            with zipfile.ZipFile(old, "w") as archive:
                archive.writestr("AndroidManifest.xml", "old manifest")
                archive.writestr("classes.dex", "old classes")
            log = workspace / "process.log"
            log.write_text("> Task :app:assembleDebug\nBUILD SUCCESSFUL\n", encoding="utf-8")
            with runner.fresh_build_outputs(build):
                self.assertFalse(old.exists())
                self.assertFalse(runner.build_evidence(log, build, workspace)["success"])
            with zipfile.ZipFile(old) as restored:
                self.assertEqual(restored.read("classes.dex"), b"old classes")

    def test_two_build_checks_archive_shared_apk_without_collision(self):
        checks = [entry for entry in CATALOG if entry["id"] in {"CHECK-1B-BUILD", "CHECK-1B-ANDROID-BUILD"}]
        self.assertEqual(len(checks), 2)
        task = ":app:assembleDebug"
        checks = [{**check, "needs": [], "target": task} for check in checks]
        with tempfile.TemporaryDirectory() as tmp, patch.object(runner, "ROOT", Path(tmp)), patch.object(
            runner, "revision", return_value=BASELINE
        ), patch.object(runner, "inventory", return_value=ENVIRONMENT):
            root = Path(tmp)
            catalog = root / "checks.json"
            runner.save(catalog, {"checks": checks})
            self.enterContext(patch.object(runner, "CATALOG", catalog))
            apk = root / runner.BUILD_OUTPUTS[task]
            apk.parent.mkdir(parents=True)
            invocation = root / "run"

            def execute(_command, log, _environment):
                self.assertFalse(apk.exists())
                with zipfile.ZipFile(apk, "w") as output:
                    output.writestr("AndroidManifest.xml", "manifest")
                    output.writestr("classes.dex", log.parent.name)
                log.write_text(f"> Task {task}\nBUILD SUCCESSFUL\n", encoding="utf-8")
                return (0, False, None)

            with patch.object(runner, "execute", side_effect=execute):
                self.assertEqual(runner.run(checks, {check["id"] for check in checks}, invocation, {}), 0)
            pointers = []
            for check in checks:
                scenario = invocation / check["id"]
                self.assertTrue(runner.verify_build_evidence(scenario))
                result = runner.read(scenario / "result.json")["evidence"]["tasks"][task]
                retained = invocation / result["artifact"]
                self.assertEqual(runner.digest_file(retained), result["sha256"])
                with zipfile.ZipFile(retained) as persistent:
                    self.assertEqual(persistent.read("classes.dex"), check["id"].encode())
                pointers.append(retained)
            self.assertNotEqual(*pointers)
            self.assertFalse(list((root / "build").glob("local-build-prior-*")))
            with zipfile.ZipFile(apk) as shared:
                self.assertEqual(shared.read("classes.dex"), checks[-1]["id"].encode())
            pointers[0].write_bytes(pointers[1].read_bytes())
            with self.assertRaisesRegex(ValueError, "hash or size mismatch"):
                runner.verify_build_evidence(invocation / checks[0]["id"])

    def test_lint_report_validity_policy_and_gradle_contradiction(self):
        task = ":app:lintDebug"
        template = '<issues format="6">{}</issues>'
        cases = (
            ("", True, True, False),
            ('<issue id="WarningControl" severity="Warning"/>', True, True, False),
            ('<issue id="ErrorControl" severity="Error"/>', True, False, True),
            ('<issue id="FatalControl" severity="Fatal"/>', True, False, True),
            ('<issue id="UnknownControl" severity="Bogus"/>', False, False, False),
        )
        with tempfile.TemporaryDirectory() as tmp, patch.object(runner, "ROOT", Path(tmp)):
            workspace = Path(tmp)
            report = workspace / runner.BUILD_OUTPUTS[task]
            report.parent.mkdir(parents=True)
            log = workspace / "process.log"
            log.write_text(f"> Task {task}\nBUILD SUCCESSFUL\n", encoding="utf-8")
            for issues, valid, policy, contradiction in cases:
                with self.subTest(issues=issues):
                    report.write_text(template.format(issues), encoding="utf-8")
                    evidence = runner.build_evidence(log, {"target": task}, workspace)
                    outcome = evidence["tasks"][task]
                    self.assertEqual(evidence["complete"], valid)
                    self.assertEqual(evidence["success"], policy)
                    self.assertEqual(outcome["contradiction"], contradiction)

    def test_lint_report_missing_damaged_and_incomplete_cannot_pass(self):
        task = ":app:lintDebug"
        check = {"target": task}
        with tempfile.TemporaryDirectory() as tmp, patch.object(runner, "ROOT", Path(tmp)):
            workspace = Path(tmp)
            report = workspace / runner.BUILD_OUTPUTS[task]
            report.parent.mkdir(parents=True)
            log = workspace / "process.log"
            log.write_text(f"> Task {task}\nBUILD SUCCESSFUL\n", encoding="utf-8")
            for primary, error in ((None, "FileNotFoundError"), ("<issues format=", "ParseError")):
                with self.subTest(primary=primary):
                    if primary:
                        report.write_text(primary, encoding="utf-8")
                    evidence = runner.build_evidence(log, check, workspace)
                    self.assertFalse(evidence["success"] or evidence["complete"])
                    self.assertEqual(evidence["tasks"][task]["problem"], error)
            report.write_text('<issues format="6"/>', encoding="utf-8")
            log.write_text(f"> Task {task} UP-TO-DATE\nBUILD SUCCESSFUL\n", encoding="utf-8")
            outcome = runner.build_evidence(log, check, workspace)
            self.assertFalse(outcome["success"] or outcome["complete"])
            self.assertTrue(outcome["tasks"][task]["formatValid"])

    def test_failed_restore_keeps_prior_output_in_recovery_directory(self):
        check = {"target": ":app:assembleDebug"}
        original_rename = Path.rename
        with tempfile.TemporaryDirectory() as tmp, patch.object(runner, "ROOT", Path(tmp)):
            path = Path(tmp) / runner.BUILD_OUTPUTS[check["target"]]
            path.parent.mkdir(parents=True)
            path.write_bytes(b"prior content")

            def rename(source, destination):
                if destination == path:
                    raise PermissionError("injected restore refusal")
                return original_rename(source, destination)

            with patch.object(Path, "rename", rename), self.assertRaisesRegex(OSError, "recovery directory"):
                with runner.fresh_build_outputs(check):
                    self.assertFalse(path.exists())
            copies = list((Path(tmp) / "build").glob(f"local-build-prior-*/{path.name}"))
            self.assertEqual(len(copies), 1)
            self.assertEqual(copies[0].read_bytes(), b"prior content")

    def test_replay_rejects_forged_success_and_omitted_tasks(self):
        tasks = [":app:lintDebug", ":app:lintRelease"]
        check = {"id": "CONTROL", "kind": "build", "target": tasks, "needs": [], "systems": ["Windows"]}
        with tempfile.TemporaryDirectory() as tmp, patch.object(runner, "ROOT", Path(tmp)), patch.object(
            runner, "revision", return_value=BASELINE
        ), patch.object(runner, "inventory", return_value=ENVIRONMENT):
            root = Path(tmp)
            catalog = root / "checks.json"
            runner.save(catalog, {"checks": [check]})
            self.enterContext(patch.object(runner, "CATALOG", catalog))

            def execute(_command, log, _environment):
                for task in tasks:
                    report = root / runner.BUILD_OUTPUTS[task]
                    report.parent.mkdir(parents=True, exist_ok=True)
                    report.write_text('<issues format="6"><issue id="Control" severity="Error"/></issues>',
                                      encoding="utf-8")
                log.write_text("".join(f"> Task {task}\n" for task in tasks) + "BUILD SUCCESSFUL\n",
                               encoding="utf-8")
                return (0, False, None)

            invocation = root / "run"
            with patch.object(runner, "execute", side_effect=execute):
                self.assertEqual(runner.run([check], {check["id"]}, invocation, {}), 1)
            scenario = invocation / check["id"]
            self.assertFalse(runner.verify_build_evidence(scenario))
            row = runner.read(scenario / "result.json")
            summary = runner.read(invocation / "summary.json")
            row.update(status="passed")
            row["evidence"].update(success=True, policyPassed=True)
            summary["checks"] = [row]
            runner.save(scenario / "result.json", row)
            runner.save(invocation / "summary.json", summary)
            with self.assertRaisesRegex(ValueError, "claimed build outcome differs"):
                runner.verify_build_evidence(scenario)
            del row["evidence"]["tasks"][tasks[0]]
            runner.save(scenario / "result.json", row)
            runner.save(invocation / "summary.json", summary)
            with self.assertRaisesRegex(ValueError, "task set differs"):
                runner.verify_build_evidence(scenario)

    def test_cancelled_collection_stops_run_after_primary_failure(self):
        second = {**CHECK, "id": "SECOND"}
        outcome = {"status": "failed", "collection": {"status": "cancelled"}}
        with tempfile.TemporaryDirectory() as tmp, patch.object(runner, "revision", return_value=BASELINE), patch.object(
            runner, "inventory", return_value=ENVIRONMENT
        ), patch.object(runner, "scenario_outcome", return_value=outcome) as attempt, patch(
            "sys.stdout", new_callable=io.StringIO
        ):
            run = Path(tmp) / "run"
            self.assertEqual(runner.run([CHECK, second], {CHECK["id"], second["id"]}, run, {}), 1)
            summary = runner.read(run / "summary.json")
            self.assertEqual(summary["counts"], {"failed": 1, "not_started": 1})
            self.assertEqual(summary["checks"][0]["collection"]["status"], "cancelled")
            attempt.assert_called_once()

    def test_summary_write_failure_preserves_primary_row_without_reporting_success(self):
        original_save = runner.save
        injected = False

        def save(path, content):
            nonlocal injected
            if (path.name == "summary.json" and not injected and not content.get("finishedAt")
                    and content["checks"][0]["status"] == "passed"):
                injected = True
                raise OSError("injected snapshot failure")
            original_save(path, content)

        with tempfile.TemporaryDirectory() as tmp, patch.object(runner, "revision", return_value=BASELINE), patch.object(
            runner, "inventory", return_value=ENVIRONMENT
        ), patch.object(runner, "scenario_outcome", return_value={"status": "passed"}), patch.object(
            runner, "save", side_effect=save
        ):
            run = Path(tmp) / "run"
            with self.assertRaises(OSError):
                runner.run([CHECK], {CHECK["id"]}, run, {})
            primary = runner.read(run / CHECK["id"] / "result.json")
            summary = runner.read(run / "summary.json")
            self.assertEqual(primary["status"], "passed")
            self.assertFalse(summary["success"])
            self.assertEqual(summary["runnerError"], "OSError")


    def test_host_plan_rejects_removed_or_replaced_required_probes(self):
        document = runner.read(runner.CATALOG)
        for key in (key for key in document["labProfiles"]["host"] if key in runner.HOST_PROBES):
            for change in ("selection", "target", "candidate"):
                with self.subTest(key=key, change=change):
                    document = runner.read(runner.CATALOG)
                    row = next(item for item in document["checks"] if item["id"] == key)
                    if change == "selection":
                        document["labProfiles"]["host"].remove(key)
                    else:
                        row[change] = "incorrect"
                    with self.assertRaisesRegex(ValueError, key):
                        runner.lab_plan(document, "host")

    def test_new_owned_checks_gate_inputs_and_require_separate_permission(self):
        tools = {"python": {"present": True, "ready": True}}
        linux = {"os": "Linux", "abi": "x86_64", "privileged": False, "tunDevice": False, "tools": tools}
        for check in runner.lab_plan(runner.read(runner.CATALOG), "host"):
            if check["id"] not in runner.HOST_PROBES:
                continue
            with self.subTest(check=check["id"]):
                tools.update({name: {"present": True, "ready": True} for name in check["needs"]})
                self.assertEqual(runner.eligibility(check, True, linux, BASELINE)[0], "authorization_required")
                ready = runner.eligibility(check, True, linux, BASELINE, allow_lab_tun=True)
                self.assertEqual(ready[0], "unavailable" if check.get("requiresTun", True) else "not_started")
                need = check["needs"][-1]
                tools[need] = {"present": False, "ready": False}
                absent = runner.eligibility(check, True, {**linux, "tunDevice": True}, BASELINE, allow_lab_tun=True)
                self.assertEqual(absent, ("unavailable", f"tool not found: {need}"))

    def test_worker_deadline_collects_partial_status_without_passing(self):
        for kind, artifact, identity_key in (("hev-tun", "tun", "transportIdentity"),
                                              ("host-probe", "tun", "transportIdentity"),
                                              ("pcap", "capture", "captureIdentity")):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as work:
                output = Path(work)
                (output / artifact).mkdir()
                identity = {"experimentId": "fixture"}
                status = output / artifact / "status.json"
                runner.save(status, {"identity": identity, "outcome": "failed", "problem": "WorkerTimeout",
                                     "stage": "worker", "workerTimeoutSeconds": 776})
                row = {identity_key: identity, "execution": {"status": "failed"},
                       "collection": {"status": "not_started"}}
                with patch.object(runner, "execute") as verifier:
                    runner.collect_scenario({"kind": kind}, output, {}, row, None)
                verifier.assert_not_called()
                self.assertEqual(row["execution"]["status"], "failed")
                self.assertEqual(row["execution"]["problem"], f"isolated {artifact} worker command exceeded 776 s")
                self.assertEqual(row["collection"]["status"], "incomplete")
                self.assertFalse(row["evidence"]["success"])
                runner.save(status, {"identity": identity, "outcome": "failed", "problem": "isolated scenario failed",
                                     "stage": "worker", "workerExit": 3, "cleanupProblem": "invalid cleanup proof"})
                with patch.object(runner, "execute") as verifier:
                    runner.collect_scenario({"kind": kind}, output, {}, row, None)
                verifier.assert_not_called()
                self.assertEqual(row["execution"]["problem"], "isolated scenario failed")
                self.assertEqual(row["evidence"]["workerExit"], 3)
                self.assertEqual(row["evidence"]["cleanupProblem"], "invalid cleanup proof")
                self.assertFalse(row["evidence"]["success"])

    def test_targeted_checkpoint_rejects_changed_lab_permissions(self):
        check = {"id": "CHECK-TEST-LAB-QUIC-DIRECT", "kind": "host-probe",
                 "systems": ["Linux"], "needs": [], "requiresTun": False, "permission": "explicit"}
        baseline = {**BASELINE, "sourceArchiveSha256": "c" * 64, "sourceManifestSha256": "d" * 64}
        linux = {"os": "Linux", "abi": "x86_64", "privileged": False, "tunDevice": False, "tools": {}}
        with (tempfile.TemporaryDirectory() as work,
              patch.object(runner, "invocation_environment", return_value=(baseline, linux, None)),
              patch.object(runner, "source_revision", return_value=baseline),
              patch.object(runner, "owned_cleanup", return_value="released"),
              patch.object(runner, "scenario_outcome",
                           return_value={"status": "passed", "collection": {"status": "complete"}}) as scenario):
            root = Path(work).resolve()
            frozen = root / "frozen"
            frozen.write_bytes(b"fixed")
            for allowed in (False, True):
                with self.subTest(allowed=allowed):
                    scenario.reset_mock()
                    output = root / str(allowed)
                    args = ([check], {check["id"]}, output, {})
                    options = {"checkpoint_inputs": (frozen,)}
                    self.assertEqual(runner.run(*args, **options, allow_lab_tun=allowed), int(not allowed))
                    summary = runner.read(output / "summary.json")
                    self.assertEqual(summary["labPermissions"],
                                     {"isolatedPcapWorker": False, "isolatedTunWorker": allowed})
                    self.assertEqual(scenario.call_count, int(allowed))
                    with self.assertRaisesRegex(ValueError, "checkpoint input identity changed"):
                        runner.run(*args, **options, resume=True, allow_lab_tun=not allowed)
                    self.assertEqual(runner.run(*args, **options, resume=True, allow_lab_tun=allowed), int(not allowed))
                    self.assertEqual(runner.read(output / "summary.json")["runId"], summary["runId"])
                    self.assertEqual(scenario.call_count, int(allowed))

    def test_host_probe_receipt_and_primary_failures_use_runner_verification(self):
        import uuid

        key = "CHECK-TEST-LAB-TUN-OWNER"
        check = next(item for item in CATALOG if item["id"] == key)
        run_id = "1"
        run = {"runId": run_id, "experimentId": uuid.UUID(int=1).hex}
        attempt = "a" * 32
        identity = {**runner.origin_for(BASELINE, run_id), "experimentId": run["experimentId"],
                    "checkpointAttempt": attempt}
        origin = runner.ROOT / "scripts/test-lab"
        sys.path.insert(0, str(origin))
        self.addCleanup(sys.path.remove, str(origin))
        import host_scenario as probe

        with tempfile.TemporaryDirectory() as tmp, patch.object(runner, "checkpoint_owner_gone", return_value=True):
            path = Path(tmp)
            capsule = path / "tun"
            capsule.mkdir()
            evidence = capsule / "probe.json"
            primary = capsule / "primary.json"
            worker = capsule / "worker-cleanup.json"
            receipt = capsule / "owner-cleanup.json"
            status = capsule / "status.json"
            runner.save(evidence, {"ownedTunObserved": True, "ownerExit": -9, "pipeReleased": True,
                                   "interfacesAfter": ["lo"], "siblingSurvived": True})
            runner.save(primary, {"identity": identity, "target": probe.OWNER, "candidate": "native",
                                  "files": {"probe.json": probe.hev.identity_file(evidence)}})
            release = {"identity": identity, "target": probe.OWNER, "candidate": "native", "exitCode": 0,
                       "interfaces": ["lo"], "fdsBefore": 4, "fdsAfter": 4, "childCount": 0,
                       "wallNs": 10, "primary": probe.hev.identity_file(primary)}

            def records(proof, final, binding=identity):
                runner.save(status, {"identity": identity, "outcome": final, "problem": None})
                runner.save(worker, proof)
                runner.save(receipt, {"identity": binding, "state": "released", "outcome": final,
                                      "workerRecord": probe.hev.identity_file(worker), "workerExit": proof["exitCode"]})

            records(release, "passed")
            self.assertEqual(runner.owned_cleanup(check, path, BASELINE, run, attempt), "released")
            verify = runner.command_for(check, path, identity)
            verify[verify.index("--output")] = "--verify"
            self.assertEqual(subprocess.run(verify, cwd=runner.ROOT).returncode, 0)
            evidence.write_bytes(b"damaged")
            self.assertEqual(subprocess.run(verify, cwd=runner.ROOT).returncode, 1)
            self.assertEqual(runner.owned_cleanup(check, path, BASELINE, run, attempt), "released")
            records({**release, "exitCode": 3, "primary": None}, "failed")
            self.assertEqual(runner.owned_cleanup(check, path, BASELINE, run, attempt), "released")
            self.assertEqual(subprocess.run(verify, cwd=runner.ROOT).returncode, 1)
            records({**release, "childCount": 1}, "passed")
            self.assertEqual(runner.owned_cleanup(check, path, BASELINE, run, attempt), "unconfirmed")
            records(release, "passed", binding={**identity, "checkpointAttempt": "b" * 32})
            self.assertEqual(runner.owned_cleanup(check, path, BASELINE, run, attempt), "unconfirmed")
            self.assertEqual(runner.owned_cleanup(check, path, BASELINE, run, "f" * 32), "unconfirmed")
            receipt.unlink()
            self.assertEqual(runner.owned_cleanup(check, path, BASELINE, run, attempt), "unconfirmed")

    def test_lwip_association_failure_keeps_first_condition_and_completed_family(self):
        path = runner.ROOT / "scripts/test-lab"
        sys.path.insert(0, str(path))
        self.addCleanup(sys.path.remove, str(path))
        import host_scenario as probe

        controls = probe.load("lwip-association-control.py")
        with self.assertRaises(controls.AssociationFailure) as error:
            controls.receive_exact(Mock(recv=Mock(return_value=b"z")), b"a")
        failure = error.exception
        self.assertEqual(failure.facts["check"], "tcp-request-payload")
        self.assertNotEqual(failure.facts["expected"]["sha256"], failure.facts["observed"]["sha256"])
        self.assertEqual(failure.facts["observed"]["size"], 1)
        with self.assertRaisesRegex(ValueError, "tcp-premature-eof"):
            controls.receive_exact(Mock(recv=Mock(return_value=b"")), b"a")
        with self.assertRaisesRegex(ValueError, "udp-peak-fds"):
            controls.require(False, "udp-peak-fds", 8, {"delta": 7})

        wire = controls.PacketPeer(Mock(), socket.AF_INET)
        wire.socket.recv.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            controls.open_tcp(wire, 41000, True)
        self.assertEqual(wire.active["operation"], "receive-synthetic-packet")
        self.assertEqual(wire.active["expected"], {"port": 41000, "segment": "SYN+ACK"})
        self.assertEqual(wire.completed["operation"], "submit-synthetic-packet")

        module = probe.load(probe.LWIP)
        identity = {"experimentId": "fixture"}

        def compare(executable, family, *, failure=None):
            if family == socket.AF_INET:
                return {"family": 4}
            failure.update(error.exception.facts)
            raise error.exception

        with tempfile.TemporaryDirectory() as work, patch.object(module.hev, "isolated"), \
                patch.object(module.hev, "ip"), patch.object(
                    module.hev, "load_script", return_value=SimpleNamespace(compare=compare)
                ), patch.object(module, "exchange") as exchange:
            output = Path(work)
            with self.assertRaisesRegex(ValueError, "tcp-request-payload"):
                module.worker(output, "parent", output, identity=identity)
            exchange.assert_not_called()
            self.assertFalse((output / "association-limits.json").exists())
            result = runner.read(output / "association-failure.json")
            self.assertEqual(result["identity"], identity)
            self.assertEqual(result["completedFamilies"], {"IPv4": {"family": 4}})
            self.assertEqual(result["failure"]["family"], "IPv6")
            self.assertEqual(result["failure"]["check"], "tcp-request-payload")
            from evidence_export import export_member, verify_export

            name = "association-failure.json"
            record, data = export_member(name, (output / name).read_bytes(), (), origin=name)
            package = output / "partial.zip"
            with zipfile.ZipFile(package, "w") as archive:
                archive.writestr(name, data)
                archive.writestr("manifest.json", json.dumps({"schemaVersion": 2, "files": [record]}))
            self.assertEqual(verify_export(package)["members"], 2)
            self.assertEqual(json.loads(data), result)
            damaged = output / "incomplete.zip"
            with zipfile.ZipFile(damaged, "w") as archive:
                archive.writestr("manifest.json", json.dumps({"schemaVersion": 2, "files": [record]}))
            with self.assertRaises(ValueError):
                verify_export(damaged)

    def test_lwip_probe_rejects_bad_payload_and_lifetime_observations(self):
        origin = runner.ROOT / "scripts/test-lab"
        sys.path.insert(0, str(origin))
        self.addCleanup(sys.path.remove, str(origin))
        import host_scenario as probe

        module = probe.load(probe.LWIP)
        fixture = {"rssKiB": 32, "threads": 2, "fds": 4}
        binaries = {name: {"size": 1024, "sha256": name} for name in ("lwip", *probe.hev.VARIANTS)}
        native = {"candidate": "native", "tcpConnections": 2, "udpAssociations": 2,
                  "tcpFlows": [[0, 0], [1, 1]] * 2, "udpFlows": [[0, 0], [1, 1]] * 3, "elapsedNs": 22, "executedBinary": None,
                  "activeFixture": fixture, "activeCandidate": None,
                  "cpuBeforeNs": {"fixture": 9, "relayChildren": 0},
                  "cpuAfterNs": {"fixture": 11, "relayChildren": 0},
                  "cpuNs": {"fixture": 2, "relayChildren": 0},
                  "tcp": [probe.hev.native.verify_payload(frame, frame) for direction in zip(*module.tcp_payloads()) for frame in direction],
                  "udp": [probe.hev.native.verify_payload(frame, frame)
                          for pair in module.udp_payloads(2) for frame in pair],
                  "progress": {"tcpReceivedNs": 1, "udpFinishedNs": 2, "tcpFinishedNs": 3}}
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            for variant in ("lwip", *probe.hev.VARIANTS):
                directory = out / module.profile_name("IPv4", 2, variant)
                directory.mkdir()
                runner.save(directory / "result.json",
                            {**native, "candidate": variant, "descriptorsBefore": 4, "descriptorsAfter": 4,
                             "executedBinary": binaries[variant], "activeCandidate": fixture})
            log = out / "IPv4-udp2-lwip/driver.log"
            valid = "stopObserved=1 netifRemoved=1 externalFdRetained=1 timerTicks=2"
            log.write_text(valid, encoding="ascii")
            with patch.object(probe.hev, "driver_facts"):
                probe.verify_lwip(out, "IPv4", 2, native, binaries)
                for marker in ("stopObserved=1", "netifRemoved=1", "externalFdRetained=1", "timerTicks=2"):
                    with self.subTest(marker=marker):
                        log.write_text(valid.replace(marker, marker[:-1] + "0"), encoding="ascii")
                        with self.assertRaisesRegex(ValueError, "cleanup proof"):
                            probe.verify_lwip(out, "IPv4", 2, native, binaries)
                log.write_text(valid, encoding="ascii")
                row = out / "IPv4-udp2-lwip/result.json"
                for key, value in (("tcp", []), ("udp", []), ("udpAssociations", 8), ("tcpConnections", 1), ("tcpFlows", [[0, 0], [1, 1], [1, 0], [0, 1]]), ("descriptorsAfter", 5),
                                   ("activeCandidate", None), ("cpuNs", {"fixture": 1, "relayChildren": 0}),
                                   ("executedBinary", {}), ("progress", {"tcpReceivedNs": 2, "udpFinishedNs": 1, "tcpFinishedNs": 3})):
                    with self.subTest(key=key):
                        data = {**native, "candidate": "lwip", "descriptorsBefore": 4,
                                "descriptorsAfter": 4, "executedBinary": binaries["lwip"],
                                "activeCandidate": fixture, key: value}
                        runner.save(row, data)
                        with self.assertRaises(ValueError):
                            probe.verify_lwip(out, "IPv4", 2, native, binaries)

    def test_lwip_comparison_native_fixture_keeps_two_tcp_and_all_udp_associations(self):
        import socket

        origin = runner.ROOT / "scripts/test-lab"
        sys.path.insert(0, str(origin))
        self.addCleanup(sys.path.remove, str(origin))
        import host_scenario as probe

        module = probe.load(probe.LWIP)
        with tempfile.TemporaryDirectory() as tmp:
            for family in (socket.AF_INET, socket.AF_INET6):
                for count in module.UDP_COUNTS:
                    with self.subTest(family=family.name, count=count):
                        result = module.exchange(Path(tmp), family, count=count)
                        self.assertEqual(result["tcpConnections"], 2)
                        self.assertEqual(result["udpAssociations"], count)
                        self.assertEqual(len(result["tcp"]), 4)
                        self.assertEqual(len(result["udp"]), 6 * count)
                        self.assertEqual(len({entry["sha256"] for entry in result["tcp"]}), 4)
                        # Tagged packets and distinct sockets distinguish every pair.
                        self.assertEqual(len({entry["sha256"] for entry in result["udp"]}), 6 * count)
                        progress = result["progress"]
                        self.assertLess(progress["tcpReceivedNs"], progress["udpFinishedNs"])
                        self.assertLess(progress["udpFinishedNs"], progress["tcpFinishedNs"])
                        print(f"{family.name} tcp=2 udp={count} verified={len(result['udp'])}")

    def test_lwip_continuous_fixture_rejects_bad_data_eof_and_gaps(self):
        import copy

        origin = runner.ROOT / "scripts/test-lab"
        sys.path.insert(0, str(origin))
        self.addCleanup(sys.path.remove, str(origin))
        import host_scenario as probe

        lwip = probe.load(probe.LWIP)
        with tempfile.TemporaryDirectory() as work, patch.object(lwip.hev, "LONG_STEPS", 4):
            for family in lwip.hev.FAMILIES:
                record = lwip.exchange(Path(work), family, continuous=True)
                lwip.verify_continuous(record)
                self.assertEqual(len(record["completedNs"]), 4)
                for key in ("terminal", "tcp", "udp", "completedNs"):
                    bad = copy.deepcopy(record)
                    if key == "tcp":
                        bad[key]["0"].pop()
                    elif key == "completedNs":
                        bad[key][-1] += 2_000_000_000
                    else:
                        bad[key].pop()
                    with self.assertRaises(ValueError):
                        lwip.verify_continuous(bad)

    def test_lwip_continuous_failure_retains_first_context_and_gates_next_window(self):
        origin = runner.ROOT / "scripts/test-lab"
        sys.path.insert(0, str(origin))
        self.addCleanup(sys.path.remove, str(origin))
        import host_scenario as probe

        lwip = probe.load(probe.LWIP)
        with patch.object(lwip.hev.native, "drain_stream", side_effect=lambda _, data, **kw: data):
            with self.assertRaises(lwip.ContinuousWindowError) as rejected:
                lwip.continuous_transfer([Mock(), Mock()], [Mock(), Mock()],
                                         lambda *a, **k: ([1, 2, 3, 4], [[0, 0], [1, 2]]), {}, Mock())
        failure = rejected.exception.facts
        self.assertEqual(failure["stepIndex"], 0)
        self.assertEqual(failure["completedSteps"], 0)
        self.assertEqual(failure["tcpRequestsVerified"], {"0": 1, "1": 1})
        self.assertEqual(failure["association"], {"expected": [[0, 0], [1, 1]],
                         "observed": [[0, 0], [1, 2]], "verifiedDatagramsInStep": 4})

        for unsafe in (None, "fd", "child", "isolation", "input"):
            with self.subTest(unsafe=unsafe), tempfile.TemporaryDirectory() as work:
                out = Path(work)
                calls = []
                clock_input = out / "input.txt"
                clock_input.write_bytes(b"frozen")
                stamp = runner.checkpoint_tree(clock_input)
                identity = {"experimentId": "unit"}

                def exchange(directory, family, candidate, *, window, **kwargs):
                    calls.append(directory.name)
                    if candidate != "lwip" or len(calls) != 2:
                        return {"candidate": candidate}
                    lwip.hev.save(directory / "failure.json", {**window, **failure})
                    if unsafe == "input":
                        clock_input.write_bytes(b"mutated")
                    raise rejected.exception

                def isolation(_parent):
                    if unsafe == "isolation" and len(calls) == 2:
                        raise lwip.hev.IsolationError("synthetic isolation loss")

                def descriptors(_path):
                    return [1, 2, 3] if unsafe == "fd" and len(calls) == 2 else [1, 2]

                def children(_path):
                    return iter((Path("1"), Path("2"))) if unsafe == "child" and len(calls) == 2 else iter((Path("1"),))

                with (patch.object(lwip, "exchange", side_effect=exchange),
                      patch.object(lwip.hev, "isolated", side_effect=isolation),
                      patch.object(lwip.os, "listdir", side_effect=descriptors),
                      patch.object(Path, "iterdir", children)):
                    with self.assertRaises(lwip.hev.IsolationError if unsafe else ValueError):
                        lwip.continuous_worker(out, "parent", out, identity,
                                               lambda: runner.checkpoint_tree(clock_input) == stamp)
                self.assertEqual(len(calls), 2 if unsafe else 8)
                self.assertTrue((out / "IPv4-native/result.json").is_file())
                self.assertEqual(lwip.hev.load(out / "IPv4-lwip/failure.json")["identity"], identity)
                self.assertFalse((out / "IPv4-lwip/result.json").exists())
                self.assertEqual((out / "IPv4-lwip/release.json").is_file(), unsafe is None)
                if unsafe is None:
                    receipt = {"identity": identity, "target": probe.LWIP, "candidate": probe.LWIP_CONTINUOUS,
                               "exitCode": 3, "interfaces": ["lo"], "fdsBefore": 2, "fdsAfter": 2,
                               "childCount": 0, "wallNs": 1, "observations": probe.continuous_observations(out)}
                    lwip.hev.save(out / "worker-cleanup.json", receipt)
                    self.assertEqual(probe.verify_release(out, probe.LWIP, probe.LWIP_CONTINUOUS, identity), 3)
                    (out / "IPv4-lwip/failure.json").write_text("{}", encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, "observations changed"):
                        probe.verify_release(out, probe.LWIP, probe.LWIP_CONTINUOUS, identity)

    def test_lwip_fixture_preserves_accepted_endpoint_through_tcp_fin(self):
        import errno
        import socket

        origin = runner.ROOT / "scripts/test-lab"
        sys.path.insert(0, str(origin))
        self.addCleanup(sys.path.remove, str(origin))
        import host_scenario as probe

        module = probe.load(probe.LWIP)
        shutdown = socket.socket.shutdown
        getpeername = socket.socket.getpeername
        finished = set()

        def half_close(peer, how):
            shutdown(peer, how)
            if how == socket.SHUT_WR:
                finished.add(peer)

        def live_endpoint(peer):
            if peer in finished:
                raise OSError(errno.ENOTCONN, "synthetic endpoint unavailable after FIN")
            return getpeername(peer)

        with patch.object(socket.socket, "shutdown", half_close), \
                patch.object(socket.socket, "getpeername", live_endpoint), tempfile.TemporaryDirectory() as tmp:
            for family in (socket.AF_INET, socket.AF_INET6):
                with self.subTest(family=family.name):
                    result = module.exchange(Path(tmp), family)
                    self.assertEqual(result["tcpFlows"], [[0, 0], [1, 1]] * 2)
                    self.assertEqual(result["udpFlows"], [[0, 0], [1, 1]] * 3)
            self.assertEqual(len(finished), 8)

    def test_lwip_fixture_rejects_collapsed_and_misrouted_live_flows(self):
        import socket
        import types

        origin = runner.ROOT / "scripts/test-lab"
        sys.path.insert(0, str(origin))
        self.addCleanup(sys.path.remove, str(origin))
        source = (origin / "lwip-direct.py").read_text(encoding="utf-8")
        select_udp = "client = clients_udp[sequence % count]"
        pair_tcp = "zip(fixtures_tcp, clients_tcp, sizes_tcp, strict=True)"
        changes = (
            (select_udp, "client = clients_udp[0]", "UDP flow coverage"),
            (select_udp, "client = clients_udp[(sequence + sequence // count) % count]", "UDP flow coverage"),
            (pair_tcp, "zip(reversed(fixtures_tcp), reversed(clients_tcp), sizes_tcp, strict=True)",
             "TCP flow coverage"),
        )
        for before, after, reason in changes:
            self.assertEqual(source.count(before), 1)
            mutant = types.ModuleType("lwip_flow_control")
            exec(compile(source.replace(before, after), "<loopback mutation>", "exec"), mutant.__dict__)
            for family in (socket.AF_INET, socket.AF_INET6):
                with self.subTest(mutation=after, family=family.name), tempfile.TemporaryDirectory() as tmp:
                    with self.assertRaisesRegex(ValueError, reason):
                        mutant.exchange(Path(tmp), family, count=8)
                    print(f"{family.name} expected rejection: {reason} ({after})")

    def test_lwip_association_limit_validation_requires_both_families_and_reuse(self):
        origin = runner.ROOT / "scripts/test-lab"
        sys.path.insert(0, str(origin))
        self.addCleanup(sys.path.remove, str(origin))
        import host_scenario as probe

        facts = {"tcpPeak": 2, "tcpOverflowRejected": True, "tcpResetReleased": True,
                 "tcpReplacementAndNeighbor": True, "udpPeakOwned": 8, "udpOwnedAfterIdle": 1,
                 "overflowRejected": True, "neighborPreserved": True, "capacityReused": True,
                 "cleanup": "stopObserved=1 netifRemoved=1 externalFdRetained=1 timerTicks=3"}
        ipv4, ipv6 = {**facts, "family": 4}, {**facts, "family": 6}
        probe.verify_association_limits({"IPv4": ipv4, "IPv6": ipv6})
        with self.assertRaises(ValueError):
            probe.verify_association_limits({"IPv4": ipv4})
        for key, value in (("udpOwnedAfterIdle", 2), ("capacityReused", False), ("cleanup", "")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                probe.verify_association_limits({"IPv4": ipv4, "IPv6": {**ipv6, key: value}})

    def test_profiles_validate_every_required_selection_and_cli_contract(self):
        document = runner.read(runner.CATALOG)
        research = {"CHECK-TEST-LAB-RUST-TUN", "CHECK-TEST-LAB-STABILITY-RUST", "CHECK-TEST-LAB-QUIC-RUST"}
        self.assertTrue(research <= {row["id"] for row in document["checks"]})
        for profile in ("host", "stability"):
            self.assertTrue(research.isdisjoint(row["id"] for row in runner.lab_plan(document, profile)))
        for key in research:
            with self.subTest(research=key):
                altered = runner.read(runner.CATALOG)
                altered["labProfiles"]["host"].append(key)
                with self.assertRaisesRegex(ValueError, key):
                    runner.lab_plan(altered, "host")
        for key in document["labProfiles"]["host"]:
            with self.subTest(key=key):
                altered = runner.read(runner.CATALOG)
                altered["labProfiles"]["host"].remove(key)
                with self.assertRaisesRegex(ValueError, key):
                    runner.lab_plan(altered, "host")
        mutations = (("CHECK-TEST-LAB-QUIC-GO", "needs", []),
                     ("CHECK-TEST-LAB-TUN-OWNER", "requiresTun", False),
                     ("CHECK-TEST-LAB-STABILITY", "long", False),
                     ("CHECK-1B-DNS-RESEARCH", "target", "test_network_observation_research.py"))
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            catalog = directory / "checks.json"
            for key, name, value in mutations:
                with self.subTest(key=key, field=name):
                    altered = runner.read(runner.CATALOG)
                    next(row for row in altered["checks"] if row["id"] == key)[name] = value
                    runner.save(catalog, altered)
                    for args in (["--plan", "host"], ["--qualification-host", "--output", str(directory / "run")]):
                        with patch.object(runner, "CATALOG", catalog), patch.object(sys, "argv", ["runner", *args]), \
                                patch("sys.stderr", new_callable=io.StringIO) as stderr, patch.object(runner, "run") as run:
                            try:
                                code = runner.main()
                            except SystemExit as error:
                                code = error.code
                            self.assertNotEqual(code, 0)
                            self.assertIn(key, stderr.getvalue())
                            run.assert_not_called()
            for key in research:
                options = ["runner", "--only", key, "--allow-lab-tun", "--output", str(directory / "run")]
                frozen = ["--checkpoint-input", str(directory / "inputs")]
                altered = runner.read(runner.CATALOG)
                entry = next(row for row in altered["checks"] if row["id"] == key)
                for case in ("valid", "missing-input", "changed-target"):
                    with self.subTest(research=key, case=case):
                        if case == "changed-target":
                            entry["target"] = "incorrect"
                        runner.save(catalog, altered)
                        args = options if case == "missing-input" else [*options, *frozen]
                        with (patch.object(runner, "CATALOG", catalog), patch.object(sys, "argv", args),
                              patch("sys.stderr", new_callable=io.StringIO), patch.object(runner, "run") as run):
                            if case == "valid":
                                runner.main()
                                self.assertEqual(run.call_args.args[1], {key})
                            else:
                                with self.assertRaises(SystemExit) as error:
                                    runner.main()
                                self.assertEqual(error.exception.code, 2)
                                run.assert_not_called()

    def test_probe_status_without_version_accepts_silent_success_and_rejects_errors(self):
        command = [sys.executable, "-B", "-c"]
        import os
        environment = dict(os.environ)
        self.assertIs(runner.probe([*command, "pass"], environment, status_only=True), True)
        self.assertIsNone(runner.probe([*command, "pass"], environment))
        self.assertIsNone(runner.probe([*command, "raise SystemExit(4)"], environment, status_only=True))
        self.assertIsNone(runner.probe(["nonexistent-fixture-check-executable"], environment, status_only=True))
        with patch.object(runner.subprocess, "run", side_effect=subprocess.TimeoutExpired(command, 12)):
            self.assertIsNone(runner.probe(command, environment, status_only=True))

    def test_versionless_capabilities_flow_from_inventory_to_commands(self):
        import os
        import signal
        keys = {"quic", "pidfd", "goInputs", "rustInputs"}

        def probe(command, _env, *_args, status_only=False):
            if "--check-inputs" in command:
                return "candidate input locations available"
            return True if status_only else None

        def run_inventory():
            return runner.inventory(dict(os.environ))

        with patch.object(runner.platform, "system", return_value="Linux"), \
                patch.object(runner.os, "geteuid", create=True, return_value=1000), \
                patch.object(runner.os, "pidfd_open", create=True, return_value=123) as open_pid, \
                patch.object(signal, "pidfd_send_signal", create=True), patch.object(runner.os, "close") as close, \
                patch.object(runner, "probe", side_effect=probe):
            info = run_inventory()
            open_pid.assert_called_once_with(os.getpid())
            close.assert_called_once_with(123)
            for key in keys:
                self.assertEqual(info["tools"][key], {"present": True, "ready": True, "version": None})
            open_pid.side_effect = PermissionError
            self.assertFalse(run_inventory()["tools"]["pidfd"]["ready"])
        chosen = []
        for check in runner.lab_plan(runner.read(runner.CATALOG), "host"):
            if not set(check["needs"]) & keys:
                continue
            tools = {name: {"present": True, "ready": True} for name in check["needs"]}
            tools.update({name: info["tools"][name] for name in keys})
            eligible = {**info, "tunDevice": True, "abi": "x86_64", "tools": tools}
            self.assertEqual(runner.eligibility(check, True, eligible, BASELINE, allow_lab_tun=True),
                             ("not_started", None))
            self.assertIn(check["target"], runner.command_for(check, Path("evidence"), {}))
            chosen.append(check["id"])
        self.assertTrue(chosen)

    def test_checkpoint_freezes_copy_venv_content_and_refuses_aliases(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            venv = root / "venv"
            subprocess.run([sys.executable, "-B", "-m", "venv", "--without-pip", "--copies", str(venv)],
                           check=True, capture_output=True)
            alias = venv / "lib64"
            if alias.is_symlink():
                self.assertEqual(alias.readlink(), Path("lib"))
                with self.assertRaisesRegex(ValueError, "must not contain links"):
                    runner.checkpoint_tree(venv)
                alias.unlink()
            check = {"id": "QUIC", "needs": ["quic"]}
            baseline = {key: BASELINE[key] for key in ("commit", "tree", "status")}
            roots = (check,), {"QUIC"}, baseline, {"tools": {}}, {}, (), {}
            with patch.object(sys, "prefix", str(venv)):
                identity, current = runner.checkpoint_identity(*roots)
                self.assertTrue(current())
                self.assertEqual(runner.checkpoint_identity(*roots)[0], identity)
                marker = venv / "pyvenv.cfg"
                marker.write_bytes(marker.read_bytes() + bytes((10,)) + b"# change")
                self.assertFalse(current())
                new_identity, current = runner.checkpoint_identity(*roots)
                self.assertNotEqual(new_identity, identity)
                outside = root / "outside"
                outside.write_text("foreign")
                link = venv / "foreign"
                with file_aliases() as alias_link:
                    alias_link(link, str(outside))
                    with self.assertRaisesRegex(ValueError, "must not contain links"):
                        runner.checkpoint_identity(*roots)
                    link.unlink()
                    alias_link(link, marker.name)
                    with self.assertRaisesRegex(ValueError, "must not contain links"):
                        runner.checkpoint_identity(*roots)
                    try:
                        valid = current()
                    except ValueError:
                        valid = False
                self.assertFalse(valid)

    def test_lab_plan_lists_catalog_without_running_probes_or_scenarios(self):
        document = runner.read(runner.CATALOG)
        with patch.object(sys, "argv", ["test_runner.py", "--plan", "host"]), patch.object(
            runner, "inventory"
        ) as inventory, patch.object(runner, "revision") as revision, patch.object(
            runner, "run"
        ) as run, patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(runner.main(), 0)
            inventory.assert_not_called()
            revision.assert_not_called()
            run.assert_not_called()
        plan = json.loads(output.getvalue())
        self.assertEqual(plan["checks"], runner.lab_plan(document, "host"))
        checks = {check["id"] for check in plan["checks"]}
        self.assertIn("CHECK-TEST-LAB-PCAP", checks)
        self.assertIn("CHECK-1B-ANDROID-BUILD", checks)
        self.assertNotIn("CHECK-1B-BUILD", checks)
        self.assertNotIn("CHECK-1G-PHYSICAL", checks)
        self.assertNotIn("CHECK-1B-CI", checks)

    def test_quick_doctor_reports_missing_tools_without_invoking_scenarios(self):
        argv = ["test_runner.py", "--doctor", "quick"]
        with patch.object(sys, "argv", argv), patch.object(
            runner.subprocess, "check_output", side_effect=FileNotFoundError("git")
        ), patch.object(runner, "inventory") as inventory, patch.object(
            runner, "run"
        ) as run, patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(runner.main(), 1)
            inventory.assert_not_called()
            run.assert_not_called()
        result = json.loads(output.getvalue())
        self.assertIsNone(result["revision"])
        self.assertTrue(all(row["status"] == "preparation_error" for row in result["checks"]))
        self.assertIn("Git executable not found", output.getvalue())

    def test_lab_pcap_requires_linux_opt_in_and_unprivileged_parent(self):
        check = next(check for check in CATALOG if check["kind"] == "pcap")
        tools = {name: {"present": True, "ready": True} for name in check["needs"]}
        linux = {"os": "Linux", "tools": tools}
        self.assertEqual(runner.eligibility(check, True, ENVIRONMENT, BASELINE)[0], "unavailable")
        self.assertEqual(runner.eligibility(check, True, linux, BASELINE)[0], "authorization_required")
        self.assertEqual(runner.eligibility(check, True, linux, BASELINE, allow_lab_pcap=True)[0], "not_started")
        self.assertEqual(runner.eligibility(check, True, {**linux, "privileged": True}, BASELINE,
                                            allow_lab_pcap=True)[0], "preparation_error")
        tools["ethtool"] = {"present": False, "ready": False}
        self.assertEqual(runner.eligibility(check, True, linux, BASELINE, allow_lab_pcap=True),
                         ("unavailable", "tool not found: ethtool"))

    def test_hev_tun_requires_separate_permission_and_character_device(self):
        check = next(check for check in CATALOG if check["kind"] == "hev-tun")
        linux = {"os": "Linux", "abi": "x86_64", "tunDevice": True,
                 "tools": {name: {"present": True, "ready": True} for name in check["needs"]}}
        doctor = runner.doctor_check(check, linux, BASELINE, None)
        self.assertTrue(doctor["technicalReady"])
        self.assertFalse(doctor["permissionGranted"])
        self.assertEqual(doctor["status"], "authorization_required")
        self.assertEqual(runner.eligibility(check, True, linux, BASELINE, allow_lab_pcap=True)[0],
                         "authorization_required")
        self.assertEqual(runner.eligibility(check, True, linux, BASELINE, allow_lab_tun=True)[0], "not_started")
        for unavailable in ({"tunDevice": False}, {"abi": "aarch64"}):
            self.assertFalse(runner.doctor_check(check, {**linux, **unavailable}, BASELINE, None)["technicalReady"])
        self.assertEqual(runner.eligibility(check, True, {**linux, "privileged": True}, BASELINE,
                                            allow_lab_tun=True)[0], "preparation_error")

    def test_lab_pcap_rejects_foreign_and_unverified_evidence(self):
        check = next(check for check in CATALOG if check["kind"] == "pcap")
        run_id = "12"
        expected = {"experimentId": "0000000000000000000000000000000c", "runId": run_id,
                    "commit": BASELINE["commit"], "tree": BASELINE["tree"]}
        cases = (
            (expected, 0, 0, "passed", "passed", "complete"),
            (expected, 0, 1, "passed", "collection_error", "incomplete"),
            ({**expected, "tree": "9" * 40}, 0, 0, "passed", "collection_error", "error"),
            (None, 0, 0, "passed", "collection_error", "error"),
            (expected, 1, 0, "failed", "failed", "incomplete"),
            (expected, 1, 0, "preparation_error", "preparation_error", "incomplete"),
        )
        for recorded, capture_exit, verify_exit, outcome, status, collection in cases:
            with self.subTest(status=status, collection=collection), tempfile.TemporaryDirectory() as tmp:
                directory = Path(tmp)

                def invoke(command, log, environment):
                    self.assertEqual(json.loads(command[-1]), expected)
                    if "--output" in command:
                        capture = Path(command[-3])
                        capture.mkdir()
                        self.assertIn("--user-namespace", command)
                        envelope = {"identity": recorded, "outcome": outcome}
                        runner.save(capture / "status.json", envelope if recorded else [])
                        return capture_exit, False, None
                    self.assertEqual(Path(command[-3]), directory / "capture")
                    self.assertIn("--verify", command)
                    return verify_exit, False, None

                with patch.object(runner, "execute", side_effect=invoke) as execute:
                    result = runner.scenario_outcome(check, directory, {}, BASELINE, run_id)
                self.assertEqual((result["status"], result["collection"]["status"]), (status, collection))
                self.assertEqual(execute.call_count, 2 if recorded == expected and capture_exit == 0 else 1)

    def test_host_run_keeps_primary_failure_and_continues_independent_group(self):
        self.enterContext(patch.object(runner.platform, "system", return_value="Windows"))
        first = {**CHECK, "id": "FIRST"}
        second = {**CHECK, "id": "SECOND"}
        with tempfile.TemporaryDirectory() as tmp, patch.object(runner, "revision", return_value=BASELINE), patch.object(
            runner, "inventory", return_value=ENVIRONMENT
        ), patch.object(runner, "scenario_outcome", side_effect=[
            {"status": "failed"}, {"status": "passed"},
        ]), patch("sys.stdout", new_callable=io.StringIO):
            run = Path(tmp) / "run"
            self.assertEqual(runner.run([first, second], {"FIRST", "SECOND"}, run, {}, profile="host"), 1)
            self.assertEqual(runner.read(run / "FIRST/result.json")["status"], "failed")
            self.assertEqual(runner.read(run / "SECOND/result.json")["status"], "passed")
            summary = runner.read(run / "summary.json")
            self.assertEqual(summary["labProfile"], "host")
            self.assertFalse(summary["success"])

    def test_posix_wrapper_runs_through_sh_for_tracked_non_executable_file(self):
        with patch.object(runner.os, "name", "posix"):
            self.assertEqual(runner.wrapper_command("gradlew"), ["sh", "gradlew"])


    def test_host_without_git_records_blocked_checks_and_keeps_output(self):
        self.enterContext(patch.object(runner.platform, "system", return_value="Windows"))
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            runner.subprocess, "check_output", side_effect=FileNotFoundError("git")
        ), patch.object(runner, "inventory") as inventory, patch.object(
            runner, "execute"
        ) as execute, patch("sys.stderr", new_callable=io.StringIO):
            run = Path(tmp) / "run"
            self.assertEqual(runner.run([CHECK], {CHECK["id"]}, run, {}, profile="host"), 1)
            summary = runner.read(run / "summary.json")
            self.assertIn("Git executable not found", summary["checks"][0]["reason"])
            self.assertEqual(summary["checks"][0]["status"], "preparation_error")
            self.assertFalse(summary["success"])
            self.assertIsNone(summary["revision"])
            inventory.assert_not_called()
            execute.assert_not_called()

    def test_host_root_is_rejected_before_probes_or_scenarios(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            runner.platform, "system", return_value="Linux"
        ), patch.object(runner.os, "geteuid", create=True, return_value=0), patch.object(
            runner, "revision"
        ) as revision, patch.object(runner, "inventory") as inventory, patch("sys.stderr", new_callable=io.StringIO):
            run = Path(tmp) / "run"
            self.assertEqual(runner.run([CHECK], {CHECK["id"]}, run, {}, profile="host"), 1)
            summary = runner.read(run / "summary.json")
            self.assertEqual(summary["checks"][0]["status"], "preparation_error")
            self.assertIn("ordinary user", summary["preparationError"])
            revision.assert_not_called()
            inventory.assert_not_called()

    def test_inventory_does_not_qualify_sdk_or_hev_with_missing_inputs(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(runner.shutil, "which", return_value=None):
            root = Path(tmp)
            files = {
                "gradle/wrapper/gradle-wrapper.properties": "distributionUrl=gradle-8.13-bin.zip",
                "gradle/libs.versions.toml": '[versions]\nandroid-compile = "36"\n',
                "vpn/build.gradle.kts": 'ndkVersion = "28.2.13676358"',
                ".github/workflows/android-build.yml": 'sdkmanager "build-tools;35.0.0"',
                "sdk/platforms/android-36/android.jar": "",
                "sdk/ndk/28.2.13676358/source.properties": "",
            }
            for relative, data in files.items():
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(data, encoding="utf-8")
            environment = {"ANDROID_HOME": str(root / "sdk")}
            with patch.object(runner, "ROOT", root):
                tools = runner.inventory(environment)["tools"]
                self.assertFalse(tools["sdk"]["ready"])
                self.assertFalse(tools["hev"]["ready"])
                self.assertEqual(tools["sdk"]["buildToolsRequired"], "35.0.0")
                for relative in ["sdk/build-tools/35.0.0/source.properties", *runner.HEV_INPUTS]:
                    path = root / relative
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.touch()
                tools = runner.inventory(environment)["tools"]
                self.assertTrue(tools["sdk"]["ready"])
                self.assertTrue(tools["hev"]["ready"])
                (root / ".native/hev/third-part/lwip/Android.mk").unlink()
                self.assertFalse(runner.inventory(environment)["tools"]["hev"]["ready"])


    def test_local_capture_namespace_failure_never_falls_back_to_sudo(self):
        spec = spec_from_file_location("kernel_ops_pcap", runner.ROOT / "scripts/kernel-ops-pcap.py")
        capture = module_from_spec(spec)
        spec.loader.exec_module(capture)
        identity = {"experimentId": "a" * 32}
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            capture.platform, "system", return_value="Linux"
        ), patch.object(capture.platform, "machine", return_value="x86_64"), patch.object(
            capture.os, "geteuid", create=True, return_value=1000
        ), patch.object(capture, "ns_id", return_value="fixture"), patch.object(
            capture.subprocess, "Popen", side_effect=FileNotFoundError("unshare")
        ) as popen:
            results = Path(tmp) / "capture"
            self.assertEqual(capture.run(results, identity, user_namespace=True), 1)
            popen.assert_called_once()
            self.assertEqual(popen.call_args.args[0][:10], [
                "unshare", "--user", "--map-root-user", "--net", "--pid", "--fork",
                "--kill-child", "--mount-proc", "--", sys.executable])
            self.assertEqual(runner.read(results / "status.json")["outcome"], "preparation_error")

    def test_pcap_reject_retains_local_diagnostics_and_separates_verification(self):
        spec = spec_from_file_location("kernel_ops_pcap", runner.ROOT / "scripts/kernel-ops-pcap.py")
        capture = module_from_spec(spec)
        spec.loader.exec_module(capture)
        owner = capture.owner_module()
        identity = {"experimentId": "a" * 32, "checkpointAttempt": "b" * 32}
        read = Path.read_text
        def proc_text(path, *args, **kwargs):
            if path.name == "stat" and path.parent.name == "self":
                return "401 (fixture) " + " ".join(["S"] + ["1"] * 19)
            if path.name == "boot_id":
                return "fixture-boot"
            return read(path, *args, **kwargs)

        for event in ("success", "prelaunch", "validator", "internal-timeout", "timeout", "cancel", "killed",
                      "mutated-proof"):
            with self.subTest(event=event), tempfile.TemporaryDirectory() as tmp, ExitStack() as context:
                output = Path(tmp) / "capture"
                process = Mock()
                process.__enter__ = Mock(return_value=process)
                process.__exit__ = Mock(return_value=False)
                proof = {"identity": identity, "exitCode": 0, "problem": None, "pidNamespace": "3:4",
                         "networkNamespace": "3:5", "parentNetworkNamespace": "3:6",
                         "network": {"freshNamespace": True, "interfaces": ["lo"], "mainRoutes": [],
                                     "addresses": ["127.0.0.1/8"]},
                         "fdsBefore": 4, "fdsAfter": 4, "childCount": 0, "captureFd": 12,
                         "captureFdClosed": True, "fixtureStartedPid": 2,
                         "fixture": {"fixtureReaped": True, "fixturePid": 2, "fixtureExitCode": 0}}

                def fake_worker(command, **_):
                    if event == "prelaunch":
                        raise FileNotFoundError("unshare")
                    private = Path(command[command.index("--worker") + 1])
                    (private / "synthetic.pcap").write_bytes(b"synthetic rejected packet fixture")
                    (private / "fixture.log").write_text("fixture private", encoding="utf-8")
                    if event in ("timeout", "cancel"):
                        error = subprocess.TimeoutExpired(command, 100) if event == "timeout" else KeyboardInterrupt()
                        process.wait.side_effect = [error, -9]
                    elif event == "killed":
                        process.wait.return_value = -9
                    else:
                        code = 3 if event == "internal-timeout" else 0
                        info = {**proof, "exitCode": code, "problem": "capture timed out" if code else None}
                        if code:
                            info["fixture"] = {**proof["fixture"], "fixtureExitCode": -9}
                        owner.save(output / "worker-cleanup.json", info)
                        for filename in ("capture.json", "report.txt"):
                            (private / filename).write_text("synthetic staged file", encoding="utf-8")
                        process.wait.return_value = code
                    return process

                context.enter_context(patch.object(capture, "owner_module", return_value=owner))
                context.enter_context(patch.object(capture.platform, "system", return_value="Linux"))
                context.enter_context(patch.object(capture.platform, "machine", return_value="x86_64"))
                context.enter_context(patch.object(capture.os, "geteuid", create=True, return_value=1000))
                context.enter_context(patch.object(capture, "ns_id", return_value="3:6"))
                context.enter_context(patch.object(Path, "read_text", proc_text))
                context.enter_context(patch.object(capture.subprocess, "Popen", side_effect=fake_worker))
                verifier = capture.verify_publication
                with patch.object(capture, "verify_publication",
                                  side_effect=ValueError("validation rejected") if event == "validator" else None):
                    if event == "cancel":
                        with self.assertRaises(KeyboardInterrupt):
                            capture.run(output, identity, user_namespace=True)
                    else:
                        self.assertEqual(capture.run(output, identity, user_namespace=True),
                                         0 if event in ("success", "mutated-proof") else 1)
                if event in ("timeout", "cancel"):
                    process.kill.assert_called_once()
                    self.assertEqual(process.wait.call_count, 2)
                if event in ("success", "validator", "internal-timeout", "prelaunch", "mutated-proof"):
                    receipt = runner.read(output / "owner-cleanup.json")
                    self.assertEqual(receipt["state"], "not_started" if event == "prelaunch" else "released")
                    owner.verify_cleanup(output, identity, (), verify_release=lambda: capture.verify_release(output, identity))
                    if event == "mutated-proof":
                        owner.save(output / "worker-cleanup.json", {**proof, "fdsAfter": 5})
                        with self.assertRaises(ValueError):
                            owner.verify_cleanup(output, identity, (),
                                                 verify_release=lambda: capture.verify_release(output, identity))
                else:
                    self.assertFalse((output / "owner-cleanup.json").exists())
                if event not in ("prelaunch", "success", "mutated-proof"):
                    report = runner.read(output / "rejected/diagnostic.json")
                    self.assertEqual(report["identity"], identity)
                    self.assertFalse(report["exportRaw"])
                    self.assertTrue(report["files"]["synthetic.pcap"]["rawLocalOnly"])
                    self.assertFalse((output / "synthetic.pcap").exists())
                    if event != "cancel":
                        with self.assertRaisesRegex(ValueError, "not successful"):
                            verifier(output, identity)

    def test_pcap_worker_requires_namespace_fd_and_child_release(self):
        spec = spec_from_file_location("kernel_ops_pcap", runner.ROOT / "scripts/kernel-ops-pcap.py")
        capture = module_from_spec(spec)
        spec.loader.exec_module(capture)
        identity = {"experimentId": "a" * 32, "checkpointAttempt": "b" * 32}
        network = {"freshNamespace": True, "interfaces": ["lo"], "mainRoutes": [],
                   "addresses": ["127.0.0.1/8"]}
        for case in ("normal", "fixture-failure", "fd-retained", "child-retained", "foreign-namespace"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as work, ExitStack() as context:
                output = Path(work)
                directory = output / "private"
                directory.mkdir()
                read, write = os.pipe()
                os.close(write)
                if case != "fd-retained":
                    os.close(read)
                else:
                    context.callback(os.close, read)

                def fixture(*_, **__):
                    capture.save(directory / "capture-acquired.json", {"fd": read})
                    capture.save(directory / "fixture-start.json", {"pid": 2})
                    capture.save(directory / "capture-state.json", {"fixturePid": 2, "fixtureReaped": True,
                        "fixtureExitCode": 2 if case == "fixture-failure" else 0})
                    if case == "fixture-failure":
                        raise ValueError("fixture failed")

                context.enter_context(patch.object(capture, "pid_namespace", side_effect=[
                    "1:2", "1:99" if case == "foreign-namespace" else "1:2"]))
                context.enter_context(patch.object(capture, "ns_id", return_value="1:3"))
                context.enter_context(patch.object(capture, "isolation", return_value=network))
                context.enter_context(patch.object(capture.subprocess, "run"))
                context.enter_context(patch.object(capture.os, "listdir", return_value=[1, 2, 3, 4]))
                context.enter_context(patch.object(capture.os, "WNOHANG", 1, create=True))
                context.enter_context(patch.object(capture.os, "waitpid", create=True,
                    return_value=(0, 0), side_effect=None if case == "child-retained" else ChildProcessError))
                context.enter_context(patch.object(Path, "iterdir", return_value=iter(())))
                context.enter_context(patch.object(capture, "worker", side_effect=fixture))
                if case in ("normal", "fixture-failure"):
                    code = 0 if case == "normal" else 3
                    self.assertEqual(capture.owned_worker(directory, identity, "1:4"), code)
                    self.assertEqual(capture.verify_release(output, identity), code)
                else:
                    with self.assertRaises(ValueError):
                        capture.owned_worker(directory, identity, "1:4")
                    self.assertFalse((output / "worker-cleanup.json").exists())

    def test_pcap_runner_fails_closed_and_resumes_only_with_bound_release(self):
        capture = next(check for check in CATALOG if check["id"] == "CHECK-TEST-LAB-PCAP")
        spec = spec_from_file_location("kernel_ops_pcap", runner.ROOT / capture["target"])
        pcap = module_from_spec(spec)
        spec.loader.exec_module(pcap)
        owner = pcap.owner_module()
        baseline = {key: BASELINE[key] for key in ("commit", "tree", "status")}
        tools = {"os": "Linux", "tunDevice": False, "tools": {
            name: {"present": True, "ready": True} for name in capture["needs"]}}
        self.assertEqual(runner.eligibility(capture, True, tools, baseline, allow_lab_pcap=True)[0], "not_started")
        self.assertEqual(runner.eligibility(capture, True, tools, baseline, allow_lab_tun=True)[0],
                         "authorization_required")
        next_check = {**capture, "kind": "unittest", "id": "NEXT", "permission": None}
        process = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.buffer.read()"],
                                   stdin=subprocess.PIPE)
        try:
            for mode in ("missing", "foreign", "other-attempt", "contradiction", "changed", "released",
                         "prelaunch", "cancelled-then-resume"):
                with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp, ExitStack() as patches:
                    output, frozen = Path(tmp) / "results", Path(tmp) / "input"
                    frozen.write_text("fixed", encoding="utf-8")
                    invoked = []

                    def scenario(check, path, _environment, source, run_id, *, attempt=None):
                        invoked.append(check["id"])
                        if check == next_check:
                            return {"status": "passed", "collection": {"status": "complete"}}
                        identity = {**runner.origin_for(source, run_id),
                                    "experimentId": runner.uuid.UUID(int=int(run_id)).hex,
                                    "checkpointAttempt": attempt}
                        capsule = path / "capture"
                        capsule.mkdir()
                        before = mode == "prelaunch"
                        outcome = "preparation_error" if before else "failed"
                        owner.save(capsule / "status.json", {"identity": identity, "outcome": outcome})
                        if mode != "missing":
                            worker = capsule / "worker-cleanup.json"
                            proof = {"identity": identity, "exitCode": 3, "problem": "fixture rejected",
                                     "pidNamespace": "1:2", "networkNamespace": "1:3",
                                     "parentNetworkNamespace": "1:4", "network": {"freshNamespace": True,
                                         "interfaces": ["lo"], "mainRoutes": [], "addresses": ["127.0.0.1/8"]},
                                     "fdsBefore": 4, "fdsAfter": 4, "childCount": int(mode == "contradiction"),
                                     "captureFd": None, "captureFdClosed": False,
                                     "fixtureStartedPid": None, "fixture": None}
                            if not before:
                                owner.save(worker, proof)
                            binding = identity.copy()
                            if mode == "foreign":
                                binding["commit"] = "f" * 40
                            if mode == "other-attempt":
                                binding["checkpointAttempt"] = "f" * 32
                            owner.save(capsule / "owner-cleanup.json", {"identity": binding, "outcome": outcome,
                                       "state": "not_started" if before else "released",
                                       "workerExit": None if before else 3,
                                       "workerRecord": None if before else owner.identity_file(worker)})
                            if mode == "changed":
                                owner.save(worker, {**proof, "fdsAfter": 5})
                        if mode == "cancelled-then-resume" and invoked.count(check["id"]) == 1:
                            outcome = "cancelled"
                        return {"status": outcome, "collection": {"status": "complete"}}

                    def verify(command, **_):
                        self.assertNotIn("--user-namespace", command)
                        self.assertIn("--verify-cleanup", command)
                        target = Path(command[command.index("--verify-cleanup") + 1])
                        expected = json.loads(command[command.index("--identity") + 1])
                        try:
                            owner.verify_cleanup(target, expected, (),
                                                 verify_release=lambda: pcap.verify_release(target, expected))
                        except (OSError, ValueError):
                            return SimpleNamespace(returncode=1)
                        return SimpleNamespace(returncode=0)

                    patches.enter_context(patch.object(runner, "invocation_environment",
                                                      return_value=(baseline, tools, None)))
                    patches.enter_context(patch.object(runner, "source_revision", return_value=baseline))
                    patches.enter_context(patch.object(runner, "checkpoint_owner_gone", return_value=True))
                    patches.enter_context(patch.object(runner.platform, "system", return_value="Linux"))
                    patches.enter_context(patch.object(runner, "scenario_outcome", side_effect=scenario))
                    patches.enter_context(patch.object(runner.subprocess, "run", side_effect=verify))
                    args = ([capture, next_check], {capture["id"], "NEXT"}, output, {})
                    options = {"allow_lab_pcap": True, "checkpoint_inputs": (frozen,)}
                    self.assertEqual(runner.run(*args, **options), 1)
                    checkpoint = runner.read(output / "checkpoint.json")
                    good = mode in ("released", "prelaunch")
                    self.assertEqual(invoked, [capture["id"], "NEXT"] if good else [capture["id"]])
                    self.assertEqual(checkpoint["active"], None if good else capture["id"])
                    if good:
                        self.assertIn(capture["id"], checkpoint["completed"])
                        self.assertEqual(runner.run(*args, **options, resume=True), 1)
                    elif mode == "cancelled-then-resume":
                        self.assertEqual(runner.run(*args, **options, resume=True), 1)
                        self.assertEqual(invoked, [capture["id"], capture["id"], "NEXT"])
                        self.assertEqual(len(runner.read(output / "checkpoint.json")["retained"]), 1)
                    else:
                        with self.assertRaisesRegex(ValueError, "no confirmed cleanup"):
                            runner.run(*args, **options, resume=True)
                    self.assertIsNone(process.poll())
        finally:
            process.stdin.close()
            process.wait(timeout=10)

    def test_linux_checkpoint_freezes_python_venv_base_runtime(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve()
            library = root / "python3.12"
            library.mkdir()
            (library / "fixture.py").write_text("value = 1", encoding="utf-8")
            exe = root / "base-python"
            exe.write_bytes(b"interpreter")
            check = {"id": "TEST", "needs": []}
            base = {"commit": "fixture", "tree": "fixture", "status": ""}
            with patch.object(sys, "platform", "linux"), patch.object(sys, "_base_executable", str(exe)), \
                 patch.object(runner.sysconfig, "get_path", return_value=str(library)):
                identity, current = runner.checkpoint_identity([check], {"TEST"}, base, {"tools": {}}, {}, [], None)
                self.assertTrue(current())
                (library / "fixture.py").write_text("value = 42", encoding="utf-8")
                self.assertFalse(current())
                next_id, current = runner.checkpoint_identity([check], {"TEST"}, base, {"tools": {}}, {}, [], None)
                self.assertNotEqual(identity, next_id)
                exe.write_bytes(b"replaced interpreter")
                self.assertFalse(current())

        for version, inverted in (("3.12", False), ("3.13", True)):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as work, file_aliases() as link:
                root = Path(work).resolve()
                library = root / ("python" + version)
                library.mkdir()
                names = ["_sysconfigdata__linux_x86_64-linux-gnu.py",
                         "_sysconfigdata__x86_64-linux-gnu.py"]
                if inverted:
                    names.reverse()
                first, second = [library / name for name in names]
                second.write_bytes(b"synthetic configuration")
                link(first, second.name)
                modes = (False, True)

                def fingerprints():
                    return [runner.checkpoint_tree(library, metadata=mode, python_runtime=True)
                            for mode in modes]

                before = fingerprints()
                self.assertEqual(before, fingerprints())
                for mode in modes:
                    with self.assertRaisesRegex(ValueError, "must not contain links"):
                        runner.checkpoint_tree(library, metadata=mode)
                first.unlink()
                link(first, "../outside")
                for mode in modes:
                    with self.assertRaisesRegex(ValueError, "leaves its root"):
                        runner.checkpoint_tree(library, metadata=mode, python_runtime=True)
                first.unlink()
                link(first, "absent")
                for mode in modes:
                    with self.assertRaisesRegex(ValueError, "missing"):
                        runner.checkpoint_tree(library, metadata=mode, python_runtime=True)
                first.unlink()
                link(first, first.name)
                for mode in modes:
                    with self.assertRaisesRegex(ValueError, "cyclic"):
                        runner.checkpoint_tree(library, metadata=mode, python_runtime=True)
                first.unlink()
                link(first, second.name)
                if version == "3.13":
                    continue
                multiarch = "x86_64-linux-gnu"
                config = library / f"config-{version}-{multiarch}"
                config.mkdir()
                alias = config / f"libpython{version}.so"
                shared = root / multiarch
                shared.mkdir()
                soname = shared / (alias.name + ".1")
                terminal = shared / (soname.name + ".0")
                terminal.write_bytes(b"shared runtime")
                link(alias, f"../../{multiarch}/{soname.name}")
                link(soname, terminal.name)
                etc = root / "etc"
                hook = etc / library.name / "sitecustomize.py"
                hook.parent.mkdir(parents=True)
                hook.write_bytes(b"system hook")
                site = library / "sitecustomize.py"
                link(site, str(hook))
                resolve, stat_path = Path.resolve, Path.stat
                model = {} if sys.platform == "linux" else {alias: terminal, site: hook}
                original = runner.checkpoint_python_external
                with patch.object(runner.sysconfig, "get_config_var", return_value=multiarch), \
                     patch.object(runner, "checkpoint_python_external",
                                  lambda path, key, *, multiarch: original(path, key, multiarch=multiarch, etc=etc)), \
                     patch.object(Path, "resolve", lambda path, **kw: model.get(path) or resolve(path, **kw)), \
                     patch.object(Path, "stat", lambda path, **kw: stat_path((model.get(path, path) if kw.get("follow_symlinks", True) else path), **kw)):
                    accepted = fingerprints()
                    self.assertEqual(accepted, fingerprints())
                    terminal.write_bytes(b"changed runtime")
                    self.assertTrue(all(left != right for left, right in zip(accepted, fingerprints())))
                    soname.unlink()
                    replacement = terminal.with_name("same-content.so")
                    replacement.write_bytes(terminal.read_bytes())
                    link(soname, replacement.name)
                    for mode in modes:
                        with self.assertRaisesRegex(ValueError, "unexpected Python runtime link destination"):
                            runner.checkpoint_tree(library, metadata=mode, python_runtime=True)
                    soname.unlink()
                    link(soname, terminal.name)
                    saved_runtime = Path(runner.sys.executable)
                    check = {"id": "TEST", "needs": []}
                    base = {"commit": "fixture", "tree": "fixture", "status": ""}
                    if sys.platform == "linux":
                        with patch.object(runner.sysconfig, "get_path", return_value=str(library)), \
                             patch.object(sys, "_base_executable", str(saved_runtime)):
                            opts = ([check], {"TEST"}, base, {"tools": {}}, {}, [], None)
                            identity, current = runner.checkpoint_identity(*opts)
                            self.assertTrue(current())
                            terminal.write_bytes(b"changed again")
                            self.assertFalse(current())
                            changed, _ = runner.checkpoint_identity(*opts)
                            out = root / "run"
                            out.mkdir()
                            runner.save(out / "checkpoint.json", {"identity": identity})
                            runner.save(out / "summary.json", {})
                            with self.assertRaisesRegex(ValueError, "input identity changed"):
                                runner.checkpoint_restore(out, changed, {})

    def test_pcap_reaping_shares_deadline_and_retains_first_observation(self):
        path = runner.ROOT / "scripts/test-lab/review-controls/pcap-owned-lifecycle.py"
        spec = spec_from_file_location("pcap_reaping_control", path)
        probe = module_from_spec(spec)
        spec.loader.exec_module(probe)
        for label, sequence, exited, elapsed, accepted, expected in (
                ("transient", [("Z", 5), ("Z", 5), None], True, 2.9, True, "absent"),
                ("persistent", [("Z", 5)], True, 2.9, False, "same"),
                ("reused", [("S", 6)], True, 0.1, True, "pid-reused"),
                ("other-without-exit", [("S", 6)], False, 3.0, False, "pid-reused"),
                ("contradiction", [("Z", 4)], True, 0.1, False, "contradictory"),
                ("live", [("S", 5)], True, 0.1, False, "same"),
                ("unknown", [PermissionError()], True, 0.1, False, "unknown")):
            with self.subTest(case=label):
                now = 0.0
                state = iter(sequence)
                last = sequence[-1]
                waits = []

                def read(_pid):
                    value = next(state, last)
                    if isinstance(value, Exception):
                        raise value
                    return value

                def sleep(duration):
                    nonlocal now
                    now += duration
                    waits.append(duration)

                def events(budget):
                    nonlocal now
                    self.assertEqual(budget, 3000)
                    now += elapsed
                    return [(12, 1)] if exited else []

                poll = Mock()
                poll.poll.side_effect = events
                with patch.object(probe.select, "POLLIN", 1, create=True):
                    row, = probe.final_processes({42: (12, 5)}, clock=lambda: now, sleep=sleep,
                                                  read_state=read, poller=lambda: poll)
                self.assertEqual(row["reaped"], accepted)
                self.assertEqual(row["observations"][-1]["identity"], expected)
                self.assertLessEqual(elapsed + sum(waits), 3.0)
                if label == "transient":
                    self.assertEqual([x["state"] for x in row["observations"]], ["Z", "Z", None])
                if label not in {"transient", "persistent"}:
                    self.assertEqual(waits, [])

    def test_home_launcher_mandatory_statuses_each_block_qualification(self):
        script = runner.ROOT / "scripts/test-lab/home-qualification-gate.sh"
        shell = shutil.which("sh")
        environment = os.environ.copy()
        if sys.platform == "win32" and (git := shutil.which("git")):
            # Git for Windows' bin/sh.exe launcher resets PATH on a nested exec.
            # Use its actual POSIX shell and expose the bundled utilities explicitly.
            bundled = Path(git).parent.parent / "usr/bin/sh.exe"
            if bundled.is_file():
                shell = str(bundled)
                environment["PATH"] = str(bundled.parent) + os.pathsep + environment.get("PATH", "")
        self.assertIsNotNone(shell, "a local POSIX shell is needed to exercise the qualification gate")
        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve()
            bin_dir = root / "bin"
            bin_dir.mkdir()
            cat = bin_dir / "cat"
            cat.write_bytes(b"#!/bin/sh\nprintf '0\\n'\nprintf 'simulated cat read failure\\n' >&2\nexit 1\n")
            cat.chmod(0o700)
            statuses = [root / name for name in ("resources", "lifecycle", "transports", "preflight")]
            prefix = [shell, str(script), *map(str, statuses), "--", shell, "-c", "printf START"]
            cases = [("pass", None), *((kind, status) for kind in ("status", "missing", "link")
                                       for status in statuses), ("read-error", None)]
            with file_aliases() as link:
                for kind, failed in cases:
                    with self.subTest(case=kind, status=failed):
                        for path in statuses:
                            path.unlink(missing_ok=True)
                            path.write_bytes(b"1\n" if kind == "status" and path == failed else b"0\n")
                        if kind in {"missing", "link"}:
                            failed.unlink()
                        command = prefix
                        if kind == "link":
                            if sys.platform != "linux":
                                # A POSIX test inside Git Bash observes the real MSYS symlink.
                                command = [shell, "-c", 'MSYS=winsymlinks:native ln -s "$1" "$2" || exit 77; shift 2; exec "$@"',
                                           "_", str(statuses[statuses.index(failed) - 1]), str(failed), *prefix]
                            else:
                                link(failed, statuses[statuses.index(failed) - 1].name)
                        if kind == "read-error":
                            command = [shell, "-c", 'PATH="./bin:$PATH"; export PATH; exec "$@"', "_", *prefix]
                        result = subprocess.run(command, cwd=root, env=environment, capture_output=True, timeout=10)
                        if kind == "read-error":
                            self.assertIn(b"simulated cat read failure", result.stderr)
                        if result.returncode == 77 and kind == "link" and sys.platform != "linux":
                            self.assertFalse(failed.exists())
                            continue
                        self.assertEqual((result.returncode, result.stdout),
                                         (0, b"START") if kind == "pass" else (1, b""))

    def test_platform_kotlin_cache_uses_exact_frozen_source_and_checkpoint(self):
        spec = spec_from_file_location("shared_kotlin", runner.ROOT / "scripts/domain-jvm/run.py")
        kotlin = module_from_spec(spec)
        spec.loader.exec_module(kotlin)
        import hashlib
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            ro, work = root / "read-only", root / "working"
            jdk = root / "jdk"
            jdk.mkdir()
            environment = {"GRADLE_RO_DEP_CACHE": str(ro), "GRADLE_USER_HOME": str(work),
                           "JAVA_HOME": str(jdk), "PATH": ""}
            cache = kotlin.compiler_cache(frozen=True, environment=environment)
            group, artifact, version = item = kotlin.COMPILER_JARS[0]
            contents = b"synthetic compiler JAR, lookup only"
            area = cache / group / artifact / version
            jar = area / hashlib.sha1(contents).hexdigest() / f"{artifact}-{version}.jar"
            jar.parent.mkdir(parents=True)
            jar.write_bytes(contents)
            self.assertEqual(kotlin.cached_jar(cache, item), jar)
            self.assertEqual(kotlin.compiler_cache(environment=environment), cache)
            self.assertEqual(kotlin.compiler_cache(work, environment=environment), work / "caches/modules-2/files-2.1")
            with self.assertRaisesRegex(ValueError, "GRADLE_RO_DEP_CACHE"):
                kotlin.compiler_cache(frozen=True, environment={"GRADLE_USER_HOME": str(work)})
            with self.assertRaisesRegex(ValueError, "found 0"):
                kotlin.cached_jar(cache, (group, artifact, "other"))
            baseline = {key: BASELINE[key] for key in ("commit", "tree", "status")}
            check = next(check for check in CATALOG if check["id"] == "CHECK-1C-PLATFORM")
            _, current = runner.checkpoint_identity([check], {check["id"]}, baseline, {"tools": {}},
                                                    environment, (), None)
            self.assertTrue(current())
            copy = area / ("0" * 40) / jar.name
            copy.parent.mkdir()
            copy.write_bytes(b"conflict")
            with self.assertRaisesRegex(ValueError, "found 2"):
                kotlin.cached_jar(cache, item)
            self.assertFalse(current())
            copy.unlink()
            jar.write_bytes(b"substituted")
            with self.assertRaisesRegex(ValueError, "bytes differ"):
                kotlin.cached_jar(cache, item)

    def test_checkpoint_linux_confirms_native_link_resolvability(self):
        with tempfile.TemporaryDirectory() as temporary, file_aliases() as alias:
            root = Path(temporary).resolve()
            (root / "final").write_bytes(b"terminal")
            for number in range(41):
                alias(root / f"link{number}", "final" if number == 0 else f"link{number - 1}")
            if sys.platform == "linux":
                for metadata in (False, True):
                    with self.assertRaises((OSError, ValueError)):
                        runner.checkpoint_tree(root, metadata=metadata, toolchain_links=True)
            else:
                stat_path = Path.stat
                def kernel_stat(path, *args, **kwargs):
                    if path == root / "link40":
                        raise OSError("modeled Linux link limit")
                    if path.name.startswith("link"):
                        return stat_path(root / "final", *args, **kwargs)
                    return stat_path(path, *args, **kwargs)
                resolve = Path.resolve
                def kernel_resolve(path, *args, **kwargs):
                    return root / "final" if path.name.startswith("link") else resolve(path, *args, **kwargs)
                with patch.object(sys, "platform", "linux"), patch.object(Path, "stat", kernel_stat), \
                     patch.object(Path, "resolve", kernel_resolve):
                    for metadata in (False, True):
                        with self.assertRaisesRegex(OSError, "modeled Linux link limit"):
                            runner.checkpoint_tree(root, metadata=metadata, toolchain_links=True)

    def test_doctor_separates_technical_pcap_readiness_from_explicit_permission(self):
        check = next(check for check in CATALOG if check["kind"] == "pcap")
        tools = {name: {"present": True, "ready": True} for name in check["needs"]}
        row = runner.doctor_check(check, {"os": "Linux", "tools": tools}, BASELINE, None)
        self.assertTrue(row["technicalReady"])
        self.assertTrue(row["permissionRequired"])
        self.assertFalse(row["permissionGranted"])
        self.assertFalse(row["scenarioReady"])
        self.assertEqual(row["status"], "authorization_required")
        self.assertEqual(row["execution"]["status"], "not_started")
        tools["unshare"] = {"present": False, "ready": False}
        row = runner.doctor_check(check, {"os": "Linux", "tools": tools}, BASELINE, None)
        self.assertFalse(row["technicalReady"])
        self.assertEqual(row["technicalStatus"], "unavailable")

    def test_snapshot_mutation_invalidates_completed_scenario_and_stops_later_checks(self):
        second = {**CHECK, "id": "SECOND"}
        source = Mock()
        source.identity = {**BASELINE, "sourceArchiveSha256": "5" * 64, "sourceManifestSha256": "6" * 64}
        source.revision.side_effect = [source.identity, source.identity, ValueError("changed"), ValueError("changed")]
        environment = {**ENVIRONMENT, "tools": {**ENVIRONMENT["tools"], "hev": {"ready": False}}}
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            runner, "inventory", return_value=environment
        ), patch.object(runner, "scenario_outcome", return_value={"status": "passed"}) as run_check:
            output = Path(tmp) / "run"
            self.assertEqual(runner.run([CHECK, second], {CHECK["id"], "SECOND"}, output, {}, source=source), 1)
            run_check.assert_called_once()
            result = runner.read(output / "summary.json")
            self.assertEqual(result["counts"], {"collection_error": 1, "not_started": 1})
            self.assertFalse(result["success"])

    def test_build_replay_rejects_other_snapshot_even_for_same_commit_and_tree(self):
        snapshot = {**BASELINE, "sourceArchiveSha256": "5" * 64, "sourceManifestSha256": "6" * 64}
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "build"
            output.mkdir()
            runner.save(output / "result.json", {})
            runner.save(output.parent / "summary.json", {"revision": snapshot})
            mismatched = Mock(identity={**snapshot, "sourceManifestSha256": "7" * 64})
            for other in (None, mismatched):
                with self.assertRaisesRegex(ValueError, "matching authenticated source"):
                    runner.verify_build_evidence(output, other)

    def test_snapshot_native_failure_leaves_independent_scenario_runnable(self):
        dependent = {**CHECK, "id": "NATIVE", "needs": ["python", "hev"]}
        source = Mock()
        source.identity = {**BASELINE, "sourceArchiveSha256": "5" * 64, "sourceManifestSha256": "6" * 64}
        source.revision.return_value = source.identity
        inventory = {**ENVIRONMENT, "tools": {**ENVIRONMENT["tools"], "hev": {"ready": True, "present": True}}}
        with tempfile.TemporaryDirectory() as tmp, patch.object(runner, "inventory", return_value=inventory), patch.object(
            runner, "check_snapshot_hev", side_effect=[True, False]
        ), patch.object(runner, "scenario_outcome", return_value={"status": "passed"}) as run_check:
            output = Path(tmp) / "run"
            self.assertEqual(runner.run([dependent, CHECK], {"NATIVE", CHECK["id"]}, output, {}, source=source), 1)
            result = runner.read(output / "summary.json")
            self.assertEqual(result["counts"], {"passed": 1, "preparation_error": 1})
            self.assertEqual(run_check.call_args.args[0], CHECK)

    def test_snapshot_host_reports_real_git_check_as_unavailable_and_inapplicable(self):
        self.enterContext(patch.object(runner.platform, "system", return_value="Windows"))
        check = next(check for check in CATALOG if check["id"] == "CHECK-PRIVACY-WORKTREE")
        source = Mock()
        source.identity = {**BASELINE, "sourceArchiveSha256": "5" * 64, "sourceManifestSha256": "6" * 64}
        source.revision.return_value = source.identity
        inventory = {**ENVIRONMENT, "tools": {**ENVIRONMENT["tools"], "hev": {"ready": False}}}
        with tempfile.TemporaryDirectory() as tmp, patch.object(runner, "inventory", return_value=inventory), patch.object(
            runner, "scenario_outcome", return_value={"status": "passed"}
        ) as run_check:
            folder = Path(tmp)
            checks = [check, CHECK]
            selected = {item["id"] for item in checks}
            self.assertEqual(runner.run(checks, selected, folder / "host", {}, profile="host", source=source), 0)
            results = runner.read(folder / "host/summary.json")["checks"]
            self.assertEqual(results[0]["status"], "unavailable")
            self.assertFalse(results[0]["applicable"])
            self.assertEqual(run_check.call_args.args[0], CHECK)
            self.assertEqual(runner.run([check], {check["id"]}, folder / "explicit", {}, source=source), 1)
            tech = runner.doctor_check(check, inventory, source.identity, None)
            self.assertFalse(tech["applicable"])
            self.assertFalse(tech["technicalReady"])

    def test_git_privacy_selector_still_launches_real_worktree_gate(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(runner, "run", return_value=0) as run:
            destination = str(Path(tmp) / "result")
            with patch.object(sys, "argv", ["test_runner.py", "--only", "CHECK-PRIVACY", "--output", destination]):
                self.assertEqual(runner.main(), 0)
            self.assertEqual(run.call_args.args[1], {"CHECK-PRIVACY", "CHECK-PRIVACY-WORKTREE"})
