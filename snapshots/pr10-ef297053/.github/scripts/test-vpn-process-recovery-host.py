"""Проверяет управляющий bash-сценарий с управляемым ADB и протоколы валидатора."""

import importlib.util
import io
from itertools import product
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree as ET


DIRECTORY = Path(__file__).resolve().parent
ROOT = DIRECTORY.parents[1]
def validator(name, file):
    spec = importlib.util.spec_from_file_location(name, DIRECTORY / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


results = validator("results", "verify-extended-transport-results.py")
baseline = validator("baseline", "verify-android-test-results.py")
SESSION = "43089bcb-d98d-4c4a-a39b-c3d86c36c4c2"
OLD_RUN = "a7056073-fb69-4875-8bf6-7436dd6d1d9d"
SUITE = "org.adaptivedpi.android.DiagnosticsInstrumentedTest"
RECOVERY_TEST = "anAbortedVpnProcessIsReportedAfterTheNextLaunch"
PID = "8812"


def ready(run, pid=PID, session=SESSION, envelope=None):
    return f"I/VpnRecoveryTest({envelope or pid:>5}): READY {run} {pid} {session}"


def protocol(suite, tests):
    return package_protocol([(suite, test) for test in sorted(tests)])


def package_protocol(cases):
    lines = []
    for index, (suite, test) in enumerate(cases, 1):
        for status in (1, 0):
            fields = {"id": "AndroidJUnitRunner", "numtests": len(cases), "current": index, "class": suite, "test": test}
            lines.extend(f"INSTRUMENTATION_STATUS: {key}={value}" for key, value in fields.items())
            lines.append(f"INSTRUMENTATION_STATUS_CODE: {status}")
    unit = "test" if len(cases) == 1 else "tests"
    lines.extend(["INSTRUMENTATION_RESULT: stream=", "Time: 0.1", f"OK ({len(cases)} {unit})", "INSTRUMENTATION_CODE: -1"])
    return "\n".join(lines) + "\n"


def fake_adb(arguments):
    serial_flag, serial, *args = arguments
    assert (serial_flag, serial) == ("-s", "emulator-5554")
    work = Path(os.environ["RECOVERY_TEST_STATE"])
    behavior = os.environ["RECOVERY_TEST_BEHAVIOR"]
    current = work / "current"
    process = work / "process"
    signal = work / "signal"
    log = work / "adb.log"
    previous = work / "previous-ready"
    with log.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(args) + "\n")
    if args[:2] == ["shell", "getprop"]:
        print("0" if behavior == "not-avd" else "1")
    elif args[:4] == ["shell", "ip", "-o", "address"]:
        if process.exists() and process.read_text() == "setup":
            print("tun0 inet 192.0.2.1/32")
    elif args[0] == "logcat":
        print(ready(OLD_RUN, pid="1010"))
        if previous.exists():
            print(previous.read_text(), end="")
        if current.exists() and behavior not in {"no-ready", "early-exit"}:
            record = ready(current.read_text(), session="invalid" if behavior == "invalid-session" else SESSION)
            print(record)
            if behavior == "duplicate":
                print(record)
    elif args[:3] == ["shell", "am", "instrument"]:
        method = args[args.index("class") + 1]
        token = args[args.index("recoveryRunId") + 1] if "recoveryRunId" in args else ""
        if method.endswith("#armsVpnForExternalProcessDeath"):
            assert str(uuid.UUID(token)) == token
            signal.unlink(missing_ok=True)
            process.write_text("setup")
            current.write_text(token)
            if behavior == "early-exit":
                return 4
            if behavior == "terminal-early":
                print("INSTRUMENTATION_CODE: 0", flush=True)
            while process.exists() and not signal.exists():
                time.sleep(0.02)
            return 1  # Прерванная инструментализация ожидаема после SIGKILL.
        assert method == f"{SUITE}#{RECOVERY_TEST}"
        assert token == current.read_text()
        assert args[args.index("recoveredVpnSession") + 1] == SESSION
        assert args[args.index("oldVpnPid") + 1] == PID
        assert signal.exists()
        process.write_text("recovery")
        if behavior == "after-kill":
            print("INSTRUMENTATION_ABORTED: Process crashed.")
        elif behavior == "recovery-timeout":
            return 124
        else:
            print(protocol(SUITE, {RECOVERY_TEST}), end="")
    elif args[:3] == ["shell", "am", "force-stop"]:
        if behavior == "cleanup-error":
            return 4
        if current.exists():
            with previous.open("a", encoding="utf-8") as stream:
                stream.write(ready(current.read_text()) + "\n")
        process.unlink(missing_ok=True)
        current.unlink(missing_ok=True)
    elif args[0] == "shell" and args[1].startswith("pidof "):
        if process.exists():
            print("9876" if behavior == "wrong-pid" else PID)
    elif args[:2] == ["shell", "run-as"] and args[3] == "cat":
        if behavior == "marker-io-error":
            return 4
        print("2\t" + (OLD_RUN if behavior == "wrong-marker" else SESSION) + "\t...")
    elif args[:2] == ["shell", "run-as"] and args[3:] == ["kill", "-KILL", PID]:
        signal.touch()
        process.unlink(missing_ok=True)
    else:
        raise AssertionError(args)
    return 0


