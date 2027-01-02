from pathlib import Path
import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest


SCRIPTS = Path(__file__).resolve().parent
FILES = ("gradle-ci-method-evidence.py", "run-gradle-ci.sh", "ci-progress.sh", "stage1b_method_events.py",
         "stage1b_junit.py", "stage1b-jvm-expected.json", "stage1b-method-events.json", "app-jvm-expected.json")
METHOD = "org.adaptivedpi.android.ui.PhoneLanguagePolicyTest#supportedPrimaryKeepsItsRegionAndFollowsChanges"

WORKER = r'''
import json
import os
from pathlib import Path
mode = os.environ["CONTROL"]
path = Path(os.environ["ADPI_JVM_METHOD_EVENTS_DIR"])
instance = "00000000-0000-4000-8000-000000000001"
identity = {
    "schemaVersion": 1, "experimentId": os.environ["ADPI_JVM_EXPERIMENT_ID"],
    "module": "app", "task": ":app:testDebugUnitTest",
    "methodId": os.environ["CONTROL_METHOD"], "instanceId": instance,
    "at": "2027-01-01T10:00:00Z",
}
operation = "locale-de-at-fr-fr"
def event(seq, op_seq, operation, phase, **fields):
    return dict(identity, sequence=seq, operationSequence=op_seq, operation=operation, phase=phase, **fields)
rows = [event(1, 1, "method", "start"), event(2, 2, operation, "start", expected={"matches": True})]
if mode != "killed":
    terminal = {}
    if mode in ("assertion", "cleanup-failure"):
        terminal.update(observed={"matches": False}, assertion="check-passed", failureType="assertion")
    elif mode == "runtime":
        terminal.update(failureType="other")
    else:
        terminal.update(observed={"matches": True})
    phase = "passed" if mode == "pass" else "failed"
    rows.extend([event(3, 2, operation, phase, elapsedMs=5, **terminal), event(4, 1, "method", phase, elapsedMs=12)])
out = path / "app"
out.mkdir()
(out / f"{instance}.jsonl").write_bytes(("".join(json.dumps(row) + "\n" for row in rows) +
    ('{"private-fragment":' if mode == "killed" else "")).encode())
'''

GRADLE = r'''#!/usr/bin/env bash
set -eu
if [[ "$ADPI_GRADLE_CI_INVOCATION" == lint-apk ]]; then
    [[ -z "$(printenv ADPI_JVM_METHOD_EVENTS_DIR || true)" && -z "$(printenv ADPI_JVM_EXPERIMENT_ID || true)" ]]
    exit 0
fi
"$CONTROL_PYTHON" -B worker.py
if [[ "$CONTROL" == killed ]]; then
    kill -KILL "$PPID"
    exit 137
elif [[ "$CONTROL" != pass ]]; then
    printf 'unit-tests:test-app\n' > "$ADPI_GRADLE_CI_RECEIPT"
    exit 1
fi
'''


