"""Use one loopback Echo fixture and verify the addressed Android session scenario."""

import importlib.util
from ipaddress import IPv4Address
from pathlib import Path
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
                capture = process.stdout.read(MAX_CAPTURE + 1)
                process.stdout.close()
                status = process.wait()
            try:
                if status:
                    raise ValueError("Addressed session instrumentation did not complete")
                verify_instrumentation(capture)
            except ValueError:
                if failure_file is not None:
                    stage = addressed_failure_stage(capture, SUITE, METHOD, EVIDENCE, FAILURE,
                                                    {"echo", "after-echo", "stop", "save", "cancel", "cleanup"})
                    if status and stage == "verification":
                        stage = "unknown"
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