class AndroidRunnerHostTest(unittest.TestCase):
    def test_d01_reports_early_handoff_validation_failure(self):
        bash = os.environ.get("RECOVERY_TEST_BASH") or shutil.which("bash") or "bash"
        workflow = (ROOT / ".github/workflows/android-build.yml").read_text(encoding="utf-8")
        step = workflow.split("        id: d01_stop_start\n", 1)[1].split("\n      - name:", 1)[0]
        commands = step.split("        run: |\n", 1)[1]
        fixtures = (
            'git() {\n'
            '  case "$2" in\n'
            '    HEAD)\n'
            '      if [[ "$MOCK_CASE" == missing-head ]]; then return 42; fi\n'
            '      if [[ "$MOCK_CASE" == wrong-head ]]; then printf "%s\\n" "$MOCK_TREE";\n'
            '      else printf "%s\\n" "$GITHUB_SHA"; fi\n'
            '      ;;\n'
            '    HEAD^{tree})\n'
            '      if [[ "$MOCK_CASE" == missing-tree ]]; then return 42; fi\n'
            '      printf "%s\\n" "$MOCK_TREE"\n'
            '      if [[ "$MOCK_CASE" == failed-tree-with-output ]]; then return 42; fi\n'
            '      ;;\n'
            '    *) return 99;;\n'
            '  esac\n'
            '}\n'
            'sha256sum() {\n'
            '  if [[ "$MOCK_CASE" == late-pair-unreadable && -f ran_d01 ]]; then return 37; fi\n'
            '  if [[ "$MOCK_CASE" == late-pair && -f ran_d01 ]]; then printf "other-pair\\n"; '
            'else printf "same-pair\\n"; fi\n'
            '}\n'
            'bash() {\n'
            '  if [[ "$1" == .github/scripts/check-d01-runner-idle.sh ]]; then\n'
            '    if [[ "$MOCK_CASE" == idle ]]; then printf "listeners\\n"; return 1; fi\n'
            '    printf "adb-absent\\n"; return 0\n'
            '  fi\n'
            '  [[ "$2" == --d01 ]] || return 99\n'
            '  : > ran_d01\n'
            '  ci_progress d01-runner start instrumentation 75\n'
            '  if [[ "$MOCK_CASE" == d01 ]]; then return 7; fi\n'
            '  if [[ "$MOCK_CASE" == missing-result ]]; then return 0; fi\n'
            '  printf \'{"d01StopStart":"pass"}\\n\'\n'
            '}\n'
        )
        for actions, (mode, status, marker, ran) in product(("false", "true"), (
            ("success", 0, None, True),
            ("missing-head", 1, "gate=handoff stage=head-check", False),
            ("wrong-head", 1, "gate=handoff stage=head-check", False),
            ("checkout-mismatch", 1, "gate=handoff stage=receipt-mismatch", False),
            ("tree-mismatch", 1, "gate=handoff stage=receipt-mismatch", False),
            ("missing-tree", 1, "gate=handoff stage=unavailable", False),
            ("failed-tree-with-output", 1, "gate=handoff stage=unavailable", False),
            ("invalid-tree", 1, "gate=handoff stage=unavailable", False),
            ("missing-checkout", 2, "gate=handoff stage=unavailable", False),
            ("early-pair", 1, "gate=handoff stage=unavailable", False),
            ("teardown", 1, "gate=handoff stage=receipt-mismatch", False),
            ("idle", 1, "gate=idle stage=listeners", False),
            ("d01", 1, "Точный Android Stop → Start не подтверждён.", True),
            ("missing-result", 1, "Точный Android Stop → Start не подтверждён.", True),
            ("late-pair", 1, "gate=handoff stage=late-apk-pair", True),
            ("late-pair-unreadable", 37, "gate=handoff stage=late-apk-pair", True),
        )):
            with self.subTest(mode=mode, actions=actions), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                helper = root / ".github/scripts/ci-progress.sh"
                helper.parent.mkdir(parents=True)
                shutil.copyfile(DIRECTORY / helper.name, helper)
                handoff = root / "handoff"
                handoff.mkdir()
                sha, tree = "a" * 40, "b" * 40
                current_tree = {"tree-mismatch": "d" * 40, "invalid-tree": "invalid"}.get(mode, tree)
                if mode != "missing-checkout":
                    commit = "c" * 40 if mode == "checkout-mismatch" else sha
                    (handoff / "checkout").write_bytes(f"{commit}\n{tree}\n123\n1\n".encode("ascii"))
                pair = "other-pair" if mode == "early-pair" else "same-pair"
                (handoff / "apks.sha256").write_bytes(f"{pair}\n".encode("ascii"))
                extended_exit = 1 if mode == "teardown" else 0
                (handoff / "extended-teardown").write_bytes(
                    f"serial=emulator-5556\nemulatorPid=none\nfixturePid=none\n"
                    f"extendedExit={extended_exit}\nadb=adb-absent\n".encode("ascii")
                )
                env = {
                    **os.environ, "GITHUB_ACTIONS": actions, "GITHUB_SHA": sha,
                    "MOCK_TREE": current_tree, "GITHUB_RUN_ID": "123", "GITHUB_JOB": "review",
                    "GITHUB_RUN_ATTEMPT": "1", "RUNNER_TEMP": ".", "MOCK_CASE": mode, "D01_HANDOFF": "./handoff",
                    "EXTENDED_OUTCOME": "success",
                }
                env.pop("BASH_ENV", None)
                process = subprocess.run(
                    [bash, "--noprofile", "--norc"], input=(fixtures + commands).encode("utf-8"),
                    cwd=root, env=env, capture_output=True, timeout=10, check=False,
                )
                self.assertEqual(status, process.returncode, process.stderr)
                output = process.stdout.decode("utf-8").splitlines()
                expected = [f"::error title=D01::{marker}"] if marker else []
                self.assertEqual(expected, [line for line in output if line.startswith("::error title=D01::")])
                self.assertEqual(ran, (root / "ran_d01").exists())
                self.assertEqual(status == 0, any(line.startswith("D01 PASS ") for line in output))
                events = process.stderr.decode("ascii").splitlines()
                progress = [line for line in events if line.startswith("CI_PROGRESS ")]
                notice_prefix = "::notice title=CIProgress::"
                notices = [line.removeprefix(notice_prefix) for line in events if line.startswith(notice_prefix)]
                self.assertEqual(ran, any("area=d01-runner event=start stage=instrumentation" in line for line in progress))
                failure_stage = {
                    "idle": "idle", "d01": "stop-start", "missing-result": "result",
                    "late-pair": "late-pair", "late-pair-unreadable": "late-pair",
                }.get(mode, "handoff")
                failures = [line.split()[3] for line in progress if "area=d01 event=failure" in line]
                self.assertEqual([f"stage={failure_stage}"] if status else [], failures)
                self.assertEqual(1, sum("area=d01 event=finish-" in line for line in progress))
                # Actions mirrors selected progress records. That delivery is a separate assertion.
                for event in ("failure", "finish-pass", "finish-fail"):
                    prefix = f"CI_PROGRESS area=d01 event={event} "
                    expected = [line for line in progress if line.startswith(prefix)]
                    observed = [line for line in notices if line.startswith(prefix)]
                    trusted = actions == "true" and mode not in {"missing-head", "wrong-head"}
                    # A failed D01 consumes the outcome notice on its first proven failure.
                    mirrored = trusted and (event == "failure" if status else event == "finish-pass")
                    self.assertEqual(expected if mirrored else [], observed)

    def test_android_boot_requires_successful_adb_query(self):
        bash = os.environ.get("RECOVERY_TEST_BASH") or shutil.which("bash") or "bash"
        runner = (DIRECTORY / "test-diagnostics-on-emulator.sh").read_text(encoding="utf-8")
        _, start, rest = runner.partition("\ndeadline=$((SECONDS + 300))\n")
        wait, end, _ = rest.partition("\ndone\n")
        self.assertTrue(start and end)
        # Drive the real wait loop with synthetic ADB results and a deterministic deadline.
        shell = (
            'set -euo pipefail\n'
            'adb=mock-adb serial=emulator-5554 emulator_pid=123\n'
            'kill() { [[ "$*" == "-0 123" ]]; }\n'
            'fail() { printf "%s\\n" "$1" >&2; exit 1; }\n'
            'sleep() { [[ "$1" == 2 ]]; if [[ "$MOCK_EXHAUST" == true ]]; then SECONDS=$deadline; fi; }\n'
            'timeout() {\n'
            '  [[ "$*" == "5s mock-adb -s emulator-5554 shell getprop sys.boot_completed" ]] || return 99\n'
            '  local count=$(<attempts)\n'
            '  printf "%s\\n" "$((count + 1))" > attempts\n'
            '  if (( count == 0 )); then printf "%s\\r\\n" "$MOCK_BOOT"; return "$MOCK_STATUS"; fi\n'
            '  printf "1\\r\\n"\n'
            '}\n'
        ) + start + wait + end
        for boot, status, exhaust, expected_attempts, expected_exit in (
            ("1", 0, "false", 1, 0),
            ("0", 0, "false", 2, 0),
            ("1", 42, "false", 2, 0),
            ("1", 124, "true", 1, 1),
        ):
            with self.subTest(boot=boot, status=status, exhaust=exhaust), tempfile.TemporaryDirectory() as directory:
                attempts = Path(directory) / "attempts"
                attempts.write_text("0\n", encoding="ascii")
                env = {**os.environ, "MOCK_BOOT": boot, "MOCK_STATUS": str(status), "MOCK_EXHAUST": exhaust}
                env.pop("BASH_ENV", None)
                process = subprocess.run(
                    [bash, "--noprofile", "--norc"], input=shell.encode("utf-8"),
                    cwd=directory, env=env, capture_output=True, timeout=10, check=False,
                )
                self.assertEqual(expected_exit, process.returncode, process.stderr)
                self.assertEqual(expected_attempts, int(attempts.read_text(encoding="ascii")))

    def test_early_setup_failure_preserves_exit_and_reports_phase(self):
        bash = os.environ.get("RECOVERY_TEST_BASH") or shutil.which("bash") or "bash"
        sha = "a" * 40
        phase = "Android CI failure phase=setup"
        legacy = "Basic failure stage=unknown"
        command = (
            'unset ANDROID_HOME\n'
            'git() { printf "%s\\n" "$MOCK_CHECKOUT"; }\n'
            'source "$@"'
        )
        env = {**os.environ, "GITHUB_ACTIONS": "true", "GITHUB_SHA": sha}
        env.pop("BASH_ENV", None)
        for mode, checkout, output_available, expected, output in (
            ("baseline", sha, True, [phase, legacy], b"basic_failure_phase=setup\n"),
            ("--extended", sha, True, [phase], b"extended_failure_phase=setup\n"),
            ("--extended", sha, False, [phase], b""),
            ("--extended", "b" * 40, True, [], b""),
            ("baseline", "b" * 40, True, [], b""),
        ):
            with self.subTest(mode=mode, trusted=checkout == sha, output_available=output_available), \
                    tempfile.TemporaryDirectory() as directory:
                output_file = Path(directory) / "step-output"
                output_file.touch()
                output_path = output_file if output_available else Path(directory)
                process = subprocess.run(
                    [bash, "--noprofile", "--norc", "-c", command, "ci-test",
                     ".github/scripts/test-diagnostics-on-emulator.sh", mode],
                    cwd=ROOT, env={**env, "MOCK_CHECKOUT": checkout, "GITHUB_OUTPUT": output_path.as_posix()},
                    capture_output=True, text=True, encoding="utf-8", timeout=10, check=False,
                )
                self.assertEqual(1, process.returncode, process.stderr)
                self.assertIn("ANDROID_HOME", process.stderr)
                markers = [line for line in process.stderr.splitlines() if line.startswith(
                    ("Android CI failure phase=", "Basic failure stage="))]
                self.assertEqual(expected, markers)
                self.assertEqual(output, output_file.read_bytes())

    def test_basic_instrumentation_reports_only_an_unambiguous_operation(self):
        bash = os.environ.get("RECOVERY_TEST_BASH") or shutil.which("bash") or "bash"
        runner = (DIRECTORY / "test-diagnostics-on-emulator.sh").read_text(encoding="utf-8")
        setup, trap, _ = runner.partition("\ntrap cleanup EXIT\n")
        _, start, rest = runner.partition("\nandroid_failure_phase=instrumentation\nci_runner_transition prepare\ntest_filter=")
        instrumentation, end, _ = rest.partition("\nandroid_failure_phase=post-verification\n")
        self.assertTrue(trap and start and end)
        shell = setup + trap + r'''
fixture_certificate=synthetic-fixture
git() { printf '%s\n' "$MOCK_CHECKOUT"; }
python3() {
  [[ ! ${GITHUB_OUTPUT+x} ]] || return 99
  if [[ "${2:-}" == --filter ]]; then
    printf '%s\n' 'synthetic-selector'
    return "$MOCK_FILTER"
  fi
  if [[ "${3:-}" == --connected-failure-kind ]]; then
    [[ "$4" == app/build/outputs/androidTest-results/connected ]] || return 99
    printf '%s\n' connected-result >> operations
    printf '%s\n' "$MOCK_CONNECTED_KIND"
    return "$MOCK_CONNECTED_STATUS"
  fi
  printf '%s\n' verification >> operations
  return "$MOCK_VERIFIER"
}
tee() { cat; return "$MOCK_TEE"; }
write_basic_release() {
  printf '%s\n' "$1" > release-status
  return "$MOCK_RELEASE"
}
''' + start + instrumentation + end
        sha = "a" * 40
        cases = (
            # filter, Gradle, tee, verifier, release, checkout, output, exit, phase, operation, kind, classifier exit
            (19, 0, 0, 0, 0, sha, True, 19, "instrumentation", "filter", "no-junit", 0),
            (0, 23, 0, 0, 0, sha, True, 23, "instrumentation", "gradle", "no-junit", 0),
            (0, 0, 37, 0, 0, sha, True, 37, "instrumentation", "tee", "no-junit", 0),
            (0, 141, 37, 0, 0, sha, True, 37, "instrumentation", "", "no-junit", 0),
            (0, 0, 0, 0, 0, sha, True, 0, "", "", "no-junit", 0),
            (0, 0, 0, 31, 0, sha, True, 31, "verification", "", "no-junit", 0),
            (0, 0, 0, 0, 41, sha, True, 41, "resource-release", "", "no-junit", 0),
            (0, 23, 0, 0, 41, sha, True, 23, "instrumentation", "gradle", "junit-test-failed", 0),
            (0, 23, 0, 0, 41, sha, True, 23, "instrumentation", "gradle", "junit-test-failed-both-mixed", 0),
            (0, 23, 0, 0, 0, sha, True, 23, "instrumentation", "gradle", "other", 0),
            (0, 23, 0, 0, 0, sha, True, 23, "instrumentation", "gradle", "junit-test-failed-export-skipped", 0),
            (0, 23, 0, 0, 0, sha, True, 23, "instrumentation", "gradle", "no-junit", 42),
            (0, 23, 0, 0, 0, "b" * 40, True, 23, "", "", "no-junit", 0),
            (0, 23, 0, 0, 0, sha, False, 23, "", "", "no-junit", 0),
        )
        for filter_status, gradle, tee, verifier, release, checkout, available, status, phase, operation, kind, kind_exit in cases:
            with self.subTest(filter=filter_status, gradle=gradle, tee=tee, verifier=verifier, release=release,
                              trusted=checkout == sha, output_available=available, kind=kind,
                              classifier_exit=kind_exit), tempfile.TemporaryDirectory() as directory:
                work = Path(directory)
                helper = work / ".github/scripts/ci-progress.sh"
                helper.parent.mkdir(parents=True)
                shutil.copyfile(DIRECTORY / helper.name, helper)
                wrapper = work / "gradlew"
                wrapper.write_bytes(b'#!/usr/bin/env bash\nprintf "%s\\n" gradle >> operations\nexit "$MOCK_GRADLE"\n')
                wrapper.chmod(0o700)
                output_file = work / "step-output"
                output_file.touch()
                env = {
                    **os.environ, "GITHUB_ACTIONS": "true", "GITHUB_SHA": sha, "MOCK_CHECKOUT": checkout,
                    "GITHUB_OUTPUT": output_file.name if available else ".",
                    "ANDROID_HOME": ".", "RUNNER_TEMP": ".",
                    "ADAPTIVE_CI_VERIFY_BASIC_RELEASE": "true", "MOCK_FILTER": str(filter_status),
                    "MOCK_GRADLE": str(gradle), "MOCK_TEE": str(tee),
                    "MOCK_VERIFIER": str(verifier), "MOCK_RELEASE": str(release),
                    "MOCK_CONNECTED_KIND": kind, "MOCK_CONNECTED_STATUS": str(kind_exit),
                }
                env.pop("BASH_ENV", None)
                run = subprocess.run(
                    [bash, "--noprofile", "--norc"], input=shell.encode("utf-8"), cwd=work, env=env,
                    capture_output=True, timeout=10, check=False,
                )
                self.assertEqual(status, run.returncode, run.stderr)
                expected = [f"basic_failure_phase={phase}"] if phase else []
                if operation:
                    expected.append(f"basic_failure_operation={operation}")
                if operation == "gradle" and kind in (
                    "no-junit", "junit-test-failed", "junit-test-failed-both-mixed",
                ) and kind_exit == 0:
                    expected.append(f"basic_gradle_result={kind}")
                self.assertEqual(expected, output_file.read_text(encoding="ascii").splitlines())
                seen = work / "operations"
                expected_operations = [] if filter_status else ["gradle"]
                if not any((filter_status, gradle, tee)):
                    expected_operations.append("verification")
                if gradle and not tee and checkout == sha:
                    expected_operations.append("connected-result")
                self.assertEqual(expected_operations, seen.read_text(encoding="ascii").splitlines() if seen.exists() else [])
                self.assertEqual(0 if phase == "resource-release" else status, int((work / "release-status").read_text()))
                events = run.stderr.decode("utf-8", errors="replace")
                self.assertIn(f"area=basic event=finish-{'fail' if status else 'pass'} stage=run", events)
                if release and gradle:
                    self.assertIn("area=basic event=failure stage=instrumentation", events)
                    self.assertIn("area=basic event=secondary stage=resource-release", events)
                    self.assertLess(events.find("event=failure stage=instrumentation"),
                                    events.find("event=secondary stage=resource-release"))

    def test_basic_post_verification_reports_first_failed_operation(self):
        bash = os.environ.get("RECOVERY_TEST_BASH") or shutil.which("bash") or "bash"
        runner = (DIRECTORY / "test-diagnostics-on-emulator.sh").read_text(encoding="utf-8")
        setup, trap, _ = runner.partition("\ntrap cleanup EXIT\n")
        _, anr_start, rest = runner.partition("\ncheck_app_anr() {\n")
        anr_body, anr_end, _ = rest.partition("\n}\n")
        _, verify, late_basic = runner.rpartition(
            "\nandroid_failure_phase=verification\nci_runner_transition verification\n"
            "python3 .github/scripts/verify-android-test-results.py "
        )
        self.assertTrue(trap and anr_start and anr_end and verify)
        shell = setup + trap + anr_start + anr_body + anr_end + r'''
fixture_certificate=synthetic-fixture
log_dir=.
anr_calls=0
git() { printf '%s\n' "$MOCK_CHECKOUT"; }
python3() {
  printf '%s\n' verification >> operations
  return "$MOCK_VERIFIER"
}
timeout() {
  if [[ "$*" != *" am_anr" ]]; then
    printf '%s\n' optional-log >> operations
    return 27
  fi
  anr_calls=$((anr_calls + 1))
  printf '%s\n' "anr-$anr_calls" >> operations
}
awk() {
  if [[ "$anr_calls" == 1 ]]; then
    return "$MOCK_FIRST_ANR"
  fi
  return "$MOCK_SECOND_ANR"
}
bash() {
  [[ "$1" == .github/scripts/test-vpn-process-recovery.sh ]] || return 99
  printf '%s\n' recovery >> operations
  return "$MOCK_RECOVERY"
}
write_basic_release() {
  printf '%s\n' "$1" > release-status
  return "$MOCK_RELEASE"
}
''' + verify + late_basic
        sha = "a" * 40
        after_verification = ["verification", "optional-log"]
        full_run = after_verification + ["anr-1", "recovery", "anr-2"]
        for mode, checkout, statuses, expected_status, phase, operation, reached in (
            ("baseline", sha, (0, 23, 31, 37, 41), 23, "post-verification", "first-anr-check",
             after_verification + ["anr-1"]),
            ("baseline", sha, (0, 0, 31, 37, 41), 31, "post-verification", "process-recovery",
             after_verification + ["anr-1", "recovery"]),
            ("baseline", sha, (0, 0, 0, 37, 41), 37, "post-verification", "second-anr-check", full_run),
            ("baseline", sha, (0, 0, 0, 0, 0), 0, "", "", full_run),
            ("baseline", sha, (0, 0, 0, 0, 41), 41, "resource-release", "", full_run),
            ("baseline", sha, (19, 23, 31, 37, 41), 19, "verification", "", ["verification"]),
            ("baseline", "b" * 40, (0, 0, 0, 37, 0), 37, "", "", full_run),
            ("--extended", sha, (0, 0, 0, 37, 0), 37, "post-verification", "", full_run),
        ):
            with self.subTest(mode=mode, statuses=statuses, trusted=checkout == sha), \
                    tempfile.TemporaryDirectory() as directory:
                work = Path(directory)
                env = {
                    **os.environ, "GITHUB_ACTIONS": "true", "GITHUB_SHA": sha, "MOCK_CHECKOUT": checkout,
                    "GITHUB_OUTPUT": "step-output", "ANDROID_HOME": ".", "RUNNER_TEMP": ".",
                    "ADAPTIVE_CI_VERIFY_BASIC_RELEASE": "true",
                }
                env.pop("BASH_ENV", None)
                keys = ("VERIFIER", "FIRST_ANR", "RECOVERY", "SECOND_ANR", "RELEASE")
                env.update({f"MOCK_{key}": str(status) for key, status in zip(keys, statuses)})
                run = subprocess.run(
                    [bash, "--noprofile", "--norc", "-s", "--", mode],
                    input=shell.encode("utf-8"), cwd=work, env=env,
                    capture_output=True, timeout=10, check=False,
                )
                self.assertEqual(expected_status, run.returncode, run.stderr)
                self.assertEqual(reached, (work / "operations").read_text(encoding="ascii").splitlines())
                if mode == "baseline":
                    release_status = 0 if phase == "resource-release" else expected_status
                    self.assertEqual(release_status, int((work / "release-status").read_text(encoding="ascii")))
                else:
                    self.assertFalse((work / "release-status").exists())
                prefix = "basic" if mode == "baseline" else "extended"
                expected_output = [f"{prefix}_failure_phase={phase}"] if phase else []
                if operation:
                    expected_output.append(f"basic_failure_operation={operation}")
                output = work / "step-output"
                self.assertEqual(expected_output, output.read_text(encoding="ascii").splitlines() if output.exists() else [])

    def test_scope_keeps_instrumentation_failure_when_evidence_collection_fails(self):
        bash = os.environ.get("RECOVERY_TEST_BASH") or shutil.which("bash") or "bash"
        runner = (DIRECTORY / "test-diagnostics-on-emulator.sh").read_text(encoding="utf-8")
        _, start, rest = runner.partition('\nif [[ "$mode" == --scope ]]; then\n  scope_dir=')
        scope, end, _ = rest.partition('\nif [[ "$mode" == --extended ]]; then\n')
        self.assertTrue(start and end)
        prefix = runner.split("\nandroid_failure_phase=setup\n", 1)[0]
        shell = prefix + r'''
source "$PROGRESS_HELPER"
ci_runner_area=scope
mode=--scope
log_dir=.
fixture_certificate=synthetic-fixture
fixture_transport_host=synthetic-fixture-host
fixture_pid=123
fixture_log=fixture.log
serial=emulator-5560
adb=adb
kill() { [[ "$*" == "-0 123" ]]; }
timeout() { shift; "$@"; }
adb() {
  [[ "$1" == -s && "$2" == "$serial" ]] || return 99
  case "$3" in
    shell)
      [[ "$4" == am && "$5" == instrument ]] || return 99
      printf '%s\n' instrumentation >> operations
      printf '%s\n' synthetic-instrumentation
      return "$MOCK_INSTRUMENTATION"
      ;;
    logcat)
      printf '%s\n' uid >> operations
      printf '%s\n' synthetic-uid
      return "$MOCK_UID"
      ;;
    *) return 99 ;;
  esac
}
awk() {
  [[ "$#" == 2 && "$2" == "$fixture_log" ]] || return 99
  printf '%s\n' trace >> operations
  printf '%s\n' synthetic-trace
  return "$MOCK_TRACE"
}
python3() {
  [[ "$1" == .github/scripts/verify-extended-transport-results.py ]] || return 99
  case "$2" in
    --scope-filter) printf '%s\n' synthetic-selector ;;
    --application-scope-fixture)
      printf '%s\n' verification >> operations
      return "$MOCK_VERIFIER"
      ;;
    *) return 99 ;;
  esac
}
fail() { printf '%s\n' "$1" >&2; exit 1; }
check_app_anr() { printf '%s\n' anr >> operations; }
''' + start + scope
        cases = (
            # Instrumentation, fixture trace, UID capture, validator, expected exit.
            (47, 0, 0, 0, 47),
            (47, 39, 0, 0, 47),
            (47, 39, 31, 0, 47),
            (47, 0, 31, 0, 47),
            (0, 39, 0, 0, 39),
            (0, 39, 31, 0, 39),
            (0, 0, 31, 0, 1),
            (0, 0, 0, 53, 53),
            (0, 0, 0, 0, 0),
        )
        for instrumentation, trace, uid, verifier, status in cases:
            with self.subTest(instrumentation=instrumentation, trace=trace, uid=uid, verifier=verifier):
                with tempfile.TemporaryDirectory() as directory:
                    work = Path(directory)
                    env = {
                        **os.environ,
                        "MOCK_INSTRUMENTATION": str(instrumentation),
                        "PROGRESS_HELPER": (DIRECTORY / "ci-progress.sh").as_posix(),
                        "MOCK_TRACE": str(trace),
                        "MOCK_UID": str(uid),
                        "MOCK_VERIFIER": str(verifier),
                    }
                    env.pop("BASH_ENV", None)
                    result = subprocess.run(
                        [bash, "--noprofile", "--norc"], input=shell.encode("utf-8"),
                        cwd=work, env=env, capture_output=True, timeout=10, check=False,
                    )
                    self.assertEqual(status, result.returncode, result.stderr)
                    progress = result.stderr.decode().splitlines()
                    self.assertTrue(any("event=start stage=instrumentation" in line for line in progress))
                    if instrumentation:
                        self.assertTrue(any("event=failure stage=instrumentation" in line for line in progress))
                        for failed, phase in ((trace, "fixture-trace"), (uid, "uid-capture")):
                            self.assertEqual(bool(failed), any("event=secondary stage=" + phase in line for line in progress))
                    operations = ["instrumentation", "uid", "trace"]
                    if not any((instrumentation, trace, uid)):
                        operations.append("verification")
                        if not verifier:
                            operations.append("anr")
                    self.assertEqual(operations, (work / "operations").read_text(encoding="ascii").splitlines())
                    stage = ("instrumentation-pipeline" if instrumentation else
                             "fixture-trace" if trace else "uid-capture" if uid else None)
                    receipt = work / "scope-failure-stage"
                    if stage:
                        self.assertEqual((stage + "\n").encode("ascii"), receipt.read_bytes())
                    else:
                        self.assertFalse(receipt.exists())
                    for file, evidence in (
                        ("instrumentation.log", "synthetic-instrumentation"),
                        ("uid-attribution.log", "synthetic-uid"),
                        ("fixture-trace.log", "synthetic-trace"),
                    ):
                        self.assertEqual(evidence + "\n", (work / "application-scope" / file).read_text(encoding="ascii"))

    def test_scope_annotation_requires_a_single_closed_failure_receipt(self):
        bash = os.environ.get("RECOVERY_TEST_BASH") or shutil.which("bash") or "bash"
        workflow = (ROOT / ".github/workflows/android-build.yml").read_text(encoding="utf-8")
        step = workflow.split("        id: application_scope_tests\n", 1)[1].split("\n      - name:", 1)[0]
        commands = step.split("        run: |\n", 1)[1]
        shell = r'''
bash() {
  [[ "$*" == ".github/scripts/test-diagnostics-on-emulator.sh --scope" ]] || return 99
  [[ -d "$ADAPTIVE_SCOPE_RESULTS_DIR" ]] || return 99
  ci_progress scope start instrumentation 260
  receipt="$ADAPTIVE_SCOPE_RESULTS_DIR/scope-failure-stage"
  case "$MOCK_RECEIPT_KIND" in
    file) printf '%b' "$MOCK_RECEIPT" > "$receipt" ;;
    directory) mkdir "$receipt" ;;
    missing) ;;
    *) return 99 ;;
  esac
  printf '%s\n' synthetic-private-output
  return "$MOCK_RUNNER"
}
git() {
  [[ "$*" == "rev-parse HEAD" ]] || return 99
  printf '%s\n' "$MOCK_CHECKOUT"
}
''' + "\n".join(line[10:] for line in commands.splitlines()) + "\n"
        sha = "a" * 40
        cases = (
            # Receipt kind, bytes, GitHub Actions, actual checkout, runner exit, annotation.
            ("file", "instrumentation-pipeline\\n", "true", sha, 47, "instrumentation-pipeline"),
            ("file", "fixture-trace\\n", "true", sha, 39, "fixture-trace"),
            ("file", "uid-capture\\n", "true", sha, 1, "uid-capture"),
            ("file", "instrumentation-pipeline", "true", sha, 47, None),
            ("file", "uid-capture\\0\\n", "true", sha, 1, None),
            ("file", "uid-capture\\nuid-capture\\n", "true", sha, 1, None),
            ("file", "uid-capture\\nfixture-trace\\n", "true", sha, 39, None),
            ("file", "foreign\\n", "true", sha, 47, None),
            ("directory", "", "true", sha, 47, None),
            ("missing", "", "true", sha, 47, None),
            ("missing", "uid-capture\n", "true", sha, 47, None),
            ("file", "fixture-trace\\n", "true", "b" * 40, 39, None),
            ("file", "fixture-trace\\n", "false", sha, 39, None),
            ("file", "fixture-trace\\n", "true", sha, 0, None),
        )
        for kind, receipt, actions, checkout, status, stage in cases:
            with self.subTest(kind=kind, receipt=receipt, trusted=checkout == sha, actions=actions, status=status):
                with tempfile.TemporaryDirectory() as directory:
                    work = Path(directory)
                    helper = work / ".github/scripts/ci-progress.sh"
                    helper.parent.mkdir(parents=True)
                    helper.write_bytes((DIRECTORY / helper.name).read_bytes())
                    if kind == "missing" and receipt:
                        stale = work / "stale-scope"
                        stale.mkdir()
                        (stale / "scope-failure-stage").write_text(receipt, encoding="ascii")
                    env = {
                        **os.environ, "RUNNER_TEMP": ".", "GITHUB_ACTIONS": actions, "GITHUB_SHA": sha,
                        "MOCK_CHECKOUT": checkout, "MOCK_RECEIPT_KIND": kind,
                        "MOCK_RECEIPT": receipt, "MOCK_RUNNER": str(status),
                    }
                    env.pop("BASH_ENV", None)
                    result = subprocess.run(
                        [bash, "--noprofile", "--norc"], input=shell.encode("utf-8"),
                        cwd=directory, env=env, capture_output=True, timeout=10, check=False,
                    )
                    expected = "Проверка изоляции приложений пройдена."
                    if status:
                        prefix = "::error title=Application scope::"
                        detail = f"stage={stage}" if stage else "Проверка изоляции приложений не подтверждена."
                        expected = prefix + detail
                    self.assertEqual(int(status != 0), result.returncode, result.stderr)
                    self.assertEqual((expected + "\n").encode("utf-8"), result.stdout)
                    self.assertIn(b"CI_PROGRESS area=scope event=start stage=instrumentation", result.stderr)
                    self.assertNotIn(b"synthetic-private-output", result.stderr)
                    log, = Path(directory).glob("application-scope-private.*/runner.log")
                    self.assertEqual("synthetic-private-output\n", log.read_text(encoding="ascii"))

    def test_host_workflow_reports_first_stage_and_preserves_exit(self):
        bash = os.environ.get("RECOVERY_TEST_BASH") or shutil.which("bash") or "bash"
        workflow = (ROOT / ".github/workflows/android-build.yml").read_text(encoding="utf-8")
        step = workflow.split("        id: host_runner_tests\n", 1)[1].split("\n      - name:", 1)[0]
        body = step.split("        run: |\n", 1)[1]
        mocks = r"""
git() { printf '%s\n' "$GITHUB_SHA"; }
python3() {
  printf '%s\n' "$3" >> called
  if [[ "$3" == --validate-plan ]]; then return "$PLAN_EXIT"; fi
  if (( TESTS_EXIT != 0 )); then ci_progress host detail test-failure "$HOST_CASE"; fi
  return "$TESTS_EXIT"
}
"""
        for actions, (plan, tests, expected_status, stage, case) in product(("false", "true"), (
            (27, 47, 27, "plan", ""), (0, 47, 47, "registered-tests", "H01"),
            (0, 47, 47, "registered-tests", "H02"), (0, 47, 47, "registered-tests", "H100"),
            (0, 47, 47, "registered-tests", "foreign"),
            (0, 0, 0, None, ""),
        )):
            with self.subTest(actions=actions, plan=plan, tests=tests, case=case), tempfile.TemporaryDirectory() as directory:
                work = Path(directory)
                helper = work / ".github/scripts/ci-progress.sh"
                helper.parent.mkdir(parents=True)
                shutil.copyfile(DIRECTORY / helper.name, helper)
                env = {**os.environ, "GITHUB_ACTIONS": actions, "GITHUB_SHA": "a" * 40,
                       "GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_JOB": "review", "RUNNER_TEMP": ".",
                       "PLAN_EXIT": str(plan), "TESTS_EXIT": str(tests), "HOST_CASE": case}
                env.pop("BASH_ENV", None)
                run = subprocess.run([bash, "--noprofile", "--norc", "-e"], input=(mocks + body).encode(),
                                     cwd=work, env=env, capture_output=True, timeout=10, check=False)
                lines = run.stderr.decode("ascii").splitlines()
                progress = [line for line in lines if line.startswith("CI_PROGRESS ")]
                self.assertEqual(expected_status, run.returncode, lines)
                self.assertEqual(["--validate-plan"] if plan else ["--validate-plan", "--portable-host"],
                                 (work / "called").read_text(encoding="ascii").splitlines())
                failures = [line for line in progress if "event=failure" in line]
                self.assertEqual([f"stage={stage}"] if stage else [], [line.split()[3] for line in failures])
                terminal = [line for line in progress if "event=finish-" in line]
                self.assertEqual(1, len(terminal))
                self.assertIn("event=finish-fail" if stage else "event=finish-pass", terminal[0])
                notices = [line.removeprefix("::notice title=CIProgress::") for line in lines
                           if line.startswith("::notice title=CIProgress::")]
                self.assertEqual(actions == "true", bool(notices))
                details = [line for line in progress if "event=detail" in line]
                self.assertEqual(int(stage == "registered-tests"), len(details))
                cases = [entry for line in details for entry in line.split() if entry.startswith("case=")]
                self.assertEqual([f"case={case}"] if case in {"H01", "H02", "H100"} else [], cases)
                if actions == "true":
                    self.assertTrue(all(line in notices for line in failures + details))

    def test_scope_verification_handoff_requires_a_fresh_single_stage(self):
        bash = os.environ.get("RECOVERY_TEST_BASH") or shutil.which("bash") or "bash"
        launcher = (DIRECTORY / "test-diagnostics-on-emulator.sh").read_text(encoding="utf-8")
        _, anchor, rest = launcher.partition('  scope_verification_receipt="$log_dir/scope-failure-stage"\n')
        verifier, end, _ = rest.partition("  ci_runner_transition post-verification\n")
        self.assertTrue(anchor and end)
        preamble = r"""
set -euo pipefail
source "$1"
git() { printf '%s\n' "$GITHUB_SHA"; }
ci_progress_enable_checks
ci_runner_progress() { ci_progress scope "$@"; }
ci_runner_fail() { ci_runner_progress failure "$@"; }
log_dir=. scope_dir=.
python3() {
  case "$SYNTHETIC_PROOF" in
    fresh) printf 'verification-protocol-incomplete\n' > "$ADAPTIVE_SCOPE_VERIFICATION_OUTPUT" ;;
    outcome) printf 'verification-fixture-evidence\ntest-outcome=failed\n' > "$ADAPTIVE_SCOPE_VERIFICATION_OUTPUT" ;;
    foreign-outcome) printf 'verification-fixture-evidence\ntest-outcome=other\n' > "$ADAPTIVE_SCOPE_VERIFICATION_OUTPUT" ;;
    partial) printf 'verification-protocol-incomplete' > "$ADAPTIVE_SCOPE_VERIFICATION_OUTPUT" ;;
    duplicate) printf 'verification-protocol-incomplete\n%.0s' 1 2 > "$ADAPTIVE_SCOPE_VERIFICATION_OUTPUT" ;;
    foreign) printf 'verification-unregistered\n' > "$ADAPTIVE_SCOPE_VERIFICATION_OUTPUT" ;;
    stale) [[ -z "$ADAPTIVE_SCOPE_VERIFICATION_OUTPUT" ]] || return 99 ;;
  esac
  return 47
}
exec 9>&2 >/dev/null 2>&1
export ADPI_CI_PROGRESS_FD=9
"""
        for proof in ("fresh", "outcome", "foreign-outcome", "partial", "duplicate", "foreign", "stale", "missing"):
            with self.subTest(proof=proof), tempfile.TemporaryDirectory() as directory:
                work = Path(directory)
                receipt = work / "scope-failure-stage"
                if proof == "stale":
                    receipt.write_bytes(b"verification-protocol-incomplete\n")
                env = {**os.environ, "GITHUB_ACTIONS": "true", "GITHUB_SHA": "a" * 40, "SYNTHETIC_PROOF": proof,
                       "GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_JOB": "review", "RUNNER_TEMP": "."}
                env.pop("BASH_ENV", None)
                run = subprocess.run([bash, "--noprofile", "--norc", "-c", preamble + anchor + verifier, "scope",
                                      (DIRECTORY / "ci-progress.sh").as_posix()],
                                     cwd=work, env=env, capture_output=True, timeout=10, check=False)
                lines = run.stderr.decode("ascii").splitlines()
                self.assertEqual(47, run.returncode, lines)
                self.assertEqual(b"", run.stdout)
                self.assertTrue(any("event=failure stage=verification" in line for line in lines))
                details = [line for line in lines if line.startswith("::notice title=CIProgress::")
                           and "event=detail" in line]
                expected = {"fresh": ["stage=protocol-incomplete"], "outcome": ["stage=fixture-evidence"]}.get(proof, [])
                self.assertEqual(expected, [line.split()[4] for line in details])
                self.assertEqual(["test_outcome=failed"] if proof == "outcome" else [],
                                 [field for line in details for field in line.split() if field.startswith("test_outcome=")])

    def test_scope_reports_unconfirmed_release_after_the_primary_failure(self):
        bash = os.environ.get("RECOVERY_TEST_BASH") or shutil.which("bash") or "bash"
        launcher = (DIRECTORY / "test-diagnostics-on-emulator.sh").read_text(encoding="utf-8")
        _, anchor, rest = launcher.partition('  if [[ "$mode" == --scope ]]; then\n    local scope_pid')
        block, end, _ = rest.partition('  if [[ "$mode" == --extended && -n ')
        self.assertTrue(anchor and end)
        preamble = r"""
set -euo pipefail
source "$1"
unset ADPI_CI_PROGRESS_CHECKS
ci_runner_progress() { ci_progress scope "$@"; }
ci_runner_cleanup_failure() {
  if (( $1 == 0 )); then ci_runner_progress failure cleanup
  else ci_runner_progress secondary cleanup; fi
}
ci_runner_finish() {
  if (( $1 == 0 )); then ci_runner_progress finish-pass run
  else ci_runner_progress finish-fail run; fi
}
mode=--scope status=$PRIMARY tls_status=0 log_dir=.
fixture_pid= emulator_pid= scope_avd_dir=
if (( PRIMARY != 0 )); then ci_runner_progress failure verification; fi
finish() {
"""
        command = preamble + anchor + block + "\n}\nfinish\n"
        for primary, report, expected_status, release in (
            (47, "", 47, "secondary"), (47, "FIXTURE_RELEASE closed\n", 47, "done"),
            (47, "FIXTURE_RELEASE closed\n" * 2, 47, "secondary"),
            (0, "", 1, "failure"), (0, "FIXTURE_RELEASE closed\n", 0, "done"),
        ):
            with self.subTest(primary=primary, report=report), tempfile.TemporaryDirectory() as directory:
                work = Path(directory)
                if report:
                    (work / "fixture.log").write_bytes(report.encode("ascii"))
                env = {**os.environ, "PRIMARY": str(primary)}
                env.pop("BASH_ENV", None)
                run = subprocess.run([bash, "--noprofile", "--norc", "-c", command, "scope",
                                      (DIRECTORY / "ci-progress.sh").as_posix()],
                                     cwd=work, env=env, capture_output=True, timeout=10, check=False)
                lines = run.stderr.decode("ascii").splitlines()
                self.assertEqual(expected_status, run.returncode, lines)
                release_events = [line.split()[2] for line in lines if "stage=cleanup " in line]
                self.assertEqual([f"event={release}"], release_events)
                if primary:
                    self.assertIn("event=failure stage=verification", lines[0])

    def test_gradle_launch_preserves_first_failure_and_rejects_stale_receipt(self):
        bash = os.environ.get("RECOVERY_TEST_BASH") or shutil.which("bash") or "bash"
        preamble = r"""
git() { printf '%s\n' "$GITHUB_SHA"; }
mktemp() {
  if [[ "$MOCK" == missing && "$ADPI_GRADLE_CI_INVOCATION" == lint-apk ]]; then return 42; fi
  command mktemp "$@"
}
rm() {
  if [[ "$MOCK" == cleanup ]]; then return 41; fi
  command rm "$@"
}
source .github/scripts/run-gradle-ci.sh
"""
        wrapper = b"""#!/usr/bin/env bash
case "$ADPI_GRADLE_CI_INVOCATION" in
  unit-tests)
    printf 'lint-apk:lint-debug\\n' > "$ADPI_GRADLE_CI_RECEIPT"
    if [[ "$MOCK" == timeout ]]; then exit 124; fi
    ;;
  lint-apk)
    case "$MOCK" in
      pass) exit 0 ;;
      cleanup) printf 'lint-apk:lint-release\\n' > "$ADPI_GRADLE_CI_RECEIPT" ;;
      conflict) printf 'lint-apk:lint-release\\nlint-apk:lint-debug\\n' > "$ADPI_GRADLE_CI_RECEIPT" ;;
    esac
    exit 1
    ;;
esac
"""
        for mode, status, stage in (
            ("stale", 1, "unknown"), ("missing", 1, "unknown"), ("conflict", 1, "unknown"),
            ("cleanup", 1, "lint-release"), ("timeout", 124, "unknown"), ("pass", 0, None),
        ):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                work = Path(directory)
                scripts = work / ".github/scripts"
                scripts.mkdir(parents=True)
                for name in ("run-gradle-ci.sh", "ci-progress.sh"):
                    shutil.copyfile(DIRECTORY / name, scripts / name)
                launch = work / "gradlew"
                launch.write_bytes(wrapper)
                launch.chmod(0o700)
                env = {**os.environ, "GITHUB_ACTIONS": "true", "GITHUB_SHA": "a" * 40,
                       "RUNNER_TEMP": ".", "MOCK": mode}
                env.pop("BASH_ENV", None)
                run = subprocess.run([bash, "--noprofile", "--norc"], input=preamble.encode("ascii"),
                                     cwd=work, env=env, capture_output=True, timeout=10, check=False)
                lines = run.stderr.decode("ascii").splitlines()
                self.assertEqual(status, run.returncode, lines)
                self.assertEqual([f"::error title=GradleBuild::stage={stage}"] if stage else [],
                                 [line for line in lines if line.startswith("::error title=GradleBuild::")])
                self.assertEqual(mode == "cleanup", any("event=secondary stage=cleanup" in line for line in lines))
                self.assertEqual(mode != "timeout", any(line.startswith(
                    "CI_PROGRESS area=gradle event=start stage=lint-apk ") for line in lines))
                self.assertEqual(1, sum(line.startswith("CI_PROGRESS area=gradle event=finish-") for line in lines))

    def test_hosted_release_does_not_turn_successful_guest_into_a_failed_guest(self):
        bash = os.environ.get("RECOVERY_TEST_BASH") or shutil.which("bash") or "bash"
        launcher = (DIRECTORY / "test-diagnostics-on-emulator.sh").read_text(encoding="utf-8")
        _, anchor, rest = launcher.partition('    if [[ "$mode" == --export-qualification ]]; then\n      if $released; then\n')
        cleanup, end, _ = rest.partition('    if $released && bash .github/scripts/check-d01-runner-idle.sh')
        self.assertTrue(anchor and end)
        preamble = r"""
set -euo pipefail
source .github/scripts/ci-progress.sh
qualification_progress() { ci_progress "$MOCK_AREA" "$@"; }
mode=--export-qualification status=$MOCK_STATUS released=$MOCK_RELEASE log_dir=.
qualification_dispatched=true
"""
        for area in ("hosted-export", "hosted-session"):
            for status, release, expected, event in (
                (0, "true", 0, "done"), (0, "false", 1, "failure"),
                (47, "false", 47, "secondary"), (47, "true", 47, "done"),
            ):
                with self.subTest(area=area, status=status, release=release), tempfile.TemporaryDirectory() as directory:
                    work = Path(directory)
                    helper = work / ".github/scripts/ci-progress.sh"
                    helper.parent.mkdir(parents=True)
                    shutil.copyfile(DIRECTORY / helper.name, helper)
                    env = {**os.environ, "MOCK_AREA": area, "MOCK_STATUS": str(status), "MOCK_RELEASE": release}
                    env.pop("BASH_ENV", None)
                    result = subprocess.run([bash, "--noprofile", "--norc"], input=(preamble + anchor + cleanup).encode(),
                                            cwd=work, env=env, capture_output=True, timeout=10, check=False)
                    events = result.stderr.decode("ascii")
                    self.assertEqual(expected, result.returncode, events)
                    self.assertIn(f"area={area} event={event} stage=resource-release", events)
                    self.assertNotIn("event=failure stage=guest", events)
                    receipt = (work / "qualification-cleanup").read_text(encoding="ascii")
                    self.assertEqual(f"qualification_cleanup {'pass' if release == 'true' else 'fail'}\n", receipt)

    def test_hosted_progress_requires_addressed_open_method_and_preserves_capture(self):
        with mock.patch.object(sys, "path", [str(DIRECTORY), *sys.path]):
            hosted = validator("hosted_session_progress", "run_hosted_session_export.py")
        complete = protocol(hosted.SUITE, {hosted.METHOD}).encode("ascii")
        start, rest = complete.split(b"INSTRUMENTATION_STATUS_CODE: 1\n", 1)
        start += b"INSTRUMENTATION_STATUS_CODE: 1\n"
        marker = lambda phase: hosted.PROGRESS_KEY + phase + b"\nINSTRUMENTATION_STATUS_CODE: 2\n"

        for raw, expected, events in (
            (start + marker(b"echo") + marker(b"stop") + rest, complete,
             [("start", "echo"), ("done", "echo"), ("start", "stop")]),
            (start + marker(b"echo"), start, [("start", "echo")]),
            (start + hosted.PROGRESS_KEY + b"echo\n", start + hosted.PROGRESS_KEY + b"echo\n", []),
            (start.replace(hosted.METHOD.encode("ascii"), b"foreign") + marker(b"echo"),
             start.replace(hosted.METHOD.encode("ascii"), b"foreign") + marker(b"echo"), []),
            (start + marker(b"echo") + marker(b"echo") + rest, start + marker(b"echo") + rest,
             [("start", "echo")]),
        ):
            seen = []
            capture, _ = hosted.read_session_capture(io.BytesIO(raw), lambda event, stage: seen.append((event, stage)))
            self.assertEqual(expected, capture)
            self.assertEqual(events, seen)

    def test_progress_notice_budget_preserves_late_events_across_processes(self):
        bash = os.environ.get("RECOVERY_TEST_BASH") or shutil.which("bash") or "bash"
        preamble = r"""
set -euo pipefail
source "$1"
git() { printf '%s\n' "$GITHUB_SHA"; }
ci_progress_enable_checks
"""
        commands = (
            "host start plan", "host start registered-tests", "host detail test-failure H01",
            "host secondary worker-cleanup", "host failure registered-tests",
            "gradle start unit-tests", "gradle start lint-apk", "gradle failure lint-apk",
            "basic start instrumentation", "basic failure instrumentation", "basic secondary resource-release",
            "scope start instrumentation", "scope detail uid-evidence failed", "scope failure verification",
            "scope secondary cleanup",
            "extended start instrumentation", "extended failure verification",
            "d01 start stop-start", "d01-runner failure instrumentation", "d01-runner failure cleanup",
            "d01 failure stop-start", "d01 finish-fail run",
            "hosted-export start instrumentation", "hosted-export start saf-process",
            "hosted-export failure saf-process", "hosted-export secondary cleanup",
            "hosted-session start echo", "hosted-session failure echo", "hosted-session secondary cleanup",
        )
        early = commands[:-7]
        late = commands[-7:]

        def run(work, env, entries):
            source = preamble + "\n".join(f"ci_progress {line}" for line in entries) + "\n"
            result = subprocess.run([bash, "--noprofile", "--norc", "-c", source, "progress",
                                     (DIRECTORY / "ci-progress.sh").as_posix()],
                                    cwd=work, env=env, capture_output=True, timeout=15, check=False)
            self.assertEqual(0, result.returncode, result.stderr)
            lines = result.stderr.decode("ascii").splitlines()
            console = [line for line in lines if line.startswith("CI_PROGRESS ")]
            notices = [line for line in lines if line.startswith("::notice title=CIProgress::")]
            self.assertEqual(len(entries), len(console))
            return notices

        with tempfile.TemporaryDirectory() as work:
            env = {**os.environ, "GITHUB_ACTIONS": "true", "GITHUB_SHA": "a" * 40, "RUNNER_TEMP": ".",
                   "GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_JOB": "review"}
            env.pop("BASH_ENV", None)
            early_notices = run(work, env, early * 2)
            self.assertEqual(19, len(early_notices))
            d01_failure = [line for line in early_notices if "area=d01-runner event=failure" in line]
            self.assertEqual(1, len(d01_failure))
            self.assertIn("stage=instrumentation ", d01_failure[0])
            self.assertEqual(1, sum("area=scope event=detail stage=uid-evidence " in line
                                    and "test_outcome=failed" in line for line in early_notices))
            self.assertEqual([], run(work, env, early))
            self.assertEqual(7, len(run(work, env, late * 2)))
            self.assertEqual([], run(work, env, late))
            next_notices = run(work, {**env, "GITHUB_RUN_ATTEMPT": "2"},
                               [line for line in commands if line != "d01-runner failure instrumentation"])
            self.assertEqual(26, len(next_notices))
            d01_failure = [line for line in next_notices if "area=d01-runner event=failure" in line]
            self.assertEqual(1, len(d01_failure))
            self.assertIn("stage=cleanup ", d01_failure[0])
            for attempt, command in (("3", "d01 failure handoff"), ("4", "d01 finish-pass run")):
                notices = run(work, {**env, "GITHUB_RUN_ATTEMPT": attempt}, [command])
                self.assertEqual(1, len(notices))
                area, event, stage = command.split()
                self.assertIn(f"area={area} event={event} stage={stage} ", notices[0])

    def test_progress_forwarding_and_missing_terminal_do_not_change_status(self):
        bash = os.environ.get("RECOVERY_TEST_BASH") or shutil.which("bash") or "bash"
        command = r'''
set -euo pipefail
source "$1"
git() { printf '%s\n' "$GITHUB_SHA"; }
ci_progress_enable_checks
run() {
  ci_progress scope start instrumentation 260
  if [[ "$MOCK_INTERRUPTED" == yes ]]; then exit 124; fi
  ci_progress scope done instrumentation
  ci_progress scope finish-pass run
}
case "$MOCK_OUTPUT" in
  forwarded) ADPI_CI_PROGRESS_FD=9 run 9>&2 > /dev/null 2>&1 ;;
  closed) ADPI_CI_PROGRESS_FD=9 run 9>&- 2>&- ;;
esac
'''
        for output, interrupted, status in (
            ("forwarded", "no", 0), ("forwarded", "yes", 124), ("closed", "yes", 124),
        ):
            with self.subTest(output=output, interrupted=interrupted):
                with tempfile.TemporaryDirectory() as work:
                    env = {**os.environ, "GITHUB_ACTIONS": "true", "GITHUB_SHA": "a" * 40,
                           "GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_JOB": "review", "RUNNER_TEMP": ".",
                           "MOCK_OUTPUT": output, "MOCK_INTERRUPTED": interrupted}
                    run = subprocess.run(
                        [bash, "--noprofile", "--norc", "-c", command, "progress",
                         (DIRECTORY / "ci-progress.sh").as_posix()], cwd=work, env=env,
                        capture_output=True, timeout=10, check=False,
                    )
                self.assertEqual(status, run.returncode)
                self.assertEqual(b"", run.stdout)
                if output == "closed":
                    self.assertEqual(b"", run.stderr)
                    continue
                self.assertIn(b"::notice title=CIProgress::CI_PROGRESS area=scope event=start stage=instrumentation", run.stderr)
                self.assertIn(b"limit_s=260", run.stderr)
                self.assertEqual(interrupted == "no", b"event=finish-pass stage=run" in run.stderr)
                self.assertNotIn(b"event=failure", run.stderr)


    def test_extended_instrumentation_keeps_distinct_process_and_capture_failures(self):
        bash = os.environ.get("RECOVERY_TEST_BASH") or shutil.which("bash") or "bash"
        launcher = (DIRECTORY / "test-diagnostics-on-emulator.sh").read_text(encoding="utf-8")
        _, anchor, rest = launcher.partition("  extended_limit=540\n")
        block, end, _ = rest.partition("  long_dial_pipeline_completed=true\n")
        self.assertTrue(anchor and end)
        preamble = r"""
set -euo pipefail
source .github/scripts/ci-progress.sh
ci_runner_transition() { ci_progress extended start "$@"; }
ci_runner_fail() { ci_progress extended failure "$@"; }
ci_runner_progress() { ci_progress extended "$@"; }
timeout() { printf '%s\n' synthetic; return "$MOCK_INSTRUMENT"; }
tr() { cat; return "$MOCK_TR"; }
tee() { cat; return "$MOCK_TEE"; }
adb=synthetic serial=synthetic log_dir=.
held_tcp_port=synthetic counter_port=synthetic fixture_transport_host=synthetic
tcp_read_pair_enabled=false repeated_origin_args=() long_dial_args=()
"""
        for instrument, tr, tee, status, failure, secondary in (
            (1, 0, 0, 1, "instrumentation", False),
            (124, 0, 0, 124, "instrumentation", False),
            (0, 0, 37, 37, "capture", False),
            (1, 0, 37, 37, "instrumentation", True),
            (0, 39, 0, 39, "capture", False),
            (0, 0, 0, 0, None, False),
        ):
            with self.subTest(instrument=instrument, tr=tr, tee=tee), tempfile.TemporaryDirectory() as directory:
                work = Path(directory)
                helper = work / ".github/scripts/ci-progress.sh"
                helper.parent.mkdir(parents=True)
                shutil.copyfile(DIRECTORY / helper.name, helper)
                env = {**os.environ, "GITHUB_ACTIONS": "true", "ADPI_CI_PROGRESS_CHECKS": "false",
                       "MOCK_INSTRUMENT": str(instrument), "MOCK_TR": str(tr), "MOCK_TEE": str(tee)}
                env.pop("BASH_ENV", None)
                run = subprocess.run([bash, "--noprofile", "--norc"], input=(preamble + anchor + block).encode("utf-8"),
                                     cwd=work, env=env, capture_output=True, timeout=10, check=False)
                lines = run.stderr.decode("ascii").splitlines()
                self.assertEqual(status, run.returncode, lines)
                self.assertEqual([f"stage={failure}"] if failure else [],
                                 [line.split()[3] for line in lines if "event=failure" in line])
                self.assertEqual(secondary, any("event=secondary stage=capture" in line for line in lines))
                self.assertFalse(any("event=interrupted" in line for line in lines))

    def test_extended_status_report_failure_preserves_d01_handoff(self):
        bash = os.environ.get("RECOVERY_TEST_BASH") or shutil.which("bash") or "bash"
        runner = (DIRECTORY / "test-diagnostics-on-emulator.sh").read_text(encoding="utf-8")
        setup, final_trap, _ = runner.partition("\ntrap cleanup EXIT\n")
        self.assertTrue(final_trap)
        # Install the real EXIT handler without starting Android. Only the idle probe is stubbed.
        body = setup + final_trap + (
            'bash() {\n'
            '  [[ "$#" == 2 && "$1" == .github/scripts/check-d01-runner-idle.sh && '
            '"$2" == --wait-for-extended-serial ]] || return 99\n'
            '  printf "%s\\n" "$MOCK_IDLE"\n'
            '  [[ "$MOCK_IDLE" == adb-absent ]]\n'
            '}\n'
            'exit "$MOCK_EXIT"\n'
        )
        for status, report_blocked, idle in (
            (42, False, "adb-absent"),
            (42, True, "adb-absent"),
            (42, True, "listeners"),
            (0, False, "adb-absent"),
            (0, True, "listeners"),
        ):
            with self.subTest(status=status, report_blocked=report_blocked, idle=idle), \
                    tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                helper = root / ".github/scripts/ci-progress.sh"
                helper.parent.mkdir(parents=True)
                shutil.copyfile(DIRECTORY / helper.name, helper)
                handoff = root / "handoff"
                handoff.mkdir()
                report = root / "tun-ci-extended/status.txt"
                if report_blocked:
                    report.mkdir(parents=True)
                env = {
                    **os.environ, "GITHUB_ACTIONS": "false", "ANDROID_HOME": "./sdk",
                    "RUNNER_TEMP": ".", "D01_HANDOFF": "./handoff",
                    "MOCK_EXIT": str(status), "MOCK_IDLE": idle,
                }
                env.pop("BASH_ENV", None)
                process = subprocess.run(
                    [bash, "--noprofile", "--norc", "-s", "--", "--extended"],
                    input=body.encode("utf-8"), cwd=root, env=env, capture_output=True,
                    timeout=10, check=False,
                )
                self.assertEqual(status, process.returncode, process.stderr)
                terminal = "finish-fail" if status else "finish-pass" if idle == "adb-absent" else "finish-incomplete"
                events = process.stderr.decode("utf-8", errors="replace")
                self.assertIn(f"area=extended event={terminal} stage=run", events)
                if idle != "adb-absent":
                    self.assertNotIn("area=extended event=finish-pass stage=run", events)
                receipt = handoff / "extended-teardown"
                stage = handoff / "extended-teardown-stage"
                if idle == "adb-absent":
                    self.assertEqual(
                        f"serial=emulator-5556\nemulatorPid=none\nfixturePid=none\n"
                        f"extendedExit={status}\nadb=adb-absent\n",
                        receipt.read_text(encoding="utf-8"),
                    )
                    self.assertFalse(stage.exists())
                else:
                    self.assertFalse(receipt.exists())
                    self.assertEqual("listeners\n", stage.read_text(encoding="utf-8"))
                if status and not report_blocked:
                    self.assertEqual(f"Код выхода шага: {status}\n", report.read_text(encoding="utf-8"))

    def test_basic_preflight_reports_existing_results_before_runner_starts(self):
        bash = os.environ.get("RECOVERY_TEST_BASH") or shutil.which("bash") or "bash"
        workflow = (ROOT / ".github/workflows/android-build.yml").read_text(encoding="utf-8")
        step = workflow.split("        id: device_tests\n", 1)[1].split("\n      - name:", 1)[0]
        commands = step.split("        run: |\n", 1)[1]
        checkout_probe = 'git() { printf "%s\\n" "$MOCK_CHECKOUT"; }\n'
        trusted = "a" * 40
        markers = ["Android CI failure phase=setup", "Basic failure stage=unknown"]
        env = {**os.environ, "GITHUB_ACTIONS": "true", "GITHUB_SHA": trusted}
        env.pop("BASH_ENV", None)
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            fake_runner = work / ".github/scripts/test-diagnostics-on-emulator.sh"
            fake_runner.parent.mkdir(parents=True)
            shutil.copyfile(DIRECTORY / "ci-progress.sh", fake_runner.with_name("ci-progress.sh"))
            fake_runner.write_text('printf "runner started\\n"\nexit "$MOCK_EXIT"\n', encoding="utf-8", newline="\n")
            results = work / "app/build/outputs/androidTest-results/connected"
            results.parent.mkdir(parents=True)
            step_output = work / "step-output"
            env["GITHUB_OUTPUT"] = step_output.as_posix()
            for stale, checkout, runner_exit, status, expected in (
                (False, trusted, 0, 0, []),
                (False, trusted, 42, 42, []),
                (True, trusted, 0, 1, markers),
                (True, "b" * 40, 0, 1, []),
            ):
                with self.subTest(stale=stale, trusted=checkout == trusted, runner_exit=runner_exit):
                    if stale:
                        results.mkdir(exist_ok=True)
                    step_output.write_bytes(b"")
                    process = subprocess.run(
                        [bash, "--noprofile", "--norc", "-e", "-c", checkout_probe + commands],
                        cwd=work, env={**env, "MOCK_CHECKOUT": checkout, "MOCK_EXIT": str(runner_exit)},
                        capture_output=True, text=True, encoding="utf-8", timeout=10, check=False,
                    )
                    self.assertEqual(status, process.returncode, process.stderr)
                    self.assertEqual("" if stale else "runner started\n", process.stdout)
                    messages = process.stderr.splitlines()
                    self.assertEqual(expected, [line for line in messages
                                                if not line.startswith(("CI_PROGRESS ", "::notice title=CIProgress::"))])
                    self.assertEqual(stale, any(line.startswith("CI_PROGRESS area=basic event=failure stage=dispatch ")
                                                for line in messages))
                    self.assertEqual(not stale, any(line.startswith("CI_PROGRESS area=basic event=done stage=dispatch ")
                                                    for line in messages))
                    expected_output = b"basic_failure_phase=setup\n" if expected else b""
                    self.assertEqual(expected_output, step_output.read_bytes())


