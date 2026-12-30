"""Offline controls for the P1 fixture and guarded early AVD trial."""

from contextlib import nullcontext, redirect_stdout
import errno
import hashlib
from importlib.util import module_from_spec, spec_from_file_location
from io import BufferedReader, BytesIO, RawIOBase, StringIO
import json
import os
import re
from pathlib import Path, PureWindowsPath
import socket
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).with_name("fixtures")


def load(name, filename):
    spec = spec_from_file_location(name, ROOT / filename)
    result = module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


fixture = load("fixture", "scripts/transport-fixture.py")
avd = load("qwen_avd", "scripts/test-lab/qwen-avd.py")


class FixtureInput(RawIOBase):
    def __init__(self, data, error=None):
        super().__init__()
        self.data = data
        self.error = error
        self.delivered = 0

    def readable(self):
        return True

    def readinto(self, target):
        if self.data:
            chunk, self.data = self.data[:len(target)], self.data[len(target):]
            target[:len(chunk)] = chunk
            self.delivered += len(chunk)
            return len(chunk)
        if self.error is not None:
            raise self.error
        return 0


def run_long(data, *, error=None):
    source = FixtureInput(data, error)
    handler = fixture.LongTcpFixture.__new__(fixture.LongTcpFixture)
    handler.request = Mock()
    handler.wfile = BytesIO()
    with BufferedReader(source) as handler.rfile, redirect_stdout(StringIO()) as log:
        handler.handle()
    handler.request.settimeout.assert_called_once_with(85)
    events = [json.loads(line.split(" ", 1)[1]) for line in log.getvalue().splitlines()]
    return source.delivered, handler.wfile.getvalue(), events, log.getvalue()


def protocol(suite, method, code, progress=""):
    fields = {"class": f"{avd.APP}.{suite}", "test": method, "current": "1",
              "numtests": "1", "id": "AndroidJUnitRunner"}
    trace = "".join(f"INSTRUMENTATION_STATUS: {key}={value}\n" for key, value in fields.items())
    footer = "OK (1 test)\n" if code == 0 else ""
    return (f"{trace}INSTRUMENTATION_STATUS_CODE: 1\n{progress}{trace}"
            f"INSTRUMENTATION_STATUS_CODE: {code}\n"
            f"INSTRUMENTATION_RESULT: stream=\n{footer}INSTRUMENTATION_CODE: -1\n")


def log_entry(tag, message):
    return f"11-28 21:35:24.016  112   98 I {tag:<16}: {message}\n"


def interface_output(source, names):
    if source == "/proc/net/dev":
        lines = ["|".join(header) for header in avd.PROC_HEADERS]
        lines += [f"{name}: " + " ".join("0" for _ in range(16)) for name in names]
    else:
        lines = names
    return "\n".join([*lines, avd.INTERFACE_END, ""])


def observe_interfaces(results):
    report = {}

    def read(command, **_options):
        source = next(source for source in avd.INTERFACE_SOURCES if source in command[1])
        result = results[source]
        if isinstance(result, Exception):
            raise result
        if isinstance(result, tuple):
            return subprocess.CompletedProcess(command, *result)
        return subprocess.CompletedProcess(command, 0, result, "")

    return report, read


def transcript(name):
    return (FIXTURES / f"{name}.synthetic.instrumentation.txt").read_bytes()


class FakeAvd:
    """Records simulated device operations and owns only trial packages."""

    def __init__(self, *, outcome=0, fail_install=False, lose_transport=False, dirty=False, transcripts=None, lose_capture=False):
        self.outcome = outcome
        self.fail_install = fail_install
        self.lose_transport = lose_transport
        self.dirty = dirty
        self.lose_capture = lose_capture
        self.transcripts = transcripts or {}
        self.transport = "7"
        self.packages = set()
        self.calls = []
        self.markers = []
        self.serial = "emulator-5554"
        self.guard = Mock()
        self.guard.resolve_target.return_value = self.serial
        self.installer = Mock()
        self.installer.default_adb.return_value = "fake-adb"
        self.installer.main.side_effect = self.install
        self.child = Mock()
        self.child.poll.return_value = None

    def install(self, args):
        for name in (avd.APP, avd.APP + ".test"):
            result = self.installer.run(["fake-adb", "-s", self.serial, "install", "-r", name])
            if result.returncode:
                return result.returncode
        return 0

    def run(self, command, **options):
        if command == ["fake-adb", "devices", "-l"]:
            return subprocess.CompletedProcess(command, 0,
                f"List of devices attached\n{self.serial} device transport_id:{self.transport}\n", "")
        assert command[:3] == ["fake-adb", "-t", self.transport], command
        args = command[3:]
        self.calls.append(args)
        code, out = 0, ""
        if args[:4] == ["shell", "pm", "list", "packages"]:
            out = "".join(f"package:{package}\n" for package in sorted(self.packages))
        elif args[:2] == ["shell", "getprop"]:
            out = {"ro.build.version.sdk": "34", "ro.product.cpu.abi": "x86_64"}[args[2]]
        elif args[0] == "shell" and args[1].endswith(avd.INTERFACE_END):
            source = next(source for source in avd.INTERFACE_SOURCES if source in args[1])
            names = ["lo", "eth0"]
            if self.dirty and any(a[:3] == ["shell", "am", "instrument"] and
                                  avd.CASES[0][1] in " ".join(a) for a in self.calls):
                names.append("tun0")
            out = interface_output(source, names)
        elif args[:2] == ["install", "-r"]:
            if self.fail_install and args[2].endswith(".test"):
                code = 1
            else:
                self.packages.add(args[2])
        elif args[0] == "uninstall":
            self.packages.remove(args[1])
        elif args[:3] == ["shell", "log", "-t"]:
            self.markers.append(log_entry(avd.WINDOW_TAG, args[-1]))
        elif args == ["shell", avd.LOGCAT_DUMP]:
            if self.lose_capture:
                self.transport = "8"
            return subprocess.CompletedProcess(command, 0, "".join(self.markers).encode(), b"")
        elif args[:3] == ["shell", "am", "instrument"]:
            selected = args[args.index("class") + 1]
            suite, method = selected.split("#")
            suite = suite.rsplit(".", 1)[1]
            status = 0 if suite == avd.CONSENT[0] else self.outcome
            if status == "timeout":
                options["stdout"].write(b"partial instrumentation")
                raise subprocess.TimeoutExpired(command, options["timeout"])
            if status == "error":
                raise OSError("synthetic error")
            raw = self.transcripts.get(method)
            options["stdout"].write(raw if raw is not None else protocol(suite, method, status).encode())
            if self.lose_transport and suite != avd.CONSENT[0]:
                self.transport = "8"
        return subprocess.CompletedProcess(command, code, out, "")

    def trial(self, output, report):
        with patch.object(avd.subprocess, "run", self.run), patch.object(avd, "fixture",
                                                                       return_value=nullcontext(self.child)):
            avd.run_avd(self.guard, self.installer, self.serial, output, report)


