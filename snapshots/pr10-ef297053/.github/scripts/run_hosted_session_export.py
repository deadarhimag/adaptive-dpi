"""Use one loopback Echo fixture and verify the addressed Android session scenario."""

import importlib.util
from ipaddress import IPv4Address
from pathlib import Path
import os
import re
import socket
import subprocess
import sys
import threading

from hosted_export_stage import addressed_failure_stage


ECHO = b"echo!"
SUITE = "org.adaptivedpi.android.HostedSessionExportInstrumentedTest"
METHOD = "exportsOneSessionAfterEchoAndStopThroughDownloads"
EVIDENCE = "INSTRUMENTATION_STATUS: hostedSessionEvidence="
FAILURE = "INSTRUMENTATION_STATUS: hostedSessionFailure="
EXPECTED = EVIDENCE + "ECHO_AFTER_ECHO_STOP_IDLE_DOWNLOADS_SAVE_CANCEL"
STATUS = "INSTRUMENTATION_STATUS_CODE: "
MAX_CAPTURE = 65536


def echo_exchange(connection):
    with connection:
        connection.settimeout(4)
        frame = bytearray()
        while len(frame) < len(ECHO):
            part = connection.recv(len(ECHO) - len(frame))
            if not part:
                raise ValueError("Incomplete Echo request")
            frame.extend(part)
        if frame != ECHO:
            raise ValueError("Unexpected Echo request")
        connection.sendall(ECHO)
        if connection.recv(1):
            raise ValueError("Unexpected data after Echo")
        connection.shutdown(socket.SHUT_WR)


class Fixture:
    def __init__(self):
        self.listener = socket.socket()
        try:
            self.listener.bind(("127.0.0.1", 0))
            self.listener.listen(4)
            self.listener.settimeout(0.25)
            self.port = self.listener.getsockname()[1]
        except OSError:
            self.listener.close()
            raise
        self.cleanup_failed = False
        self.stop = threading.Event()
        self.complete = threading.Event()
        self.invalid = threading.Event()
        self.worker = threading.Thread(target=self.serve, name="HostedEcho", daemon=True)

    def __enter__(self):
        self.worker.start()
        return self

    def serve(self):
        while True:
            try:
                connection, _ = self.listener.accept()
            except TimeoutError:
                if self.stop.is_set():
                    return
                continue
            except OSError:
                self.invalid.set()
                return
            if self.stop.is_set() or self.complete.is_set():
                connection.close()
                self.invalid.set()
                continue
            try:
                echo_exchange(connection)
            except (OSError, ValueError):
                self.invalid.set()
            else:
                self.complete.set()

    def __exit__(self, exception_type, _value, _trace):
        self.stop.set()
        self.worker.join(5)
        try:
            self.listener.close()
        except OSError:
            self.cleanup_failed = True
            if exception_type is None:
                raise
        else:
            self.cleanup_failed = self.worker.is_alive()
        if exception_type is None and (
            self.cleanup_failed or not self.complete.is_set() or self.invalid.is_set()
        ):
            raise ValueError("Exactly one fixture exchange was not confirmed")


def verify_instrumentation(capture):
    if len(capture) > MAX_CAPTURE or not capture.endswith(b"\n") or b"\0" in capture:
        raise ValueError("Invalid instrumentation capture")
    lines = capture.decode("utf-8").splitlines()
    if any(line.startswith(FAILURE) for line in lines):
        raise ValueError("An addressed failure cannot qualify a session")
    markers = [index for index, line in enumerate(lines) if line.startswith(EVIDENCE)]
    codes = [(index, line.removeprefix(STATUS)) for index, line in enumerate(lines) if line.startswith(STATUS)]
    if len(markers) != 1 or [code for _, code in codes] != ["1", "2", "0"]:
        raise ValueError("Expected one addressed result")
    index = markers[0]
    if lines[index] != EXPECTED or not codes[0][0] < index or codes[1][0] != index + 1:
        raise ValueError("Unexpected addressed result")

    path = Path(__file__).with_name("verify-extended-transport-results.py")
    spec = importlib.util.spec_from_file_location("transport_protocol", path)
    protocol = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(protocol)
    completed, _ = protocol.read_protocol("\n".join(lines[:index] + lines[index + 2:]), SUITE, {METHOD})
    if completed != {METHOD: 0}:
        raise ValueError("Addressed session scenario did not pass")


PROGRESS_KEY = b"INSTRUMENTATION_STATUS: hostedSessionProgress="
PROGRESS_ORDER = {
    key.encode("ascii"): (index, stage)
    for index, (key, stage) in enumerate((
        ("session-setup", "setup"),
        ("vpn-consent", "vpn-consent"),
        ("notification-dialog", "notification-dialog"),
        ("vpn-return", "vpn-return"),
        ("engine-ready", "engine-ready"),
        ("baseline", "baseline"),
        ("echo", "echo"),
        ("after-echo", "after-echo"),
        ("stop", "stop"),
        ("save", "save"),
        ("cancel", "cancel"),
    ))
}