class RecoveryHostTest(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env = {**os.environ, "ANDROID_HOME": self.directory.as_posix(),
                    "RECOVERY_TEST_STATE": self.directory.as_posix(),
                    "RECOVERY_TEST_HARNESS": Path(__file__).resolve().as_posix(),
                    "RECOVERY_TEST_PYTHON": Path(sys.executable).as_posix(),
                    "PYTHONDONTWRITEBYTECODE": "1"}
        bin_dir = self.directory / "bin"
        adb_dir = self.directory / "platform-tools"
        bin_dir.mkdir()
        adb_dir.mkdir()
        self.env["PATH"] = str(bin_dir) + os.pathsep + os.environ["PATH"]
        self.write_executable(bin_dir / "python3", 'exec "$RECOVERY_TEST_PYTHON" "$@"')
        self.write_executable(bin_dir / "sleep", 'exec "$RECOVERY_TEST_PYTHON" -c "import time; time.sleep(0.03)"')
        self.write_executable(adb_dir / "adb", 'exec python3 "$RECOVERY_TEST_HARNESS" --adb "$@"')

    def write_executable(self, file, body):
        file.write_text("#!/usr/bin/env bash\n" + body + "\n", encoding="utf-8", newline="\n")
        file.chmod(0o755)

    def run_experiment(self, behavior):
        bash = os.environ.get("RECOVERY_TEST_BASH") or shutil.which("bash") or "bash"
        return subprocess.run(
            [bash, ".github/scripts/test-vpn-process-recovery.sh", "emulator-5554", (self.directory / "logs").as_posix()],
            env={**self.env, "RECOVERY_TEST_BEHAVIOR": behavior}, cwd=ROOT,
            capture_output=True, text=True, encoding="utf-8", timeout=50, check=False,
        )

    def assert_failure(self, behavior, message, killed=False, clean=True):
        process = self.run_experiment(behavior)
        self.assertNotEqual(0, process.returncode, process.stdout + process.stderr)
        self.assertIn(message, process.stderr)
        self.assertFalse((self.directory / "logs" / "result.json").exists())
        self.assertEqual(killed, (self.directory / "signal").exists())
        if clean:
            self.assertFalse((self.directory / "process").exists())
            self.assertTrue((self.directory / "logs" / "final-addresses.txt").is_file())

    def test_first_and_repeated_success_ignore_stale_ready_and_leave_no_route(self):
        tokens = set()
        for _ in range(2):
            process = self.run_experiment("success")
            self.assertEqual(0, process.returncode, process.stdout + process.stderr)
            report = json.loads((self.directory / "logs" / "result.json").read_text())
            self.assertTrue(report["passed"])
            self.assertEqual(SESSION, report["sessionId"])
            self.assertEqual(int(PID), report["pid"])
            tokens.add(report["runId"])
            self.assertFalse((self.directory / "process").exists())
            self.assertEqual("", (self.directory / "logs" / "final-addresses.txt").read_text().strip())
        self.assertEqual(2, len(tokens))

    def test_stale_ready_alone_times_out_without_killing(self):
        self.assert_failure("no-ready", "Истёк срок")

    def test_duplicate_matching_ready_is_rejected(self):
        self.assert_failure("duplicate", "Повтор READY")

    def test_malformed_session_is_rejected(self):
        self.assert_failure("invalid-session", "Готовность не подтверждена")

    def test_pid_mismatch_is_rejected_and_cleanup_runs(self):
        self.assert_failure("wrong-pid", "PID из READY")

    def test_active_marker_must_match_the_session(self):
        self.assert_failure("wrong-marker", "не соответствует сеансу")

    def test_premature_setup_exit_is_rejected(self):
        self.assert_failure("early-exit", "завершился до SIGKILL")

    def test_terminal_runner_is_rejected_even_if_adb_is_still_running(self):
        self.assert_failure("terminal-early", "завершился до SIGKILL")

    def test_adb_error_after_vpn_start_still_cleans_up(self):
        self.assert_failure("marker-io-error", "Не удалось прочитать")

    def test_runner_failure_after_sigkill_still_cleans_up(self):
        self.assert_failure("after-kill", "Android-прогон не подтверждён", killed=True)

    def test_timeout_after_sigkill_still_cleans_up(self):
        self.assert_failure("recovery-timeout", "", killed=True)

    def test_cleanup_failure_prevents_publishing_success(self):
        self.assert_failure("cleanup-error", "Не подтверждена очистка", killed=True, clean=False)

    def test_non_avd_is_rejected_before_start(self):
        self.assert_failure("not-avd", "", clean=False)
        self.assertFalse((self.directory / "process").exists())
        commands = (self.directory / "adb.log").read_text().splitlines()
        self.assertEqual([["shell", "getprop", "ro.kernel.qemu"]], [json.loads(line) for line in commands])


class ResultValidatorTest(unittest.TestCase):
    def test_extended_verifier_distinguishes_junit_from_test_result(self):
        write = results.write_junit
        normal = protocol(results.SUITE, results.TESTS)
        for status, operation, kind, target in (
            (-2, "unchanged", "test-result", "pass"),
            (-3, "unchanged", "test-result", "pass"),
            (-2, "unchanged", "test-result", "non-pass"),
            (-3, "unchanged", "test-result", "non-pass"),
            (0, "malformed-xml", "junit-xml", None),
            (0, "wrong-test-catalog", "junit-xml", None),
            (-2, "wrong-test-catalog", "junit-xml", None),
            (-2, "wrong-outcome-counts", "junit-xml", None),
            (-2, "wrong-case-outcome", "junit-xml", None),
            (-2, "cleared-outcomes", "junit-xml", None),
            (0, "missing-junit", "io", None),
        ):
            with self.subTest(status=status, operation=operation, target=target), tempfile.TemporaryDirectory() as directory:
                work = Path(directory)
                stream = work / "instrumentation"
                text = normal
                if status:
                    method = results.LONG_DIAL_METHOD if target == "non-pass" else min(results.TESTS)
                    success = f"INSTRUMENTATION_STATUS: test={method}\nINSTRUMENTATION_STATUS_CODE: 0\n"
                    rejected = f"INSTRUMENTATION_STATUS: test={method}\nINSTRUMENTATION_STATUS_CODE: {status}\n"
                    text = text.replace(success, rejected, 1)
                    self.assertNotEqual(normal, text)
                if status == -2:
                    text = text.replace("OK (8 tests)", "FAILURES!!!")
                stream.write_text(text, encoding="utf-8")
                junit = work / "junit.xml"
                result = work / "result.json"
                step_output_path = work / "step-output"

                def write_and_observe(path, *args):
                    write(path, *args)
                    if operation == "unchanged":
                        return
                    if operation == "malformed-xml":
                        path.write_bytes(b"<")
                        return
                    if operation == "missing-junit":
                        path.unlink()
                        return
                    tree = ET.parse(path)
                    suite = tree.getroot()
                    if operation == "wrong-test-catalog":
                        suite.set("tests", "9")
                    elif operation == "wrong-outcome-counts":
                        suite.set("failures", "2")
                    elif operation == "wrong-case-outcome":
                        first, *others = suite.findall("testcase")
                        outcome = first[0]
                        first.remove(outcome)
                        others[-1].append(outcome)
                    elif operation == "cleared-outcomes":
                        suite.set("failures", "0")
                        for case in suite.findall("testcase"):
                            for outcome in list(case):
                                case.remove(outcome)
                    tree.write(path, encoding="utf-8")

                argv = [".github/scripts/verify-extended-transport-results.py", str(stream), str(junit), str(result)]
                with mock.patch.object(results, "write_junit", write_and_observe), \
                        mock.patch.object(sys, "argv", argv), \
                        mock.patch.dict(os.environ, {"ADAPTIVE_EXTENDED_VERIFIER_OUTPUT": str(step_output_path)}), \
                        mock.patch("sys.stderr"), self.assertRaises(SystemExit) as failure:
                    results.main()
                self.assertEqual(1, failure.exception.code)
                self.assertFalse(result.exists())
                expected = f"extended_verifier_failure={kind}\n"
                if target is not None:
                    expected += f"extended_target_result={target}\n"
                self.assertEqual(expected, step_output_path.read_text(encoding="ascii"))
    def test_connected_failure_kind_uses_only_complete_consistent_junit(self):
        names = sorted(baseline.selected_methods())
        first_export, second_export = sorted(baseline.EXPORT_CHANGE_CASES)
        old_export = (baseline.PACKAGE + "BuildAndDiagnosticsUiTest"
                      + "#individualErrorUsesTheSameExportActionsAndReturnsToItsReportOnCancel")
        other = next(name for name in names if name not in baseline.EXPORT_CHANGE_CASES and name != old_export)
        details = {
            "first-export": {first_export: "failure"},
            "second-export": {second_export: "failure"},
            "export-error": {first_export: "error"},
            "export-mixed": {first_export: "failure", second_export: "error"},
            "other-export": {old_export: "failure"},
            "other-mixed": {old_export: "failure", other: "error"},
            "both-failure": {first_export: "failure", old_export: "failure"},
            "both-error": {first_export: "error", old_export: "error"},
            "both-mixed": {first_export: "failure", old_export: "error"},
            "both-mixed-inverse": {first_export: "error", old_export: "failure"},
            "export-skipped-other-error": {first_export: "skipped", old_export: "error"},
            "other-skipped-export-failure": {first_export: "failure", old_export: "skipped"},
        }

        def report(case):
            cases = list(names)
            root_case = case.startswith("root-")
            if root_case:
                root = ET.Element("testsuites")
            outcome = {"failure": "failure", "error": "error", "skipped": "skipped",
                       "conflict": "failure", "partial": "failure", "duplicate": "failure"}.get(case)
            if root_case:
                outcome = "failure"
            if case == "partial":
                cases.pop()
            if case == "duplicate":
                cases[-1] = cases[0]
            statuses = details.get(case, {other: outcome} if outcome else {})
            outcomes = list(statuses.values())
            suite = ET.Element("testsuite", tests=str(len(cases)),
                               failures=str(outcomes.count("failure") if case != "conflict" else 0),
                               errors=str(outcomes.count("error")), skipped=str(outcomes.count("skipped")))
            for name in cases:
                klass, method = name.split("#")
                node = ET.SubElement(suite, "testcase", classname=klass, name=method)
                if name in statuses:
                    ET.SubElement(node, statuses[name], message="synthetic-detail").text = "synthetic-trace"
            if root_case:
                second_suite = ET.SubElement(root, "testsuite", tests="1", failures="0", errors="0", skipped="0")
                last_case = suite[-1]
                suite.remove(last_case)
                second_suite.append(last_case)
                suite.set("tests", str(len(cases) - 1))
                root.append(suite)
                if case != "root-absent":
                    root.attrib.update(tests=str(len(cases)), failures="1", errors="0", skipped="0")
                    key = case.removeprefix("root-")
                    if key in root.attrib:
                        root.set(key, str(int(root.get(key)) + 1))
                return ET.tostring(root, encoding="utf-8")
            return ET.tostring(suite, encoding="utf-8")

        for case, expected in (
            ("absent", b"no-junit\n"), ("empty", b"no-junit\n"), ("success", b""),
            ("failure", b"junit-test-failed-other-failure\n"), ("error", b"junit-test-failed-other-error\n"), ("skipped", b""),
            ("partial", b""), ("duplicate", b""), ("conflict", b""), ("malformed", b""),
            ("oversize", b""), ("other-file", b"no-junit\n"), ("path-is-file", b""),
            ("root-absent", b"junit-test-failed-other-failure\n"), ("root-matched", b"junit-test-failed-other-failure\n"),
            ("root-tests", b""), ("root-failures", b""), ("root-errors", b""), ("root-skipped", b""),
            ("first-export", b"junit-test-failed-export-failure\n"),
            ("second-export", b"junit-test-failed-export-failure\n"),
            ("export-error", b"junit-test-failed-export-error\n"),
            ("export-mixed", b"junit-test-failed-export-mixed\n"),
            ("other-export", b"junit-test-failed-other-failure\n"),
            ("other-mixed", b"junit-test-failed-other-mixed\n"),
            ("both-failure", b"junit-test-failed-both-failure\n"),
            ("both-error", b"junit-test-failed-both-error\n"),
            ("both-mixed", b"junit-test-failed-both-mixed\n"),
            ("both-mixed-inverse", b"junit-test-failed-both-mixed\n"),
            ("export-skipped-other-error", b"junit-test-failed-other-error\n"),
            ("other-skipped-export-failure", b"junit-test-failed-export-failure\n"),
        ):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / "connected"
                if case == "path-is-file":
                    root.touch()
                elif case != "absent":
                    root.mkdir()
                    if case == "other-file":
                        (root / "unrelated.xml").write_bytes(b"synthetic-payload")
                    elif case != "empty":
                        contents = {"malformed": b"<testsuite", "oversize": b" " * (4 * 1024 * 1024 + 1)}
                        (root / "TEST-synthetic.xml").write_bytes(contents.get(case) or report(case))
                run = subprocess.run(
                    [sys.executable, "-B", str(DIRECTORY / "verify-android-test-results.py"),
                     "--connected-failure-kind", str(root)],
                    capture_output=True, timeout=10, check=False,
                )
                self.assertEqual(0, run.returncode)
                self.assertEqual(expected, run.stdout.replace(b"\r\n", b"\n"))
                self.assertEqual(b"", run.stderr)

    def test_extended_verifier_projects_only_the_failed_stage(self):
        def rejects_case(text):
            return text.replace("INSTRUMENTATION_STATUS_CODE: 0\n",
                                "INSTRUMENTATION_STATUS_CODE: -2\n", 1).replace("OK (8 tests)", "FAILURES!!!")

        normal = protocol(results.SUITE, results.TESTS)
        for case, contents, flags, expected_status, expected_kind in (
            ("success", normal, (), 0, None),
            ("unreadable-input", None, (), 1, "io"),
            ("unwritable-output", normal, (), 1, "io"),
            ("truncated-protocol", "INSTRUMENTATION_STATUS: current=1\n", (), 1, "protocol"),
            ("runner-interrupted", "INSTRUMENTATION_ABORTED: stopped\n", (), 1, "interrupted"),
            ("runner-rejected", "INSTRUMENTATION_FAILED: Unable to find instrumentation info\n",
             (), 1, "protocol"),
            ("runner-invalid-abort", "INSTRUMENTATION_ABORTED: \0\n", (), 1, "protocol"),
            ("runner-non-lf-abort", "INSTRUMENTATION_ABORTED: stopped\v\n", (), 1, "protocol"),
            ("runner-empty-abort", "INSTRUMENTATION_ABORTED: \n", (), 1, "protocol"),
            ("runner-abort-conflict", "INSTRUMENTATION_ABORTED: stopped\nINSTRUMENTATION_CODE: -1\n",
             (), 1, "protocol"),
            ("runner-abort-inside-bundle", "INSTRUMENTATION_STATUS: id=AndroidJUnitRunner\n"
             "INSTRUMENTATION_ABORTED: stopped\n", (), 1, "protocol"),
            ("invalid-encoding", b"\xff\n", (), 1, "protocol"),
            ("test-failure", rejects_case(normal), (), 1, "test-result"),
            ("unwritable-carrier", rejects_case(normal), (), 1, None),
            ("scope", "", ("--application-scope-fixture", "unused-fixture",
                           "--application-scope-uid", "unused-uid"), 1, None),
            ("d01", "", ("--d01",), 1, None),
            ("saf", "", ("--saf-fixture",), 1, None),
            ("process-recovery", "", ("--process-recovery",), 1, None),
        ):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                work = Path(directory)
                source = work / "instrumentation"
                if isinstance(contents, str):
                    source.write_text(contents, encoding="utf-8")
                elif contents is not None:
                    source.write_bytes(contents)
                artifact = work / "output.json"
                if case == "unwritable-output":
                    artifact = work / "absent-directory" / "output.json"
                step_output_path = work / "step-output"
                step_output_path.touch()
                channel = work if case == "unwritable-carrier" else step_output_path
                output = subprocess.run(
                    [sys.executable, DIRECTORY / "verify-extended-transport-results.py",
                     *flags, source, work / "junit.xml", artifact],
                    env={**os.environ, "ADAPTIVE_EXTENDED_VERIFIER_OUTPUT": str(channel)},
                    capture_output=True, timeout=10, check=False,
                )
                self.assertEqual(expected_status, output.returncode, output.stderr)
                expected = f"extended_verifier_failure={expected_kind}\n".encode() if expected_kind else b""
                if expected_kind == "test-result":
                    expected += b"extended_target_result=pass\n"
                self.assertEqual(expected, step_output_path.read_bytes())

    def test_extended_observer_reports_only_fresh_framed_events_before_terminal(self):
        methods = list(results.EXTENDED_CASES.values())

        def frame(current, status, method):
            data = [
                f"INSTRUMENTATION_STATUS: class={results.SUITE}",
                f"INSTRUMENTATION_STATUS: current={current}",
                "INSTRUMENTATION_STATUS: id=AndroidJUnitRunner",
                f"INSTRUMENTATION_STATUS: numtests={len(methods)}",
                "INSTRUMENTATION_STATUS: stream=" + ("." if status == 0 else ""),
            ]
            if current == status == 1:
                data.append(f"{results.SUITE}:")
            data.extend((f"INSTRUMENTATION_STATUS: test={method}", f"INSTRUMENTATION_STATUS_CODE: {status}"))
            return data

        with tempfile.TemporaryDirectory() as directory:
            capture = Path(directory) / "fresh"
            env = {**os.environ, "ADAPTIVE_EXTENDED_RESULTS": "checks"}
            command = [sys.executable, "-B", str(DIRECTORY / "verify-extended-transport-results.py"),
                       "--observe-extended", "--observe-limit", "8", str(capture)]
            published = queue.Queue()
            with subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
                def collect():
                    for line in process.stdout:
                        published.put(line)

                reader = threading.Thread(target=collect, daemon=True)
                reader.start()
                try:
                    capture.write_bytes(("\n".join(frame(1, 1, methods[0])) + "\n").encode("ascii"))
                    self.assertRegex(published.get(timeout=5), rb"^::notice title=CIProgress::CI_PROGRESS area=extended event=start stage=E01 elapsed_s=[0-9]+\n$")
                    self.assertIsNone(process.poll())
                    with capture.open("ab") as stream:
                        stream.write(("\n".join(frame(1, 0, methods[0]) + frame(2, 1, methods[1])) + "\n").encode("ascii"))
                    self.assertIn(b"event=start stage=E02", published.get(timeout=5))
                finally:
                    process.terminate()
                    process.wait(timeout=5)
                    reader.join(timeout=5)
                self.assertTrue(published.empty())
                self.assertIn(b"event=returned stage=E01", process.stderr.read())

        for malformed in (
            ["INSTRUMENTATION_STATUS: stack=untrusted"] + frame(1, 1, methods[0]),
            frame(1, 1, methods[0])[:3] + frame(1, 1, methods[0]),
            frame(1, 1, "foreign-scenario"),
        ):
            emitted = []
            with self.assertRaises(ValueError):
                results.read_protocol_lines(malformed, results.SUITE, results.TESTS,
                                            progress=lambda *event: emitted.append(event))
            self.assertEqual([], emitted)

    def test_scope_verification_reports_only_the_confirmed_operation(self):
        normal = protocol(results.APPLICATION_SCOPE_SUITE, results.APPLICATION_SCOPE_TESTS)
        failed = (normal.replace("INSTRUMENTATION_STATUS_CODE: 0\n", "INSTRUMENTATION_STATUS_CODE: -2\n", 1)
                  .replace("OK (2 tests)", "FAILURES!!!\nTests run: 2,  Failures: 1"))
        skipped = normal.replace("INSTRUMENTATION_STATUS_CODE: 0\n", "INSTRUMENTATION_STATUS_CODE: -3\n", 1)
        fixture = "".join(
            "TCP_EVENT " + json.dumps({"attempt": attempt, "connection": attempt + 1, "event": event,
                                       "fixture": "echo", "error": None, "payloadReceived": 2048, "sent": 2048}) + "\n"
            for attempt in (0, 1) for event in ("handler-start", "first-read", "finish")
        )
        uid = "UID_SCOPE counts=1,1,1,1,0,0,0,0\n"
        for stream, trace, uid_receipt, expected in (
            (normal, fixture, uid, None),
            (failed, fixture, uid, "test-result"),
            (skipped, fixture, uid, "tests-incomplete"),
            (failed.replace("Failures: 1", "Failures: 2"), fixture, uid, "junit-xml"),
            (normal.rsplit("INSTRUMENTATION_CODE:", 1)[0], fixture, uid, "protocol-incomplete"),
            (normal.replace("INSTRUMENTATION_STATUS: current=1", "INSTRUMENTATION_STATUS: current=0", 1),
             fixture, uid, "protocol"),
            ("INSTRUMENTATION_ABORTED: stopped\n", fixture, uid, "interrupted"),
            (normal, "", uid, "fixture-evidence\ntest-outcome=passed"),
            (failed, "", uid, "fixture-evidence\ntest-outcome=failed"),
            (failed.replace("Failures: 1", "Failures: 2"), "", uid, "fixture-evidence"),
            (normal, fixture, "UID_SCOPE counts=1,1,1,1,1,0,0,0\n", "uid-evidence\ntest-outcome=passed"),
            (failed, fixture, "", "uid-evidence\ntest-outcome=failed"),
        ):
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as directory:
                work = Path(directory)
                input_paths = [work / name for name in ("fixture", "uid", "instrumentation")]
                for path, text in zip(input_paths, (trace, uid_receipt, stream)):
                    path.write_bytes(text.encode("ascii"))
                receipt = work / "scope-failure-stage"
                env = {**os.environ, "ADAPTIVE_SCOPE_VERIFICATION_OUTPUT": str(receipt)}
                run = subprocess.run([sys.executable, "-B", str(DIRECTORY / "verify-extended-transport-results.py"),
                                      "--application-scope-fixture", str(input_paths[0]), "--application-scope-uid",
                                      str(input_paths[1]), str(input_paths[2]), str(work / "junit.xml"), str(work / "result.json")],
                                     env=env, capture_output=True, timeout=10, check=False)
                self.assertEqual(1 if expected else 0, run.returncode)
                self.assertEqual(f"verification-{expected}\n".encode("ascii") if expected else None,
                                 receipt.read_bytes() if receipt.exists() else None)
                self.assertEqual(not expected, (work / "result.json").is_file())
        with tempfile.TemporaryDirectory() as directory:
            receipt = Path(directory) / "scope-failure-stage"
            receipt.write_bytes(b"existing\n")
            with mock.patch.dict(os.environ, {"ADAPTIVE_SCOPE_VERIFICATION_OUTPUT": str(receipt)}):
                results.record_scope_verification_failure("uid-evidence")
            self.assertEqual(b"existing\n", receipt.read_bytes())

    def test_extended_case_evidence_requires_a_complete_consistent_result(self):
        kotlin = ROOT / "app/src/androidTest/kotlin/org/adaptivedpi/android/ExtendedTunTransportInstrumentedTest.kt"
        imports = kotlin.read_text(encoding="utf-8")
        declared = set(re.findall(r"(?m)^\s*@Test(?:\([^\n]*\))?\s+fun\s+(\w+)\(", imports))
        self.assertEqual(declared, results.TESTS)
        self.assertEqual(len(declared), len(results.EXTENDED_CASES))
        self.assertEqual([f"E{i:02}" for i in range(1, len(declared) + 1)], list(results.EXTENDED_CASES))

        normal = protocol(results.SUITE, results.TESTS)
        def statuses(outcomes):
            text = normal
            for method, status in outcomes.items():
                suffix = f"INSTRUMENTATION_STATUS: test={method}\nINSTRUMENTATION_STATUS_CODE: "
                text = text.replace(suffix + "0\n", suffix + f"{status}\n")
            failed = sum(status in (-1, -2) for status in outcomes.values())
            if failed:
                text = text.replace("OK (8 tests)", f"FAILURES!!!\nTests run: 8,  Failures: {failed}")
            return text

        def check(text, code, channel, expected, *, unwritable=False):
            with tempfile.TemporaryDirectory() as directory:
                work = Path(directory)
                stream = work / "instrumentation"
                stream.write_text(text, encoding="utf-8")
                step_output_path = str(work if unwritable else work / "step-output")
                result = subprocess.run(
                    [sys.executable, "-B", str(DIRECTORY / "verify-extended-transport-results.py"),
                     str(stream), str(work / "junit.xml"), str(work / "result.json")],
                    env={**os.environ, "ADAPTIVE_EXTENDED_RESULTS": channel,
                         "ADAPTIVE_EXTENDED_VERIFIER_OUTPUT": step_output_path},
                    capture_output=True, timeout=10, check=False,
                )
                self.assertEqual(code, result.returncode)
                markers = [line.decode("ascii") for stream in (result.stdout, result.stderr)
                           for line in stream.splitlines()
                           if line.startswith((b"::notice title=ExtendedCases::", b"CI_CASES area=extended "))]
                self.assertEqual(expected, markers)

        def marker(outcomes, prefix):
            return [prefix + " ".join(
                f"{case}={results.OUTCOMES[outcomes.get(method, 0)] or 'pass'}"
                for case, method in results.EXTENDED_CASES.items()
            )]

        checks = "::notice title=ExtendedCases::"
        for method in results.TESTS:
            with self.subTest(method=method):
                outcome = {method: -2}
                check(statuses(outcome), 1, "checks", marker(outcome, checks))
        mixed = dict(zip(results.EXTENDED_CASES.values(), (-2, -1, 0, -3, -4, 0, 0, 0)))
        check(statuses(mixed), 1, "checks", marker(mixed, checks), unwritable=True)
        check(normal, 0, "local", marker({}, "CI_CASES area=extended "))
        check(statuses(mixed).split("INSTRUMENTATION_CODE:", 1)[0], 1, "checks", [])
        check(statuses(mixed).replace("Failures: 2", "Failures: 1"), 1, "checks", [])
        check(statuses(mixed), 1, "", [])


    def test_extended_e03_projects_only_a_confirmed_primary_operation(self):
        operation_marker = "org.adaptivedpi.android.FullyIdleTcpOperationEvidence"
        timeout_marker = "org.adaptivedpi.android.FullyIdleTcpTimeoutEvidence"
        dial = f"\tSuppressed: {operation_marker}: operation=DIAL"
        cleanup = f"\tSuppressed: {operation_marker}: operation=CLEANUP"
        release = f"\tSuppressed: {timeout_marker}: phase=idleReleased"
        cleanup_wait = f"\tSuppressed: {timeout_marker}: phase=sessionIdle"
        coroutine = "kotlinx.coroutines.TimeoutCancellationException"

        def terminal(*markers, outer="java.lang.AssertionError", summary_markers=None, other_failure=False):
            suite, target = results.SUITE, results.LONG_DIAL_METHOD
            texts = []
            failures = []
            for index, method in enumerate(results.EXTENDED_CASES.values(), 1):
                header = (f"INSTRUMENTATION_STATUS: class={suite}\n"
                          f"INSTRUMENTATION_STATUS: current={index}\n"
                          "INSTRUMENTATION_STATUS: id=AndroidJUnitRunner\n"
                          f"INSTRUMENTATION_STATUS: numtests={len(results.TESTS)}\n")
                footer = f"INSTRUMENTATION_STATUS: test={method}\nINSTRUMENTATION_STATUS_CODE: "
                first_stream = f"{suite}:\n" if index == 1 else ""
                texts.append(header + "INSTRUMENTATION_STATUS: stream=\n" + first_stream + footer + "1\n")
                if method == target or (other_failure and index == 1):
                    heading = f"{outer}: synthetic message\n\tat sample.ExceptionOrigin.fixture(Test.kt:1)"
                    body = "\n".join((heading, *markers))
                    summary = body if summary_markers is None else "\n".join((heading, *summary_markers))
                    texts.append(header + f"INSTRUMENTATION_STATUS: stack={body}\n\n"
                                 f"INSTRUMENTATION_STATUS: stream=\nError in {method}({suite}):\n{body}\n\n"
                                 + footer + "-2\n")
                    failures.append(f"{method}({suite})\n{summary}\n\n")
                else:
                    texts.append(header + "INSTRUMENTATION_STATUS: stream=.\n" + footer + "0\n")
            failure_count = len(failures)
            summary = "There was 1 failure" if failure_count == 1 else f"There were {failure_count} failures"
            texts.append(f"INSTRUMENTATION_RESULT: stream=\n\nTime: 1.0\n{summary}:\n")
            texts.extend(f"{number}) {failure}" for number, failure in enumerate(failures, 1))
            texts.append(f"FAILURES!!!\nTests run: {len(results.TESTS)},  Failures: {failure_count}\n\n"
                         "INSTRUMENTATION_CODE: -1\n")
            return "".join(texts)

        read = f"\tSuppressed: {operation_marker}: operation=IDLE_READ"
        window = f"\tSuppressed: {operation_marker}: operation=IDLE_WINDOW"
        for label, source, phase, expected_operation in (
            ("dial", terminal(dial), "test-result", "dial"),
            ("echo", terminal(f"\tSuppressed: {operation_marker}: operation=ECHO"), "test-result", "echo"),
            ("same terminal, socket read", terminal(read), "test-result", "idle-read"),
            ("same terminal, elapsed window", terminal(window), "test-result", "idle-window"),
            ("Slot52 timeout", terminal(release, outer=coroutine), "test-result", "idle-release"),
            ("primary cleanup", terminal(cleanup), "test-result", "cleanup"),
            ("compatible cleanup markers", terminal(cleanup_wait, cleanup, outer=coroutine),
             "test-result", "cleanup"),
            ("no marker", terminal(), "test-result", None),
            ("unsupported timeout outer", terminal(release), "test-result", None),
            ("multiple failures", terminal(dial, other_failure=True), "test-result", None),
            ("duplicate marker", terminal(dial, dial), "test-result", None),
            ("conflicting markers", terminal(release, cleanup, outer=coroutine), "test-result", None),
            ("nested cleanup", terminal("Caused by: java.io.IOException", cleanup), "test-result", None),
            ("different summary", terminal(read, summary_markers=(window,)), "test-result", None),
            ("unknown operation", terminal(f"\tSuppressed: {operation_marker}: operation=OTHER"), "test-result", None),
            ("interrupted", "INSTRUMENTATION_ABORTED: stopped\n", "interrupted", None),
            ("no final", terminal(dial).removesuffix("INSTRUMENTATION_CODE: -1\n"), "protocol", None),
            ("success", protocol(results.SUITE, results.TESTS), None, None),
        ):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as directory:
                work = Path(directory)
                capture = work / "capture"
                capture.write_text(source, encoding="utf-8")
                receipt = work / "step-output"
                run = subprocess.run(
                    [sys.executable, "-B", DIRECTORY / "verify-extended-transport-results.py",
                     capture, work / "junit.xml", work / "result.json"],
                    env={**os.environ, "ADAPTIVE_EXTENDED_RESULTS": "checks",
                         "ADAPTIVE_EXTENDED_VERIFIER_OUTPUT": str(receipt)},
                    capture_output=True, check=False, timeout=10,
                )
                self.assertEqual(int(phase is not None), run.returncode)
                expected = [] if phase is None else [f"::notice title=ExtendedVerification::stage={phase}"]
                if expected_operation is not None:
                    expected[0] += f" case=E03 operation={expected_operation}"
                lines = [line.decode("ascii") for line in run.stdout.splitlines()
                         if line.startswith(b"::notice title=ExtendedVerification::")]
                self.assertEqual(expected, lines)
                if phase == "test-result":
                    self.assertEqual("extended_verifier_failure=test-result\nextended_target_result=non-pass\n",
                                     receipt.read_text(encoding="ascii"))
                self.assertNotIn(b"synthetic message", run.stdout)

    def test_invalid_experiment_id_and_log_pid_are_rejected(self):
        with self.assertRaises(ValueError):
            results.read_ready(ready(OLD_RUN), "invalid-id")
        with self.assertRaises(ValueError):
            results.read_ready(ready(OLD_RUN, envelope="123"), OLD_RUN)

    def test_absent_current_record_is_distinct_from_a_match(self):
        run = str(uuid.uuid4())
        self.assertIsNone(results.read_ready(ready(OLD_RUN), run))
        self.assertEqual((PID, SESSION), results.read_ready(ready(OLD_RUN) + "\n" + ready(run), run))

    def test_preflight_requires_named_successful_tests_and_complete_runner(self):
        dex = validator("standalone_dex", "verify-test-apk-dex.py")
        apk = Path("android-test.apk")
        classes = {
            f"{dex.PACKAGE}{name};": {"Ljava/lang/Object;"} for name in dex.SELF_TARGET
        }
        trace = "Landroidx/tracing/Trace;"
        trace_impl = "Landroidx/tracing/TraceApi29Impl;"
        classes.update({
            dex.ANDROID_JUNIT_RUNNER: {dex.MONITORING_INSTRUMENTATION, trace},
            dex.MONITORING_INSTRUMENTATION: {dex.INTRINSICS},
            dex.INTRINSICS: set(),
            trace: {trace_impl},
            trace_impl: {trace},
        })
        dex.verify_self_target(apk, classes)
        for missing in (dex.INTRINSICS, dex.MONITORING_INSTRUMENTATION, trace, trace_impl):
            with self.subTest(missing=missing), self.assertRaisesRegex(ValueError, re.escape(missing)):
                dex.verify_self_target(apk, {key: refs for key, refs in classes.items() if key != missing})

        stream = protocol(results.SAF_SUITE, results.SAF_TESTS)
        statuses, _ = results.read_protocol(stream, results.SAF_SUITE, results.SAF_TESTS)
        self.assertEqual({test: 0 for test in results.SAF_TESTS}, statuses)
        for bad in (stream.removesuffix("INSTRUMENTATION_CODE: -1\n"),
                    stream.replace("OK (4 tests)", "OK (1 test)"),
                    "INSTRUMENTATION_ABORTED: Process crashed.\n",
                    stream.replace("requestedOpenAndWriteFailuresAreObservableWithoutFixtureError", "wrongTest")):
            with self.assertRaises(ValueError):
                results.read_protocol(bad, results.SAF_SUITE, results.SAF_TESTS)

    def test_baseline_requires_new_saf_regressions_and_system_consent(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            consent = path / "consent.log"
            valid_consent = protocol(baseline.CONSENT_CLASS, {baseline.CONSENT_METHOD})
            consent.write_text(valid_consent, encoding="utf-8")
            suites = ET.Element("testsuites")
            for klass, methods in {**baseline.CLASSES, baseline.DIAGNOSTICS_CLASS: baseline.DIAGNOSTICS_METHODS}.items():
                suite = ET.SubElement(suites, "testsuite")
                for method in methods:
                    ET.SubElement(suite, "testcase", classname=klass, name=method)
            report = path / "TEST-main.xml"
            ET.ElementTree(suites).write(report, encoding="utf-8")
            summary = baseline.verify(path, consent)
            self.assertEqual(52, summary["executed"])
            capture = path / "instrumentation.log"
            capture.write_text(package_protocol([tuple(case.split("#", 1)) for case in baseline.selected_methods()]),
                               encoding="utf-8")
            self.assertEqual(summary, baseline.verify_instrumentation(capture, consent))
            for field, value in (("class", "synthetic.OtherConsentClass"), ("test", "otherConsentMethod")):
                prefix = f"INSTRUMENTATION_STATUS: {field}="
                lines = valid_consent.splitlines(keepends=True)
                matches = [index for index, line in enumerate(lines) if line.startswith(prefix)]
                self.assertEqual(2, len(matches))
                lines[matches[1]] = f"{prefix}{value}\n"
                consent.write_text("".join(lines), encoding="utf-8")
                for mode, verify, input_path in (("JUnit", baseline.verify, path),
                                                 ("instrumentation", baseline.verify_instrumentation, capture)):
                    with self.subTest(field=field, mode=mode), self.assertRaises(ValueError):
                        verify(input_path, consent)
            consent.write_text(valid_consent, encoding="utf-8")
            handler_suite = next(
                item for item in suites
                if any(case.get("classname") == baseline.CALLBACK_CLASS for case in item)
            )
            handler_case = handler_suite.find(f"./testcase[@name='{baseline.CALLBACK_METHOD}']")
            handler_suite.remove(handler_case)
            ET.ElementTree(suites).write(report, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, baseline.CALLBACK_METHOD):
                baseline.verify(path, consent)
            handler_suite.append(handler_case)

            journal = next(node for node in suites if node.find("./testcase[@name='opensTheSelectedJournalEventBeyondTheFirstViewport']") is not None)
            target = journal.find("./testcase[@name='opensTheSelectedJournalEventBeyondTheFirstViewport']")
            journal.remove(target)
            ET.ElementTree(suites).write(report, encoding="utf-8")
            with self.assertRaises(ValueError) as missing:
                baseline.verify(path, consent)
            self.assertIn("opensTheSelectedJournalEventBeyondTheFirstViewport", str(missing.exception))
            journal.append(target)
            for klass, methods in baseline.LANGUAGE_CLASSES.items():
                target_suite = next(node for node in suites if node.find(f"./testcase[@classname='{klass}']") is not None)
                for method in methods:
                    target = target_suite.find(f"./testcase[@name='{method}']")
                    target_suite.remove(target)
                    ET.ElementTree(suites).write(report, encoding="utf-8")
                    with self.assertRaises(ValueError) as missing:
                        baseline.verify(path, consent)
                    self.assertIn(method, str(missing.exception))
                    target_suite.append(target)
            for method in ("appearanceSettingsPreserveUnknownFieldsAndRestoreFailedWrites",
                           "navigationAndPaneWidthFollowWindowAndFontScale"):
                owner = next(node for node in suites if node.find(f"./testcase[@name='{method}']") is not None)
                target = owner.find(f"./testcase[@name='{method}']")
                owner.remove(target)
                ET.ElementTree(suites).write(report, encoding="utf-8")
                with self.assertRaises(ValueError) as missing:
                    baseline.verify(path, consent)
                self.assertIn(method, str(missing.exception))
                owner.append(target)
            case = suite.find("./testcase[@name='lateSafResultCannotWriteOrCancelANewAttempt']")
            suite.remove(case)
            ET.ElementTree(suites).write(report, encoding="utf-8")
            with self.assertRaises(ValueError):
                baseline.verify(path, consent)
            consent.write_text("INSTRUMENTATION_ABORTED: Process crashed.\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "системного согласия"):
                baseline.verify(path, consent)


    def test_hosted_saf_distinguishes_closed_crash_from_invalid_protocol(self):
        hosted = validator("hosted_export", "verify-hosted-export-results.py")
        result = b"INSTRUMENTATION_RESULT: shortMsg=Process crashed"
        terminal = b"INSTRUMENTATION_CODE: 0\n"
        dotted = result + b".\n" + terminal
        start = (f"INSTRUMENTATION_STATUS: class={hosted.SAF_SUITE}\n"
                 f"INSTRUMENTATION_STATUS: test={hosted.SAF_METHOD}\n"
                 "INSTRUMENTATION_STATUS_CODE: 1\n").encode("ascii")
        for label, capture, kind in (
            ("bare", result + b"\n" + terminal, "process-crashed"),
            ("dotted", dotted, "process-crashed"),
            ("crlf", dotted.replace(b"\n", b"\r\n"), "process-crashed"),
            ("double punctuation", result + b"..\n" + terminal, "protocol"),
            ("missing terminal", dotted.removesuffix(terminal), "protocol"),
            ("missing final newline", dotted[:-1], "protocol"),
            ("success code", dotted.replace(terminal, b"INSTRUMENTATION_CODE: -1\n"), "protocol"),
            ("extra status", start + dotted, "protocol"),
            ("extra evidence", hosted.SAF_KEY.encode("ascii") + b"untrusted\n" + dotted, "protocol"),
        ):
            with self.subTest(label=label):
                self.assertEqual(hosted.negative_kind(capture, saf_process=True), kind)
                with self.assertRaises(ValueError):
                    hosted.verify(capture, saf_process=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--adb"]:
        sys.exit(fake_adb(sys.argv[2:]))
    unittest.main()