def pending_report():
    return {"cases": {case[1]: {"status": "not_started"} for case in avd.CASES}}



class QwenAvdTests(unittest.TestCase):
    def test_synthetic_qwen_protocols_preserve_origin_and_outcomes(self):
        reader = load("extended_result", ".github/scripts/verify-extended-transport-results.py")
        origins = json.loads((FIXTURES / "qwen-synthetic-protocols.json").read_bytes())
        consent, base, repeat, upload = (case[1] for case in (avd.CONSENT, *avd.CASES))
        expected = (
            (consent, avd.CONSENT, 0, "1.25"),
            (base, avd.CASES[0], 0, "4.5"),
            (f"pass-{repeat}", avd.CASES[1], 0, None),
            (f"pass-{upload}", avd.CASES[2], 0, None),
            (f"fail-{upload}", avd.CASES[2], -2, None),
        )
        self.assertEqual(set(origins), {f"{name}.synthetic.instrumentation.txt" for name, *_ in expected})
        for name, (suite, method, _), code, elapsed in expected:
            with self.subTest(name=name):
                raw = transcript(name)
                origin = origins[f"{name}.synthetic.instrumentation.txt"]
                self.assertEqual(origin["kind"], "synthetic")
                self.assertEqual((len(raw), hashlib.sha256(raw).hexdigest()), (origin["size"], origin["sha256"]))
                options = {"suite": f"{avd.APP}.{suite}", "tests": {method}}
                if name == base:
                    self.assertEqual(raw.count(b"transportPhase="), 22)
                    self.assertEqual(raw.count(b"transportProgress="), 8)
                    with self.assertRaises(ValueError):
                        reader.read_protocol(raw.decode(), **options)
                self.assertEqual(reader.read_protocol(raw.decode(), **options, allow_transport_progress=name == base),
                                 ({method: code}, elapsed))

    def test_synthetic_qwen_protocol_rejects_invalid_sequence_identity_and_event_bundles(self):
        reader = load("extended_result", ".github/scripts/verify-extended-transport-results.py")
        suite, method, _ = avd.CASES[0]
        raw = transcript(method).decode().replace("\r", "")
        match = re.search(r"^INSTRUMENTATION_STATUS: transportPhase=[^\n]+\nINSTRUMENTATION_STATUS_CODE: 2\n",
                          raw, re.MULTILINE)
        self.assertIsNotNone(match)
        event = match[0]
        line, code = event.splitlines(keepends=True)
        invalid = {
            "event-before-start": event + raw.replace(event, "", 1),
            "event-code": raw.replace(event, event.replace("CODE: 2", "CODE: 3"), 1),
            "empty-event": raw.replace(event, "INSTRUMENTATION_STATUS: transportPhase=\n" + code, 1),
            "duplicate-event": raw.replace(event, line + event, 1),
            "mixed-events": raw.replace(event, line + event.replace("transportPhase", "transportProgress"), 1),
            "unknown-event": raw.replace(event, event.replace("transportPhase", "unexpected"), 1),
            "mixed-metadata": raw.replace(event, "INSTRUMENTATION_STATUS: stream=metadata\n" + event, 1),
            "runner": raw.replace("id=AndroidJUnitRunner", "id=OtherRunner", 1),
            "class": raw.replace(f"class={avd.APP}.{suite}", "class=other.Suite", 1),
            "method": raw.replace(f"test={method}", "test=otherMethod", 1),
            "numtests": raw.replace("numtests=1", "numtests=2", 1),
            "current": raw.replace("current=1", "current=2", 1),
            "missing-runner-code": raw.replace("INSTRUMENTATION_CODE: -1", ""),
            "missing-terminal": raw.replace("INSTRUMENTATION_STATUS_CODE: 0", "INSTRUMENTATION_STATUS_CODE: 1"),
            "summary-count": raw.replace("OK (1 test)", "OK (2 tests)"),
        }
        for label, changed in invalid.items():
            with self.subTest(label=label):
                self.assertNotEqual(changed, raw)
                with self.assertRaises(ValueError):
                    reader.read_protocol(changed, suite=f"{avd.APP}.{suite}", tests={method},
                                         allow_transport_progress=True)

    def test_modeled_qwen_trial_uses_synthetic_protocols_through_cleanup_and_export(self):
        exporter = load("qwen_export", "scripts/test-lab/export-qwen-evidence.py")
        consent, base, repeat, upload = (case[1] for case in (avd.CONSENT, *avd.CASES))
        passing = {name: transcript(name) for name in (consent, base)}
        passing.update({name: transcript(f"pass-{name}") for name in (repeat, upload)})
        repeat_suite = avd.CASES[1][0]
        for label, method_log, changed, expected, overall, observed in (
            ("pass", None, None, ("passed", "passed", "passed"), "passed", 3),
            ("fail", upload, transcript(f"fail-{upload}"),
             ("passed", "passed", "failed"), "failed", 3),
            ("skip", repeat, protocol(repeat_suite, repeat, -3).encode(),
             ("passed", "skipped", "passed"), "incomplete", 3),
            ("assumption", repeat, protocol(repeat_suite, repeat, -4).encode(),
             ("passed", "skipped", "passed"), "incomplete", 3),
            ("partial", repeat, passing[repeat].split(b"INSTRUMENTATION_CODE:")[0],
             ("passed", "incomplete", "not_started"), "incomplete", 2),
            ("transport-lost", None, None, ("passed", "not_started", "not_started"), "incomplete", 1),
        ):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / "run"
                output.mkdir()
                transcripts = dict(passing)
                if method_log is not None:
                    transcripts[method_log] = changed
                device = FakeAvd(transcripts=transcripts, lose_transport=label == "transport-lost")
                report = pending_report()
                device.trial(output, report)
                self.assertEqual(report["avd"], {"api": "34", "abi": "x86_64"})
                self.assertEqual(report["consent"]["status"], "passed")
                methods = (base, repeat, upload)
                for method, status in zip(methods, expected):
                    self.assertEqual(report["cases"][method]["status"], status)
                names = (consent, *methods[:observed])
                commands = [args for args in device.calls if args[:3] == ["shell", "am", "instrument"]]
                self.assertEqual([args[args.index("class") + 1].split("#")[1] for args in commands], list(names))
                self.assertIn("verifyFreshVpnConsent", commands[0])
                self.assertTrue(all("requireTransportFixture" in args for args in commands[1:]))
                phases = ["before-install"]
                for method, status in zip(methods[:observed], expected):
                    phases.append(f"before:{method}")
                    if status != "incomplete" and label != "transport-lost":
                        phases.append(f"after:{method}")
                phases.append("after-cleanup")
                self.assertEqual([row["phase"] for row in report["tunChecks"]], phases)
                self.assertTrue(all(row["status"] == "absent" for row in report["tunChecks"][:-1]))
                if label == "transport-lost":
                    self.assertTrue(report["cases"][base]["environmentLost"])
                    self.assertEqual(report["cleanupTun"], "incomplete")
                    self.assertEqual(report["cases"][base]["logcat"]["status"], "incomplete")
                else:
                    self.assertEqual(report["cleanup"], "packages-removed")
                    self.assertEqual(report["cleanupTun"], "absent")
                    self.assertFalse(device.packages)
                    for method, status in zip(methods[:observed], expected):
                        self.assertEqual(report["cases"][method]["logcat"]["status"],
                                         "incomplete" if status == "incomplete" else "bounded")
                        self.assertTrue((output / f"{method}-android.log").is_file())
                report["status"] = avd.trial_status(report)
                self.assertEqual(report["status"], overall)
                avd.save(output / "status.json", report)
                destination = Path(tmp) / "result.zip"
                count = exporter.export_result(output, destination)
                with ZipFile(destination) as archive:
                    self.assertIsNone(archive.testzip())
                    manifest = json.loads(archive.read("manifest.json"))
                    self.assertEqual(count, len(manifest["files"]) + 1)
                    self.assertEqual(json.loads(archive.read("status.json"))["status"], overall)
                    for name in names:
                        self.assertEqual(archive.read(f"{name}.log"), transcripts[name])
                    for name in methods[observed:]:
                        self.assertNotIn(f"{name}.log", archive.namelist())

    def test_echo_observes_exact_bytes_without_payload(self):
        payload = b"synthetic-send"
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            with socket.create_connection(listener.getsockname(), timeout=2) as client:
                server, _ = listener.accept()
                with server, redirect_stdout(StringIO()) as logs:
                    client.sendall(payload)
                    client.shutdown(socket.SHUT_WR)
                    fixture.TcpEcho(server, (), None)
                    self.assertEqual(client.recv(1024), payload)
        lines = logs.getvalue().splitlines()
        events = [json.loads(line.split(" ", 1)[1]) for line in lines if line.startswith("TCP_EVENT ")]
        self.assertEqual([e["event"] for e in events], ["handler-start", "first-read", "finish"])
        self.assertEqual(len({e["connection"] for e in events}), 1)
        self.assertEqual(events[-1]["sent"], len(payload))
        self.assertEqual(events[-1]["received"], len(payload))
        self.assertIsNone(events[-1]["error"])
        self.assertNotIn(payload.decode(), logs.getvalue())

    def test_echo_reports_reset_without_error_message_or_address(self):
        class Connection:
            def settimeout(self, _):
                pass

            def recv(self, _):
                raise ConnectionResetError(errno.ECONNRESET, "private-detail")

        with redirect_stdout(StringIO()) as logs:
            fixture.TcpEcho(Connection(), ("127.0.0.1", 1234), None)
        events = [json.loads(line.split(" ", 1)[1]) for line in logs.getvalue().splitlines()]
        self.assertEqual([e["event"] for e in events], ["handler-start", "finish"])
        self.assertEqual(events[-1]["error"], "ConnectionResetError")
        self.assertEqual(events[-1]["errno"], errno.ECONNRESET)
        self.assertNotIn("private-detail", logs.getvalue())
        self.assertNotIn("127.0.0.1", logs.getvalue())

    def test_unverified_qwen_input_is_rejected_before_execution(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = b"raise AssertionError('must not execute')"
            for leaf in avd.INFRA_FILES:
                (root / leaf).write_bytes(source)
            pins = {name: hashlib.sha256(source).hexdigest() for name in avd.INFRA_FILES}
            pins["check-environment.py"] = "0" * 64
            with patch.object(avd, "INFRA_FILES", pins), self.assertRaisesRegex(ValueError, "differs"):
                avd.load_infra(root)

    def test_guard_failure_never_starts_fixture_or_device_commands(self):
        class Guard:
            def resolve_target(self, adb, serial):
                raise ValueError("unconfirmed emulator")

        class Installer:
            def default_adb(self):
                return "synthetic-adb"

        listed = subprocess.CompletedProcess([], 0, "emulator-5554 device transport_id:7\n", "")
        with patch.object(avd, "fixture") as start, patch.object(avd.subprocess, "run", return_value=listed) as command:
            with self.assertRaisesRegex(ValueError, "unconfirmed emulator"):
                avd.run_avd(Guard(), Installer(), "emulator-5554", None, {})
            start.assert_not_called()
            command.assert_called_once()
            self.assertEqual(command.call_args.args[0], ["synthetic-adb", "devices", "-l"])

    def test_offline_gradle_rejects_another_url_cache_for_the_same_version(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(avd, "ROOT", Path(temp)):
            home = Path(temp) / "gradle-home"
            props = avd.ROOT / "gradle/wrapper/gradle-wrapper.properties"
            props.parent.mkdir(parents=True)
            props.write_text(r"distributionUrl=https\://services.gradle.org/distributions/gradle-8.13-bin.zip",
                             encoding="utf-8")
            mirror = home / "wrapper/dists/gradle-8.13-bin/anothervalidcache"
            executable = mirror / "gradle-8.13/bin" / ("gradle.bat" if os.name == "nt" else "gradle")
            executable.parent.mkdir(parents=True)
            executable.touch()
            (mirror / "gradle-8.13-bin.zip.ok").touch()
            environment = {"GRADLE_USER_HOME": str(home)}
            with self.assertRaisesRegex(ValueError, "absent from the local cache"):
                avd.offline_gradle(environment)
            approved = mirror.with_name("5xuhj0ry160q40clulazy9h7d")
            mirror.rename(approved)
            self.assertEqual(avd.offline_gradle(environment), approved / executable.relative_to(mirror))

    def test_instrumentation_requires_executed_exact_method(self):
        validator = load("validator", ".github/scripts/verify-extended-transport-results.py")
        case = avd.CASES[0]
        fields = {"class": f"{avd.APP}.{case[0]}", "test": case[1], "current": "1",
                  "numtests": "1", "id": "AndroidJUnitRunner"}
        trace = "".join(f"INSTRUMENTATION_STATUS: {key}={value}\n" for key, value in fields.items())
        progress = "INSTRUMENTATION_STATUS: transportProgress=TCP ok\nINSTRUMENTATION_STATUS_CODE: 2\n"
        correct = (trace + "INSTRUMENTATION_STATUS_CODE: 1\n" + progress + trace +
                   "INSTRUMENTATION_STATUS_CODE: 0\nINSTRUMENTATION_RESULT: stream=\n"
                   "OK (1 test)\nINSTRUMENTATION_CODE: -1\n")
        for data, expected in ((correct, "passed"), (correct.replace(case[1], "differentCase"), "incomplete"),
                               (correct.replace("STATUS_CODE: 2", "STATUS_CODE: 3"), "incomplete"),
                               (correct.replace("STATUS_CODE: 0", "STATUS_CODE: -2"), "failed"),
                               (correct.replace("STATUS_CODE: 0", "STATUS_CODE: -3"), "skipped"),
                               (correct.replace("STATUS_CODE: 0", "STATUS_CODE: -4"), "skipped")):
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as tmp:
                def run(args, **options):
                    self.assertIn(f"{fields['class']}#{case[1]}", args)
                    self.assertIn("requireTransportFixture", args)
                    options["stdout"].write(data.encode())
                    return subprocess.CompletedProcess(args, 0)

                row = avd.instrument(run, validator, case, Path(tmp))
                self.assertEqual(row["status"], expected)
                self.assertEqual(row["processCode"], 0)
                self.assertEqual((Path(tmp) / f"{case[1]}.log").read_bytes(), data.encode())
                if expected == "skipped":
                    self.assertEqual(row["testStatus"], -3 if "STATUS_CODE: -3" in data else -4)

    def test_partial_long_upload_preserves_buffered_socket_bytes_before_reset(self):
        data = b"U" + bytes(range(100))
        delivered, reply, events, log = run_long(data, error=ConnectionResetError(errno.ECONNRESET, "local detail"))
        self.assertEqual(delivered, 101)  # independent socket-level delivery to BufferedReader
        self.assertEqual(reply, b"")
        self.assertEqual([event["event"] for event in events],
                         ["handler-start", "command-read", "payload-start", "finish"])
        self.assertEqual(events[1]["payloadReceived"], 0)
        self.assertEqual((events[-1]["received"], events[-1]["payloadReceived"]), (delivered, 100))
        self.assertEqual((events[-1]["error"], events[-1]["errno"]), ("ConnectionResetError", errno.ECONNRESET))
        self.assertNotIn("local detail", log)

    def test_long_upload_uses_original_replies_for_complete_and_early_eof(self):
        complete = struct.pack("!281I", *range(281))
        for payload, reply in ((complete, b"OK"), (b"", b"NO"), (b"short", b"NO")):
            with self.subTest(bytes=len(payload)):
                delivered, actual, events, _ = run_long(b"U" + payload)
                self.assertEqual(actual, reply)
                self.assertEqual(events[-1]["received"], delivered)
                self.assertEqual(events[-1]["payloadReceived"], len(payload))
                self.assertIsNone(events[-1]["error"])
                self.assertEqual(any(event["event"] == "payload-start" for event in events), bool(payload))

    def test_android_window_rejects_missing_duplicated_reversed_and_dropped_bounds(self):
        begin = log_entry(avd.WINDOW_TAG, "test:begin")
        end = log_entry(avd.WINDOW_TAG, "test:end")
        message = log_entry("TestRunner", "selected method 127.0.0.1")
        other = log_entry("TestRunner", "outside window")
        self.assertEqual(avd.retained_window(other + begin + message + end + other, "test"),
                         "11-28 21:35:24.016 QwenTriage: test:begin\n11-28 21:35:24.016 TestRunner: selected method [address]\n"
                         "11-28 21:35:24.016 QwenTriage: test:end\n")
        for log in (message + end, begin + message, begin + begin + end, end + begin,
                    begin + log_entry("chatty", "dropped") + end, begin + log_entry("TestRunner", "test:end")):
            with self.subTest(log=log):
                self.assertIsNone(avd.retained_window(log, "test"))

    def test_logcat_loss_keeps_test_verdict_but_marks_evidence_incomplete(self):
        case = avd.CASES[0]
        trace = protocol(case[0], case[1], 0)

        for capture_code in (0, 1):
            with self.subTest(capture_code=capture_code), tempfile.TemporaryDirectory() as tmp:
                def run(command, **options):
                    if command[:3] == ["shell", "am", "instrument"]:
                        options["stdout"].write(trace.encode())
                    if command == ["shell", avd.LOGCAT_DUMP]:
                        return subprocess.CompletedProcess(command, capture_code, log_entry("TestRunner", "unrelated").encode(), b"")
                    return subprocess.CompletedProcess(command, 0, b"", b"")

                output = Path(tmp)
                row = avd.observed_method(run, load("validator", ".github/scripts/verify-extended-transport-results.py"),
                                          case, output)
                self.assertEqual(row["status"], "passed")
                self.assertEqual(row["logcat"]["status"], "incomplete")
                self.assertEqual(row["logcat"]["processCode"], capture_code)
                self.assertLessEqual(row["logcat"]["hostBeginNs"], row["startedNs"])
                self.assertLessEqual(row["endedNs"], row["logcat"]["hostEndNs"])
                self.assertFalse((output / f"{case[1]}-android.log").exists())

    def test_full_logcat_window_survives_more_than_1200_records(self):
        begin = log_entry(avd.WINDOW_TAG, "trial:begin")
        end = log_entry(avd.WINDOW_TAG, "trial:end")
        messages = "".join(log_entry("ExtendedTunTest", f"step {index}") for index in range(2548))
        whole = begin + messages + end
        self.assertEqual(len(avd.retained_window(whole, "trial").splitlines()), 2550)
        self.assertIsNone(avd.retained_window("".join(whole.splitlines(keepends=True)[-1200:]), "trial"))
        self.assertIsNone(avd.retained_window(begin + "bad record\n" + end, "trial"))
        self.assertNotIn("-t ", avd.LOGCAT_DUMP)
        self.assertIn(f"head -c {avd.LOGCAT_BYTES + 1}", avd.LOGCAT_DUMP)

    def test_logcat_budget_timeout_and_stderr_preserve_first_test_result(self):
        case = avd.CASES[0]
        for failure, expected in (("cap", "output-limit"), ("timeout", "TimeoutExpired"), ("stderr", "collector-failed")):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as tmp:
                marker = []

                def run(command, **options):
                    if command[:3] == ["shell", "am", "instrument"]:
                        options["stdout"].write(protocol(case[0], case[1], 0).encode())
                    if command[:3] == ["shell", "log", "-t"]:
                        marker.append(log_entry(avd.WINDOW_TAG, command[-1]))
                    if command == ["shell", avd.LOGCAT_DUMP]:
                        self.assertEqual(options["timeout"], 15)
                        self.assertTrue(options["recheck"])
                        if failure == "timeout":
                            raise subprocess.TimeoutExpired(command, options["timeout"])
                        blob = "".join(marker).encode()
                        if failure == "cap":
                            return subprocess.CompletedProcess(command, 1, blob.ljust(avd.LOGCAT_BYTES + 1, b"x"), b"")
                        return subprocess.CompletedProcess(command, 0, blob, b"collector error")
                    return subprocess.CompletedProcess(command, 0, b"", b"")

                row = avd.observed_method(run, load("validator", ".github/scripts/verify-extended-transport-results.py"),
                                          case, Path(tmp))
                self.assertEqual(row["status"], "passed")
                self.assertEqual(row["logcat"]["status"], "incomplete")
                self.assertEqual(row["logcat"]["problem"], expected)
                self.assertTrue((Path(tmp) / f"{case[1]}.log").exists())
                self.assertFalse((Path(tmp) / f"{case[1]}-android.log").exists())

    def test_transport_change_during_logcat_blocks_confirmation_and_later_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = pending_report()
            fake = FakeAvd(lose_capture=True)
            fake.trial(Path(tmp), report)
            first, second, _ = [case[1] for case in avd.CASES]
            self.assertTrue(report["cases"][first]["environmentLost"])
            self.assertEqual(report["cases"][first]["logcat"]["status"], "incomplete")
            self.assertEqual(report["cases"][second]["status"], "not_started")
            self.assertEqual(report["cleanupTun"], "incomplete")
            self.assertFalse(any(args[0] == "uninstall" for args in fake.calls))

    def test_tcp_trace_correlates_zero_payload_and_rejects_reused_attempt(self):
        session = "12345678-0000-0000-0000-000000000001"
        app = "".join(
            f"11-28 21:35:24.016 TunTransportTest: TCP_TRACE session={session} attempt=7 "
            f"phase={phase} result={result} received=0\n"
            for phase, result in (("connect", "start"), ("connect", "ok"), ("write", "ok"), ("read", "SocketException"))
        )

        def event(name, connection=110):
            return "TCP_EVENT " + json.dumps({"fixture": "echo", "attempt": 7, "connection": connection,
                "event": name, "monotonicNs": 1 if name == "handler-start" else 10**12,
                "received": 0, "payloadReceived": 0, "sent": 0, "error": None, "errno": None}) + "\n"

        host = event("handler-start") + event("finish")
        stop = f"11-28 21:35:24.016 ExtendedTunTest: RESOURCE session=warmup-2 id={session} status=stopping\n"
        self.assertFalse(avd.trace_complete(avd.correlate_tcp_attempts(stop + app, host)["attempts"], "failed"))
        self.assertFalse(avd.trace_complete(avd.correlate_tcp_attempts(app, host)["attempts"], "failed"))
        app += stop
        observed = avd.correlate_tcp_attempts(app, host)["attempts"]["7"]
        self.assertTrue(observed["clientConfirmed"])
        self.assertTrue(observed["fixtureConfirmed"])
        self.assertEqual(observed["fixture"][-1]["received"], 0)
        self.assertEqual(observed["relationship"], "matched")
        self.assertFalse(avd.trace_complete({}, "passed"))
        self.assertFalse(avd.trace_complete({"7": observed}, "passed"))
        self.assertTrue(avd.observed_failure({"7": observed}))
        self.assertFalse(avd.trace_complete({"7": observed}, "failed"))
        self.assertFalse(avd.trace_complete({str(i): observed for i in range(128)}, "passed"))
        all_sessions = {}
        for attempt in range(128):
            generation = attempt // 4 if attempt < 8 else 2 + (attempt - 8) // 12
            terminal = (str(generation), "read", "ok", 5, False)
            all_sessions[str(attempt)] = {**observed, "client": [terminal]}
        self.assertTrue(avd.trace_complete(all_sessions, "passed"))
        all_sessions["7"] = observed
        self.assertFalse(avd.trace_complete(all_sessions, "passed"))
        complete = app.replace("result=SocketException received=0", "result=ok received=5")
        contradiction = avd.correlate_tcp_attempts(complete, host)["attempts"]["7"]
        self.assertEqual(contradiction["relationship"], "contradictory-byte-counts")
        self.assertFalse(avd.trace_complete({"7": contradiction}, "passed"))
        partial = event("handler-start") + event("first-read").replace('"received": 0', '"received": 9') + event("finish")
        self.assertEqual(avd.correlate_tcp_attempts(app, partial)["attempts"]["7"]["relationship"], "fixture-incomplete")
        duplicate = host + event("handler-start", 111) + event("finish", 111)
        self.assertFalse(avd.correlate_tcp_attempts(app, duplicate)["attempts"]["7"]["fixtureConfirmed"])
        self.assertFalse(avd.correlate_tcp_attempts(app, "")["attempts"]["7"]["fixtureConfirmed"])
        with self.assertRaisesRegex(ValueError, "duplicate session stop"):
            avd.correlate_tcp_attempts(app + app, host)
        self.assertFalse(avd.correlate_tcp_attempts(app.removesuffix(stop) + app, host)["attempts"]["7"]["clientConfirmed"])
        self.assertFalse(avd.correlate_tcp_attempts(app.replace("phase=write result=ok", "phase=connect result=ok"),
                                                    host)["attempts"]["7"]["clientConfirmed"])

    def test_synthetic_warmup_trace_distinguishes_failure_from_coverage(self):
        fixture_root = Path(__file__).with_name("fixtures")
        meta = json.loads((fixture_root / "boundary-warmup-synthetic-origin.json").read_bytes())
        payloads = {}
        for file, identity in meta["generatedFixtures"].items():
            self.assertEqual(identity["kind"], "synthetic")
            data = (fixture_root / file).read_bytes()
            self.assertEqual(len(data), identity["size"])
            self.assertEqual(hashlib.sha256(data).hexdigest(), identity["sha256"])
            payloads[file] = data.decode()
        android = payloads["boundary-warmup-android.synthetic.instrumentation.txt"]
        fixture = payloads["boundary-warmup-fixture.synthetic.instrumentation.txt"]
        value = avd.correlate_tcp_attempts(android, fixture)
        attempts = value["attempts"]
        self.assertEqual(set(attempts), {"0", "1", "2", "3"})
        self.assertEqual(value["coverage"], {"stoppedGenerations": ["warmup-1"], "scheduled": 4,
                                             "withoutMatchedEvidence": []})
        id = attempts["0"]["client"][0][0]
        prefix = f"12-01 06:36:47.510 ExtendedTunTest: TCP_RELAY session={id} attempt=0 "
        first = prefix + "phase=first-read bytes=5\n"
        outcome = prefix + ("phase=outcome stage=NO_RESPONSE sent=5 read=0 connectMs=2 "
                            "category=RESET code=UNKNOWN errno=104 operation=READ\n")
        relay = avd.relay_boundaries(first + outcome, attempts)
        self.assertEqual(relay["status"], "incomplete")
        self.assertTrue(relay["attempts"]["0"]["consistent"])
        self.assertEqual(relay["attempts"]["0"]["outcome"]["outboundSent"], 5)
        success = {**attempts["0"], "client": [(*attempts["0"]["client"][-1][:2], "ok", 5, False)]}
        impossible = prefix + ("phase=outcome stage=CONNECT sent=0 read=0 connectMs=2 "
                               "category=REFUSED code=PORT_UNREACHABLE errno=111 operation=CONNECT\n")
        self.assertEqual(avd.relay_boundaries(impossible, {"0": success})["status"], "incomplete")
        for log in (first + first + outcome, outcome, (first + outcome).replace(id, "9" * 36),
                    first + outcome.replace("read=0", "read=1"), "TCP_RELAY_OVERFLOW"):
            self.assertEqual(avd.relay_boundaries(log, attempts)["status"], "incomplete")
        self.assertEqual([attempts[str(i)]["terminalBeforeStop"] for i in range(4)], [True, True, True, False])
        self.assertTrue(avd.trace_complete(attempts, "failed"))
        one = {"2": attempts["2"]}
        self.assertTrue(avd.observed_failure(one))
        self.assertFalse(avd.trace_complete(one, "failed"))
        connect_failure = [attempts["0"]["client"][0], (attempts["0"]["client"][0][0], "connect", "SocketException", 0, False)]
        session = connect_failure[0][0]
        client = "".join(f"11-28 21:35:24.016 TunTransportTest: TCP_TRACE session={id} attempt=0 "
                         f"phase={phase} result={result} received={size}\n"
                         for id, phase, result, size, _ in connect_failure)
        client += f"11-28 21:35:24.016 ExtendedTunTest: RESOURCE session=warmup-1 id={session} status=stopping\n"
        rows = [json.loads(line.split(" ", 1)[1]) for line in fixture.splitlines() if line.startswith("TCP_EVENT ")]
        start, final = [row for row in rows if row.get("attempt") == 0]
        finish = {**final, "received": 5, "payloadReceived": 5, "sent": 5}
        host = "".join("TCP_EVENT " + json.dumps(row) + "\n" for row in
                       (start, {**finish, "event": "first-read", "sent": 0}, finish))
        self.assertEqual(avd.correlate_tcp_attempts(client, host)["attempts"]["0"]["relationship"],
                         "contradictory-stages")
        self.assertEqual(avd.correlate_tcp_attempts(client.replace("warmup-1", "warmup-2"), host)
                         ["attempts"]["0"]["relationship"], "generation-unconfirmed")

    def test_synthetic_relay_load_keeps_missing_boundaries_unknown(self):
        root = Path(__file__).with_name("fixtures")
        meta = json.loads((root / "relay-load-synthetic-origin.json").read_bytes())
        payloads = {}
        for file, identity in meta["generatedFixtures"].items():
            self.assertEqual(identity["kind"], "synthetic")
            data = (root / file).read_bytes()
            self.assertEqual(len(data), identity["size"])
            self.assertEqual(hashlib.sha256(data).hexdigest(), identity["sha256"])
            payloads[file] = data
        android = payloads["relay-load-android.synthetic.instrumentation.txt"]
        fixture = payloads["relay-load-fixture.synthetic.instrumentation.txt"]
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / f"{avd.TCP_TRACE_METHOD}-android.log").write_bytes(android)
            (directory / "fixture.log").write_bytes(fixture)
            trace = avd.collect_tcp_trace(directory, "failed")
        self.assertEqual(trace["status"], "partial")
        self.assertEqual(trace["coverage"]["scheduled"], 20)
        self.assertEqual(len(trace["attempts"]), 12)
        self.assertTrue(all(row["relationship"] == "matched" for row in trace["attempts"].values()))
        self.assertEqual(len(trace["coverage"]["withoutMatchedEvidence"]), 8)
        self.assertEqual(len(trace["relay"]["attempts"]), 8)
        self.assertEqual(trace["relay"]["withoutMatchedEvidence"], ["8", "11", "14", "17"])
        attempt = trace["attempts"]["8"]
        id = attempt["client"][0][0]
        prefix = f"12-01 06:36:47.510 ExtendedTunTest: TCP_RELAY session={id} attempt=8 "
        contradictory = (prefix + "phase=first-read bytes=5\n" + prefix +
                         "phase=outcome stage=NO_RESPONSE sent=5 read=0 connectMs=2 "
                         "category=RESET code=UNKNOWN errno=104 operation=WRITE\n")
        no_write = {**attempt, "client": [attempt["client"][0], (id, "connect", "ConnectException", 0, False)]}
        relay = avd.relay_boundaries(contradictory, {"8": no_write})
        self.assertEqual(relay["attempts"]["8"]["relationship"], "contradictory-stages")
        self.assertEqual(relay["status"], "incomplete")
        host_partial = {**attempt, "fixture": [{**attempt["fixture"][-1], "received": 2}]}
        partial_log = contradictory.replace("sent=5", "sent=0")
        relay = avd.relay_boundaries(partial_log, {"8": host_partial})
        self.assertEqual(relay["attempts"]["8"]["relationship"], "partial-write-unconfirmed")
        incomplete_android = "\n".join(
            line for line in android.decode().splitlines() if not (
                ("TCP_TRACE " in line and "attempt=0 " in line)
                or ("TCP_RELAY " in line and "attempt=2 phase=outcome" in line)
                or ("TCP_RELAY " in line and "attempt=3 phase=first-read" in line)
            )
        )
        incomplete_fixture = "\n".join(line for line in fixture.decode().splitlines()
                                       if not (line.startswith("TCP_EVENT ") and
                                               json.loads(line.removeprefix("TCP_EVENT ")).get("attempt") == 1))
        incomplete = avd.correlate_tcp_attempts(incomplete_android, incomplete_fixture)["attempts"]
        self.assertEqual(incomplete["0"]["relationship"], "client-unconfirmed")
        self.assertEqual(incomplete["1"]["relationship"], "fixture-unobserved")
        # Inspect the other missing boundaries independently of the unconfirmed client ordinal.
        bounded_android = "\n".join(line for line in incomplete_android.splitlines()
                                    if not ("TCP_RELAY " in line and "attempt=0 " in line))
        relay = avd.relay_boundaries(bounded_android, incomplete)
        self.assertEqual(relay["attempts"]["1"]["relationship"], "fixture-unconfirmed")
        self.assertEqual(relay["attempts"]["2"]["relationship"], "outcome-unobserved")
        self.assertEqual(relay["attempts"]["3"]["relationship"], "first-read-unobserved")

    def test_trace_ports_keep_independent_identity_for_empty_and_echo_connections(self):
        with redirect_stdout(StringIO()) as logs, fixture.traced_echo_ports("127.0.0.1", (0, 0)) as ports:
            with socket.create_connection(("127.0.0.1", ports[0]), timeout=2) as first:
                first.shutdown(socket.SHUT_WR)
                self.assertEqual(first.recv(1), b"")
            with socket.create_connection(("127.0.0.1", ports[1]), timeout=2) as second:
                second.sendall(b"hello")
                second.shutdown(socket.SHUT_WR)
                with second.makefile("rb") as stream:
                    self.assertEqual(stream.read(5), b"hello")
                    self.assertEqual(stream.read(1), b"")
        observed = [json.loads(line.split(" ", 1)[1]) for line in logs.getvalue().splitlines() if line.startswith("TCP_EVENT ")]
        for attempt, received in ((0, 0), (1, 5)):
            self.assertEqual([e["received"] for e in observed if e["attempt"] == attempt and e["event"] == "finish"],
                             [received])

    def test_fixture_abort_after_received_request_and_response_prefix_is_read_reset(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            listener.settimeout(2)
            with socket.create_connection(listener.getsockname(), timeout=2) as client:
                accepted, _ = listener.accept()
                with accepted:
                    accepted.settimeout(2)
                    client.sendall(b"X")
                    self.assertEqual(accepted.recv(1), b"X")
                    accepted.sendall(b"Y")
                    self.assertEqual(client.recv(1), b"Y")
                    accepted.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                                        struct.pack("hh" if os.name == "nt" else "ii", 1, 0))
                with self.assertRaises(ConnectionResetError):
                    client.recv(1)

    def test_skipped_methods_continue_but_trial_remains_incomplete(self):
        for code in (-3, -4):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as tmp:
                fake = FakeAvd(outcome=code)
                report = pending_report()
                fake.trial(Path(tmp), report)
                self.assertEqual([row["status"] for row in report["cases"].values()], ["skipped"] * 3)
                self.assertTrue(all(row["testStatus"] == code for row in report["cases"].values()))
                self.assertTrue(all(row["logcat"]["status"] == "bounded" for row in report["cases"].values()))
                self.assertEqual(report["cleanup"], "packages-removed")
                self.assertEqual(report["cleanupTun"], "absent")
                self.assertEqual(avd.trial_status(report), "incomplete")
                self.assertFalse(fake.packages)

    def test_partial_installation_cleans_only_own_installed_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeAvd(fail_install=True)
            report = pending_report()
            with self.assertRaisesRegex(ValueError, "installation failed"):
                fake.trial(Path(tmp), report)
            self.assertEqual(report["cleanup"], "packages-removed")
            self.assertEqual([c for c in fake.calls if c[0] == "uninstall"], [["uninstall", avd.APP]])
            self.assertNotIn("consent", report)

    def test_timeout_and_exception_preserve_first_attempt_and_clean_packages(self):
        first = avd.CASES[0][1]
        for outcome, status in (("timeout", "incomplete"), ("error", "preparation_error")):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as tmp:
                fake = FakeAvd(outcome=outcome)
                report = pending_report()
                output = Path(tmp)
                fake.trial(output, report)
                self.assertEqual(report["cases"][first]["status"], status)
                self.assertEqual(list(report["cases"].values())[1]["status"], "not_started")
                self.assertFalse(fake.packages)
                self.assertEqual(report["cleanup"], "packages-removed")
                self.assertTrue((output / f"{first}.log").exists())
                if outcome == "timeout":
                    self.assertEqual((output / f"{first}.log").read_bytes(), b"partial instrumentation")

    def test_lost_transport_or_residual_tun_stops_later_methods(self):
        for controls in ({"lose_transport": True}, {"dirty": True}):
            with self.subTest(controls=controls), tempfile.TemporaryDirectory() as tmp:
                fake = FakeAvd(**controls)
                report = pending_report()
                if "dirty" in controls:
                    with self.assertRaises(avd.EnvironmentLost):
                        fake.trial(Path(tmp), report)
                    self.assertEqual(report["cleanup"], "packages-removed")
                else:
                    fake.trial(Path(tmp), report)
                    self.assertEqual(report["cleanup"], "incomplete")
                    self.assertFalse(any(call[0] == "uninstall" for call in fake.calls))
                self.assertEqual(list(report["cases"].values())[1]["status"], "not_started")

    def test_failed_uninstall_does_not_hide_primary_status_or_skip_other_package(self):
        receiver = Mock(side_effect=[subprocess.CalledProcessError(1, ["uninstall"]), None])
        both = {f"package:{avd.APP}", f"package:{avd.APP}.test"}
        report = {"status": "incomplete", "firstOutcome": "failed"}
        with patch.object(avd, "package_paths", side_effect=[both, {f"package:{avd.APP}.test"}]):
            avd.cleanup_packages(receiver, report)
        self.assertEqual(report["firstOutcome"], "failed")
        self.assertEqual(report["cleanup"], "incomplete")
        self.assertEqual(report["cleanupErrors"], [{"package": avd.APP + ".test", "problem": "CalledProcessError"}])
        self.assertEqual([call.args[0] for call in receiver.call_args_list],
                         [["uninstall", avd.APP + ".test"], ["uninstall", avd.APP]])

    def test_transport_change_during_guard_confirmation_prevents_binding(self):
        fake = FakeAvd()
        def change_transport(adb, serial):
            fake.transport = "8"
            return serial

        fake.guard.resolve_target.side_effect = change_transport
        with patch.object(avd.subprocess, "run", fake.run):
            with self.assertRaises(avd.EnvironmentLost):
                avd.target_transport(fake.guard, "fake-adb", fake.serial)
        self.assertEqual(fake.calls, [])

    def test_timeout_does_not_claim_tun_cleanup_from_package_removal(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeAvd(outcome="timeout", dirty=True)
            report = pending_report()
            fake.trial(Path(tmp), report)
            first = report["cases"][avd.CASES[0][1]]
            self.assertEqual(first["problem"], "TimeoutExpired")
            self.assertEqual(report["cleanup"], "packages-removed")
            self.assertEqual(report["cleanupTun"], "incomplete")
            self.assertEqual(avd.trial_status(report), "incomplete")

    def test_synthetic_qwen_interface_observations_agree_without_tun(self):
        names = ["lo", "tunl0", *(f"fixture{i}" for i in range(14))]
        report, read = observe_interfaces({source: interface_output(source, names) for source in avd.INTERFACE_SOURCES})
        avd.check_no_tun(read, report, "before-install")
        check = report["tunChecks"][0]
        self.assertEqual(check["status"], "absent")
        for result in check["sources"].values():
            self.assertEqual(result["exitCode"], 0)
            self.assertEqual(len(result["interfaces"]), 16)
            self.assertIn("tunl0", result["interfaces"])

    def test_two_clean_sources_are_required_at_each_interface_checkpoint(self):
        for name, expected in ((None, "absent"), ("tunl0", "absent"), ("tun0", "present"), ("tun42", "present")):
            with self.subTest(name=name):
                names = ["lo", "eth0"] + ([name] if name else [])
                report, read = observe_interfaces({source: interface_output(source, names)
                                                   for source in avd.INTERFACE_SOURCES})
                if expected == "present":
                    with self.assertRaises(avd.EnvironmentLost):
                        avd.check_no_tun(read, report, "after-cleanup")
                else:
                    avd.check_no_tun(read, report, "after-cleanup")
                self.assertEqual(report["tunChecks"][0]["status"], expected)

    def test_unavailable_malformed_or_inconsistent_interface_evidence_is_not_absence(self):
        left, right = avd.INTERFACE_SOURCES
        sysfs, procfs = interface_output(left, ["lo", "eth0"]), interface_output(right, ["lo", "eth0"])
        error = (1, "", "request send failed: Permission denied")
        for results, reason in (
            ((error, procfs), "source-unconfirmed"),
            ((sysfs, error), "source-unconfirmed"),
            ((error, error), "source-unconfirmed"),
            (("", procfs), "source-unconfirmed"),
            ((avd.INTERFACE_END + "\n", procfs), "source-unconfirmed"),
            ((sysfs, procfs.replace("0 0 0 0", "broken", 1)), "source-unconfirmed"),
            ((sysfs, procfs[:procfs.index(avd.INTERFACE_END)]), "source-unconfirmed"),
            ((sysfs.replace("eth0", "not an interface"), procfs), "source-unconfirmed"),
            ((sysfs, interface_output(right, ["lo"])), "interface-sets-differ"),
            ((sysfs, subprocess.TimeoutExpired([], 10)), "source-unconfirmed"),
        ):
            with self.subTest(results=results):
                report, read = observe_interfaces(dict(zip((left, right), results)))
                with self.assertRaises(avd.EnvironmentLost):
                    avd.check_no_tun(read, report, "before-install")
                observation = report["tunChecks"][0]
                self.assertEqual(observation["status"], "incomplete")
                self.assertEqual(observation["problem"], reason)
                if error in results:
                    record = next(row for row in observation["sources"].values() if row["exitCode"] == 1)
                    self.assertEqual(record["problem"], "permission-denied")
                    self.assertNotIn("data", record)

    def test_transport_loss_during_interface_preflight_stops_the_other_source(self):
        report = {}
        read = Mock(side_effect=avd.EnvironmentLost("ADB transport changed"))
        with self.assertRaises(avd.EnvironmentLost):
            avd.check_no_tun(read, report, "before-install")
        read.assert_called_once()
        self.assertEqual(report["tunChecks"][0]["problem"], "transport-unconfirmed")

    def test_qwen_evidence_export_uses_existing_manifest_and_keeps_versions(self):
        exporter = load("qwen_export", "scripts/test-lab/export-qwen-evidence.py")
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)
            run = parent / "original"
            run.mkdir()
            original = {"source": {"commit": "a" * 40}, "status": "preparation_error"}
            (run / "status.json").write_text(json.dumps(original), encoding="utf-8")
            environment = {"root": str(PureWindowsPath("C:/", "Users", "fixture-user", "qwen")), "sdkVersion": "34.0.0",
                           "jdkVersion": "17.0.8.1", "ndkVersion": "27.3.13750724", "gradleVersion": "8.13"}
            (run / "environment.json").write_text(json.dumps(environment), encoding="utf-8")
            (run / "emulator.log").write_text("androidboot.qemu.adb.pubkey=synthetic-fixture", encoding="utf-8")
            destination = parent / "trial.zip"
            self.assertEqual(exporter.export_result(run, destination), 3)
            with ZipFile(destination) as archive:
                self.assertIsNone(archive.testzip())
                manifest = json.loads(archive.read("manifest.json"))
                result = json.loads(archive.read("environment.json"))
                self.assertEqual([row["path"] for row in manifest["files"]], ["environment.json", "status.json"])
                self.assertEqual(result["root"], "[REDACTED]")
                self.assertEqual({k: v for k, v in result.items() if k.endswith("Version")},
                                 {k: v for k, v in environment.items() if k.endswith("Version")})
                self.assertEqual(manifest["files"][0]["original"]["sha256"],
                                 hashlib.sha256((run / "environment.json").read_bytes()).hexdigest())
                self.assertNotIn("emulator.log", archive.namelist())
            self.assertTrue((run / "emulator.log").is_file())

    def test_qwen_evidence_export_rejects_unexpected_key_field_in_selected_output(self):
        exporter = load("qwen_export", "scripts/test-lab/export-qwen-evidence.py")
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)
            run = parent / "original"
            run.mkdir()
            (run / "status.json").write_text("{}", encoding="utf-8")
            (run / "build.log").write_text("androidboot.qemu.adb.pubkey=synthetic-fixture", encoding="utf-8")
            destination = parent / "trial.zip"
            with self.assertRaisesRegex(ValueError, "public key field"):
                exporter.export_result(run, destination)
            self.assertFalse(destination.exists())