def session_method_started(lines):
    expected = {
        b"class": SUITE.encode("ascii"), b"test": METHOD.encode("ascii"),
        b"current": b"1", b"numtests": b"1", b"id": b"AndroidJUnitRunner",
    }
    observed = {}
    prefix = b"INSTRUMENTATION_STATUS: "
    for line in lines:
        if line.startswith((b"INSTRUMENTATION_STATUS_CODE:", b"INSTRUMENTATION_RESULT:",
                            b"INSTRUMENTATION_CODE:", b"INSTRUMENTATION_ABORTED:", b"INSTRUMENTATION_FAILED:")):
            return False
        if not line.startswith(prefix):
            continue
        key, _, value = line.removeprefix(prefix).rstrip(b"\r\n").partition(b"=")
        if key in expected:
            if key in observed or expected[key] != value:
                return False
            observed[key] = value
        elif key != b"stream":
            return False
    return observed == expected


def read_session_capture(stream, progress):
    """Remove only addressed progress bundles. The existing verdict sees all other bytes."""
    lines = []
    remaining = MAX_CAPTURE + 1
    started = False
    can_report = False
    last = -1
    previous_stage = None
    while remaining > 0 and (line := stream.readline(remaining)):
        remaining -= len(line)
        if not started and line.rstrip(b"\r\n") == b"INSTRUMENTATION_STATUS_CODE: 1":
            started = True
            can_report = session_method_started(lines)
        elif can_report and line.startswith(PROGRESS_KEY):
            key = line.removeprefix(PROGRESS_KEY).rstrip(b"\r\n")
            phase = PROGRESS_ORDER.get(key)
            framed = line in (PROGRESS_KEY + key + b"\n", PROGRESS_KEY + key + b"\r\n")
            terminal = stream.readline(remaining) if remaining else b""
            remaining -= len(terminal)
            valid_end = terminal in (b"INSTRUMENTATION_STATUS_CODE: 2\n", b"INSTRUMENTATION_STATUS_CODE: 2\r\n")
            if framed and phase is not None and phase[0] > last and valid_end:
                last, name = phase
                if previous_stage is not None:
                    progress("done", previous_stage)
                progress("start", name)
                previous_stage = name
                continue
            lines.extend((line, terminal))
            can_report = False
            continue
        elif started and line.strip():
            can_report = False
        lines.append(line)
    if remaining == 0:
        # Keep the original size limit even if many progress bundles were removed.
        return b"\0" * (MAX_CAPTURE + 1), previous_stage
    return b"".join(lines), previous_stage


def emit_session_progress(event, stage):
    fd = ()
    if os.name == "posix" and os.environ.get("ADPI_CI_PROGRESS_FD") == "9":
        try:
            os.fstat(9)
            fd = (9,)
        except OSError:
            pass
    try:
        subprocess.run(["bash", "-c",
                        'source .github/scripts/ci-progress.sh; ci_progress hosted-session "$1" "$2"',
                        "hosted-session-progress", event, stage],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       pass_fds=fd, timeout=1, check=False)
    except (OSError, subprocess.SubprocessError):
        pass


def run(adb, serial, user, fixture_host, failure_file=None):
    if serial != "emulator-5558" or not re.fullmatch(r"[0-9]+", user):
        raise ValueError("Unexpected qualification guest")
    target = str(IPv4Address(fixture_host))
    fixture = Fixture()
    stage = "unknown"
    try:
        with fixture:
            command = [
                "timeout", "-k", "3s", "180s", adb, "-s", serial, "shell", "am", "instrument",
                "--user", user, "-w", "-r", "-e", "hostedSessionExport", "true",
                "-e", "transportTarget", target, "-e", "sessionEchoPort", str(fixture.port),
                "-e", "class", f"{SUITE}#{METHOD}",
                "org.adaptivedpi.android.test/androidx.test.runner.AndroidJUnitRunner",
            ]
            with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
                capture, last_progress = read_session_capture(process.stdout, emit_session_progress)
                process.stdout.close()
                status = process.wait()
            try:
                if status:
                    raise ValueError("Addressed session instrumentation did not complete")
                verify_instrumentation(capture)
                if last_progress is not None:
                    emit_session_progress("done", last_progress)
            except ValueError:
                if failure_file is not None:
                    stage = addressed_failure_stage(capture, SUITE, METHOD, EVIDENCE, FAILURE,
                                                    {"session-setup", "vpn-consent", "notification-dialog", "vpn-return",
                                                     "engine-ready", "baseline", "echo", "after-echo",
                                                     "stop", "save", "cancel", "cleanup"},
                                                    command_status=status, capture_to_eof=True)
                raise
            stage = "verification"
    except (OSError, ValueError, subprocess.SubprocessError):
        if fixture.cleanup_failed:
            stage = "cleanup"
        if failure_file is not None and stage != "unknown":
            try:
                Path(failure_file).write_text(stage + "\n", encoding="ascii", newline="\n")
            except OSError:
                pass
        raise


if __name__ == "__main__":
    try:
        run(*sys.argv[1:])
    except (OSError, ValueError, subprocess.SubprocessError):
        sys.exit("Hosted VPN session export was not confirmed")
