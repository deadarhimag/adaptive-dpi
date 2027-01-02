"""Project one allowlisted Extended failure when the legacy alias is unavailable."""
from __future__ import annotations

import argparse
import importlib.util
import re
from pathlib import Path


METHOD = "repeatedSessionsCarryTcpUdpAndDnsWithoutAccumulatingResources"
COLLECTOR = re.compile(rb"stop=requested\nexit=(?:0|143)\nfilter=0\n")
MARKER = re.compile(
    rb"repeatedWorkerFailure area=(TCP|UDP|DNS) cause=(connect|socketTimeout|eof|socket|io|assertion)\n"
)
AWAIT_FRAME = re.compile(
    r"^java\.util\.concurrent\.ExecutionException(?::[^\n]*)?\n"
    r"(?:[\t ]+at (?!org\.adaptivedpi\.)[^\n]+\n)*"
    r"[\t ]+at java\.util\.concurrent\.FutureTask\.get\(FutureTask\.java:[1-9][0-9]*\)\n"
    r"[\t ]+at org\.adaptivedpi\.android\.ExtendedTunTransportInstrumentedTest"
    r"\.exerciseSession\(ExtendedTunTransportInstrumentedTest\.kt:[1-9][0-9]*\)\n",
    re.MULTILINE,
)


SESSION = re.compile(
    rb"repeatedSessionTimeout (?:"
    rb"phase=(engineRunning|fixtureRoute|sessionIdle) iteration=(?:preflight|warmup/[12]|measured/(?:[1-9]|10))|"
    rb"phase=(preflightReceiverWait|preflightReceiverReleased|preflightSnapshot|preflightJournal) iteration=preflight|"
    rb"phase=(resourceSettle) iteration=measured/(?:[1-9]|10))\n"
)
IMMEDIATE_CAUSE = re.compile(r"^Caused by: ([A-Za-z_$][A-Za-z0-9_$.]*)(?::[^\n]*)?\n", re.MULTILINE)
WORKER_CAUSES = {
    "java.net.ConnectException": "connect",
    "java.net.SocketTimeoutException": "socketTimeout",
    "java.io.EOFException": "eof",
    "java.net.SocketException": "socket",
    "java.io.IOException": "io",
    "java.lang.AssertionError": "assertion",
    "org.junit.internal.ArrayComparisonFailure": "assertion",
}
PRIMARY_TIMEOUT = re.compile(
    r"^INSTRUMENTATION_STATUS: stack=kotlinx\.coroutines\.TimeoutCancellationException(?::[^\n]*)?\n",
    re.MULTILINE,
)


def load_verifier():
    location = Path(__file__).with_name("verify-extended-transport-results.py")
    spec = importlib.util.spec_from_file_location("extended_verifier", location)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def bounded(path, limit):
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("input exceeds limit")
    return raw


def optional_marker(path):
    try:
        return bounded(path, 1024)
    except FileNotFoundError:
        return b""


def matching_terminal_trace(protocol, verifier):
    status = re.findall(
        rf"^INSTRUMENTATION_STATUS: stack=({verifier.TRACE})(?=\nINSTRUMENTATION_STATUS: stream=)",
        protocol, re.MULTILINE,
    )
    final = re.findall(
        rf"^1\) {METHOD}\({re.escape(verifier.SUITE)}\)\n({verifier.TRACE})(?=\nFAILURES!!!\n)",
        protocol, re.MULTILINE,
    )
    return status[0] if len(status) == 1 and status == final else None


def project(directory, verifier):
    if not COLLECTOR.fullmatch(bounded(directory / "extended-live-log-status.txt", 64)):
        return None
    if bounded(directory / "extended-live.log", 1024):
        return None
    worker = optional_marker(directory / "repeated-worker-failure.log")
    session = optional_marker(directory / "repeated-session-timeouts.log")
    if bool(worker) == bool(session):
        return None
    protocol = bounded(directory / "extended-instrumentation.log", 256 * 1024).decode("utf-8")
    if re.search(r"::|##\[|[\x00-\x08\x0b-\x1f\x7f]", protocol):
        return None
    completed, _ = verifier.read_protocol(protocol)
    if [method for method, status in completed.items() if status != 0] != [METHOD]:
        return None
    if completed[METHOD] != -2 or not verifier.has_framed_failure(protocol, completed, METHOD):
        return None
    trace = matching_terminal_trace(protocol, verifier)
    if trace is None:
        return None
    if worker:
        marker = MARKER.fullmatch(worker)
        if marker is None or AWAIT_FRAME.match(trace) is None:
            return None
        area, cause = (value.decode("ascii") for value in marker.groups())
        direct = IMMEDIATE_CAUSE.search(trace)
        if direct is None or WORKER_CAUSES.get(direct[1]) != cause:
            return None
        return f"classification=suite-worker stage={area} cause={cause}"

    marker = SESSION.fullmatch(session)
    if marker is None or len(PRIMARY_TIMEOUT.findall(protocol)) != 1:
        return None
    phase, = (value.decode("ascii") for value in marker.groups() if value is not None)
    return f"classification=suite-session-timeout stage={phase}"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        result = project(args.directory, load_verifier())
    except (OSError, ValueError):
        return
    if result is not None:
        print(result)


if __name__ == "__main__":
    main()