class OrdinaryGradleMethodEvidenceTest(unittest.TestCase):
    def execute(self, mode):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            scripts = root / ".github/scripts"
            scripts.mkdir(parents=True)
            for name in FILES:
                (scripts / name).write_text((SCRIPTS / name).read_text(encoding="utf-8"),
                                            encoding="utf-8", newline="\n")
            runner = root / "runner"
            runner.mkdir()
            env = dict(os.environ, GITHUB_ACTIONS="true", GITHUB_RUN_ID="11", GITHUB_RUN_ATTEMPT="1",
                       GITHUB_JOB="android", GITHUB_SHA="a" * 40, RUNNER_TEMP=runner.as_posix(),
                       GITHUB_OUTPUT="outputs", GITHUB_STEP_SUMMARY="summary.md", CONTROL=mode,
                       CONTROL_METHOD=METHOD, CONTROL_PYTHON=Path(sys.executable).as_posix())
            self.command(root, env, "prepare")
            outputs = dict(line.split("=", 1) for line in (root / "outputs").read_text().splitlines())
            env.update(ADPI_CI_JVM_ATTEMPT_NAME=outputs["attempt_name"],
                       ADPI_CI_JVM_EXPERIMENT=outputs["experiment_id"])
            (root / "worker.py").write_text(WORKER, encoding="utf-8")
            self.executable(root / "gradlew", GRADLE)
            self.executable(root / "bin/git", "#!/usr/bin/env bash\nprintf '%s\\n' \"$GITHUB_SHA\"\n")
            self.executable(root / "bin/rm",
                            '#!/usr/bin/env bash\nif [[ "$CONTROL" == cleanup-failure ]]; then exit 1; fi\n'
                            'exec /usr/bin/rm "$@"\n')
            wrapper = subprocess.run(
                ["bash", "--noprofile", "--norc", "-c",
                 'export PATH="$PWD/bin:$PATH"; exec bash .github/scripts/run-gradle-ci.sh'],
                cwd=root, env=env, encoding="utf-8", capture_output=True, timeout=30)
            outcome = "success" if wrapper.returncode == 0 else "cancelled" if mode == "killed" else "failure"
            env["ADPI_CI_GRADLE_STEP_OUTCOME"] = outcome
            self.command(root, env, "collect")
            outputs = dict(line.split("=", 1) for line in (root / "outputs").read_text().splitlines())
            projection = Path(outputs["projection_path"])
            self.assertEqual("method-diagnosis.json", projection.name)
            raw = projection.read_text(encoding="utf-8")
            self.assertNotIn("private-fragment", raw)
            self.assertNotIn("method-events/app", raw)
            report = json.loads(raw)
            self.assertEqual("junit-xml", report["oracle"])
            self.assertEqual(outcome, report["workflowStepOutcome"])
            self.assertEqual(0, report["methodEvidence"]["modules"]["app"]["rejected"])
            return wrapper, report

    def command(self, root, env, mode):
        subprocess.run([sys.executable, "-B", ".github/scripts/gradle-ci-method-evidence.py", mode],
                       cwd=root, env=env, check=True, timeout=20)

    @staticmethod
    def executable(path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        path.chmod(0o700)

    @staticmethod
    def instance(report):
        return report["methodEvidence"]["modules"]["app"]["methods"][0]

    @staticmethod
    def timeline(*records):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "phases.tsv"
            path.write_bytes(("\n".join("\t".join(record) for record in records) + "\n").encode("ascii"))
            read_timeline = runpy.run_path(str(SCRIPTS / "gradle-ci-method-evidence.py"))["read_timeline"]
            return read_timeline(path)

    def test_backdated_phase_records_stop_at_the_last_confirmed_event(self):
        start = ("unit-tests", "start", "2027-01-01T10:00:02Z", "-", "-", "-")
        failure = ("unit-tests", "first-failure", "2027-01-01T10:00:03Z", "-", "1", "test-app")
        early_success = ("unit-tests", "terminal", "2027-01-01T10:00:00Z", "0", "exit-0", "-")
        early_failure = ("unit-tests", "first-failure", "2027-01-01T10:00:01Z", "-", "1", "test-app")
        early_matching_exit = ("unit-tests", "terminal", "2027-01-01T10:00:02Z", "0", "exit-1", "-")
        for records, failure_seen in (((start, early_failure, early_success), False),
                                      ((start, failure, early_matching_exit), True)):
            with self.subTest(records=records):
                timeline = self.timeline(*records)
                self.assertEqual(failure_seen, timeline["firstFailure"] is not None)
                self.assertIsNone(timeline["stages"][0]["terminalAt"])
                self.assertIsNone(timeline["stages"][0]["elapsedSeconds"])
                self.assertTrue(timeline["traceIncomplete"])

    def test_gradle_terminal_agrees_with_its_primary_record(self):
        stamp = "2027-01-01T10:00:00Z"
        start = ("unit-tests", "start", stamp, "-", "-", "-")
        failure = ("unit-tests", "first-failure", stamp, "-", "1", "test-app")
        for first, result in (((failure,), "exit-0"), ((failure,), "exit-2"), ((), "exit-1")):
            with self.subTest(first=first, result=result):
                terminal = ("unit-tests", "terminal", stamp, "0", result, "-")
                cleanup = ("cleanup", "start", stamp, "-", "-", "-")
                timeline = self.timeline(start, *first, terminal, cleanup)
                self.assertEqual(bool(first), timeline["firstFailure"] is not None)
                self.assertEqual(["unit-tests"], [stage["phase"] for stage in timeline["stages"]])
                self.assertEqual("unknown", timeline["stages"][0]["outcome"])
                self.assertTrue(timeline["traceIncomplete"])

    def test_clean_prefix_preserves_failure_without_a_terminal(self):
        stamp = "2027-01-01T10:00:00Z"
        start = ("unit-tests", "start", stamp, "-", "-", "-")
        failure = ("unit-tests", "first-failure", stamp, "-", "1", "test-app")
        timeline = self.timeline(start, failure)
        self.assertEqual({"phase": "unit-tests", "at": stamp, "exitCode": 1, "taskAttribution": "test-app"},
                         timeline["firstFailure"])
        self.assertFalse(timeline["traceIncomplete"])
        self.assertIsNone(timeline["stages"][0]["terminalAt"])

    def test_equal_timestamps_allow_lint_failure_and_secondary_cleanup(self):
        stamp = "2027-01-01T10:00:00Z"
        records = (
            ("unit-tests", "start", stamp, "-", "-", "-"),
            ("unit-tests", "terminal", stamp, "0", "exit-0", "-"),
            ("lint-apk", "start", stamp, "-", "-", "-"),
            ("lint-apk", "first-failure", stamp, "-", "2", "unknown"),
            ("lint-apk", "terminal", stamp, "0", "exit-2", "-"),
            ("cleanup", "start", stamp, "-", "-", "-"),
            ("cleanup", "terminal", stamp, "0", "secondary-failure", "-"),
        )
        timeline = self.timeline(*records)
        self.assertFalse(timeline["traceIncomplete"])
        self.assertEqual({"phase": "lint-apk", "at": stamp, "exitCode": 2, "taskAttribution": "unknown"},
                         timeline["firstFailure"])
        self.assertEqual(["exit-0", "exit-2", "secondary-failure"], [stage["outcome"] for stage in timeline["stages"]])

    def test_failure_attribution_cannot_exceed_its_phase_and_exit(self):
        stamp = "2027-01-01T10:00:00Z"
        start = ("unit-tests", "start", stamp, "-", "-", "-")
        for code, attribution in (("2", "test-app"), ("1", "lint-debug")):
            with self.subTest(code=code, attribution=attribution):
                timeline = self.timeline(start, ("unit-tests", "first-failure", stamp, "-", code, attribution))
                self.assertIsNone(timeline["firstFailure"])
                self.assertTrue(timeline["traceIncomplete"])

    def test_equal_failed_exit_preserves_distinct_operation_outcomes(self):
        for mode, failure, observed in (("runtime", "other", None), ("assertion", "assertion", {"matches": False})):
            with self.subTest(mode=mode):
                result, report = self.execute(mode)
                self.assertEqual(1, result.returncode)
                self.assertEqual(1, result.stderr.count("::error title=GradleBuild::stage=test-app"))
                timeline = report["gradleTimeline"]
                self.assertEqual("test-app", timeline["firstFailure"]["taskAttribution"])
                self.assertEqual(["exit-1", "done"], [stage["outcome"] for stage in timeline["stages"]])
                event = self.instance(report)
                self.assertEqual(2, event["firstObservedFailure"])
                self.assertEqual({"matches": True}, event["operations"][1]["expected"])
                self.assertEqual(observed, event["operations"][1]["observed"])
                self.assertEqual(failure, event["operations"][1]["failureType"])

    def test_cleanup_failure_stays_secondary(self):
        result, report = self.execute("cleanup-failure")
        self.assertEqual(1, result.returncode)
        timeline = report["gradleTimeline"]
        self.assertEqual("test-app", timeline["firstFailure"]["taskAttribution"])
        self.assertEqual(["exit-1", "secondary-failure"], [stage["outcome"] for stage in timeline["stages"]])
        self.assertEqual(2, self.instance(report)["firstObservedFailure"])

    def test_process_loss_keeps_open_operation_without_inventing_terminal(self):
        result, report = self.execute("killed")
        self.assertNotEqual(0, result.returncode)
        stages = report["gradleTimeline"]["stages"]
        self.assertEqual(["unit-tests"], [stage["phase"] for stage in stages])
        self.assertIsNone(stages[0]["terminalAt"])
        self.assertIsNone(report["gradleTimeline"]["firstFailure"])
        event = self.instance(report)
        self.assertTrue(event["incompleteTail"])
        self.assertEqual([1, 2], event["openOperations"])
        self.assertIsNone(event["operations"][1]["elapsedMs"])

    def test_success_and_cleanup_keep_the_original_two_calls(self):
        result, report = self.execute("pass")
        self.assertEqual(0, result.returncode)
        self.assertNotIn("::error title=GradleBuild", result.stderr)
        timeline = report["gradleTimeline"]
        self.assertEqual(["unit-tests", "lint-apk", "cleanup"], [stage["phase"] for stage in timeline["stages"]])
        self.assertEqual(["exit-0", "exit-0", "done"], [stage["outcome"] for stage in timeline["stages"]])
        self.assertIsNone(timeline["firstFailure"])
        self.assertEqual({"matches": True}, self.instance(report)["operations"][1]["observed"])


if __name__ == "__main__":
    unittest.main()
