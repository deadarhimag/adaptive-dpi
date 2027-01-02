
"""Run the three TRANSPORT-REV-001 cases on an explicitly authorized disposable AVD."""

import argparse
from contextlib import contextmanager
import hashlib
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
from types import ModuleType
from unittest.mock import patch
from uuid import UUID, uuid4


ROOT = Path(__file__).resolve().parents[2]
INFRA_COMMIT = "32dc62c3c850422b8d6185bd0110e1f0e32fbb43"
INFRA_TREE = "ced30f19a0c2834a35c6da0821c6570575e41335"
INFRA_FILES = {
    "avd_guard.py": "2786bb94a4b0eac86cc14034b9be45e73e403084b15bd885460fc061020e84e5",
    "run-avd-tests.py": "07d9fd1629da50253d3ff3cd177c7425ed14e865b2af40a44cd2981a73c57733",
    "check-environment.py": "264ec5c608f6bf89333b1e450c8648c242d547fd66883dac28a58a1c0f5a5de9",
}
APP = "org.adaptivedpi.android"
INSTRUMENTATION = APP + ".test/androidx.test.runner.AndroidJUnitRunner"
CONSENT = ("VpnConsentInstrumentedTest", "grantsVpnThroughAndroidConfirmationDialog", 60)
CASES = (
    ("TunTransportInstrumentedTest", "tcpUdpAndDnsTraverseTunAcrossTwoSessions", 120),
    ("ExtendedTunTransportInstrumentedTest", "repeatedSessionsCarryTcpUdpAndDnsWithoutAccumulatingResources", 195),
    ("ExtendedTunTransportInstrumentedTest", "tcpUploadSurvivesSeventySecondsThroughTun", 135),
)
APK_PATHS = ("app/build/outputs/apk/debug/app-debug.apk",
             "app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk")


def load(name, path):
    spec = spec_from_file_location(name, path)
    result = module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def load_infra(directory):
    sources = {}
    for name, checksum in INFRA_FILES.items():
        sources[name] = (directory / name).read_bytes()
        if hashlib.sha256(sources[name]).hexdigest() != checksum:
            raise ValueError(f"Qwen infrastructure file differs from {INFRA_COMMIT}: {name}")
    guard = ModuleType("avd_guard")
    exec(compile(sources["avd_guard.py"], "avd_guard.py", "exec"), guard.__dict__)
    helper = ModuleType("qwen_avd")
    helper.__file__ = str(directory / "run-avd-tests.py")
    with patch.dict(sys.modules, {"avd_guard": guard}), patch.object(sys, "path", sys.path.copy()):
        exec(compile(sources["run-avd-tests.py"], "run-avd-tests.py", "exec"), helper.__dict__)
    helper.ROOT = ROOT
    doctor = ModuleType("qwen_environment")
    doctor.__file__ = str(directory / "check-environment.py")
    exec(compile(sources["check-environment.py"], "check-environment.py", "exec"), doctor.__dict__)
    doctor.ROOT = ROOT
    return guard, helper, doctor


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def identity(path):
    with path.open("rb") as stream:
        return {"size": path.stat().st_size, "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}


def offline_gradle(environment):
    properties = (ROOT / "gradle/wrapper/gradle-wrapper.properties").read_text(encoding="utf-8").splitlines()
    if r"distributionUrl=https\://services.gradle.org/distributions/gradle-8.13-bin.zip" not in properties:
        raise ValueError("update the approved offline cache location for the configured Gradle distribution")
    # Wrapper 8.13 uses the URL MD5 in base 36 as the cache key. Launch the cached
    # executable directly so Wrapper cannot download a missing distribution.
    home = Path(environment.get("GRADLE_USER_HOME") or Path.home() / ".gradle")
    cache = home / "wrapper/dists/gradle-8.13-bin/5xuhj0ry160q40clulazy9h7d"
    executable = cache / "gradle-8.13/bin" / ("gradle.bat" if os.name == "nt" else "gradle")
    if not (cache / "gradle-8.13-bin.zip.ok").is_file() or not executable.is_file():
        raise ValueError("the exact approved Gradle distribution is absent from the local cache")
    return executable


@contextmanager
def fixture(output):
    log_path = output / "fixture.log"
    with log_path.open("xb") as log:
        child = subprocess.Popen([sys.executable, "-B", "scripts/transport-fixture.py", "--extended", "--trace-tcp"],
                                 cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline and child.poll() is None:
                if b"ready" in log_path.read_bytes().splitlines():
                    break
                time.sleep(0.2)
            else:
                raise ValueError("closed loopback fixture did not become ready")
            yield child
            if child.poll() is not None:
                raise ValueError("closed loopback fixture exited unexpectedly")
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=10)


class EnvironmentLost(ValueError):
    """The original disposable target can no longer be confirmed."""


def instrument(run_adb, validator, case, output, *, consent=False):
    suite, method, timeout = case
    options = (["-e", "verifyFreshVpnConsent", "true"] if consent else
               ["-e", "transportTarget", "10.0.2.2", "-e", "requireTransportFixture", "true"])
    if method == TCP_TRACE_METHOD:
        options += ["-e", "traceTcpReadReset", "true"]
    row = {"scenario": method, "status": "preparation_error", "startedNs": time.monotonic_ns()}
    log = output / f"{method}.log"
    try:
        with log.open("xb") as sink:
            result = run_adb(["shell", "am", "instrument", "-w", "-r", "-e", "class",
                              f"{APP}.{suite}#{method}", *options, INSTRUMENTATION],
                             stdout=sink, stderr=subprocess.STDOUT, timeout=timeout)
        row.update(status="incomplete", processCode=result.returncode)
        completed, _ = validator.read_protocol(log.read_text(encoding="utf-8").replace("\r", ""),
                                                suite=f"{APP}.{suite}", tests={method},
                                                allow_transport_progress=suite == "TunTransportInstrumentedTest")
        code = row["testStatus"] = completed[method]
        if result.returncode == 0:
            row["status"] = "passed" if code == 0 else "skipped" if code in {-3, -4} else "failed"
    except EnvironmentLost as error:
        row.update(status="incomplete", problem=type(error).__name__, environmentLost=True)
    except subprocess.TimeoutExpired as error:
        row.update(status="incomplete", problem=type(error).__name__)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        row["problem"] = type(error).__name__
    row["endedNs"] = time.monotonic_ns()
    return row


LOG_TAGS = ("TunTransportTest", "ExtendedTunTest", "AdaptiveHev", "AdaptiveTun", "TestRunner")
WINDOW_TAG = "QwenTriage"
LOGCAT_BYTES = 1024 * 1024
# Fixed shell command. The device caps the transfer before ADB captures it.
LOGCAT_DUMP = "set -o pipefail || exit 1; " + shlex.join([
    "logcat", "-d", "-b", "main", "-v", "threadtime",
    *(f"{tag}:I" for tag in (*LOG_TAGS, WINDOW_TAG, "chatty")), "*:S",
]) + f" | head -c {LOGCAT_BYTES + 1}"
IP_ADDRESS = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
LOG_ENTRY = re.compile(r"^(\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d+)\s+\d+\s+\d+\s+[VDIWEF]\s+(\w+)\s*: (.*)$")


def retained_window(text, marker):
    """Accept one matching pair in this dump. Coverage is limited to retained tags."""
    lines = text.splitlines()
    matches = [LOG_ENTRY.fullmatch(line) for line in lines]
    bounds = {}
    for label in ("begin", "end"):
        bounds[label] = [index for index, entry in enumerate(matches) if entry is not None
                         and entry.groups()[1:] == (WINDOW_TAG, f"{marker}:{label}")]
    if (len(bounds["begin"]) != 1 or len(bounds["end"]) != 1
            or bounds["begin"][0] >= bounds["end"][0]):
        return None
    start, end = bounds["begin"][0], bounds["end"][0]
    if any(not entry or entry[2] not in LOG_TAGS for entry in matches[start + 1:end]):
        return None
    # Strip process identifiers and limit the export to messages from the selected tags.
    return "\n".join(f"{entry[1]} {entry[2]}: {IP_ADDRESS.sub('[address]', entry[3])}" for entry in matches[start:end + 1]
                     if entry and entry[2] in (*LOG_TAGS, WINDOW_TAG)) + "\n"


def observed_method(run_target, validator, case, output):
    method = case[1]
    marker = uuid4().hex
    proof = {"marker": marker, "status": "incomplete", "hostBeginNs": time.monotonic_ns()}
    row = {"scenario": method, "status": "preparation_error"}
    try:
        run_target(["shell", "log", "-t", WINDOW_TAG, f"{marker}:begin"], check=True, timeout=10)
        row = instrument(run_target, validator, case, output)
        if row.get("environmentLost"):
            return row
        run_target(["shell", "log", "-t", WINDOW_TAG, f"{marker}:end"], check=True, timeout=10)
        proof["hostEndNs"] = time.monotonic_ns()
        capture = run_target(["shell", LOGCAT_DUMP], capture_output=True, timeout=15, recheck=True)
        proof.update(processCode=capture.returncode, bytes=len(capture.stdout), byteLimit=LOGCAT_BYTES)
        if len(capture.stdout) > LOGCAT_BYTES:
            proof["problem"] = "output-limit"
            return row
        if capture.returncode or capture.stderr:
            proof["problem"] = "collector-failed"
            return row
        text = capture.stdout.decode("utf-8")
        window = retained_window(text, marker) if text.endswith("\n") else None
        if window is None:
            proof["problem"] = "window-unconfirmed"
        else:
            (output / f"{method}-android.log").write_text(window, encoding="utf-8")
            if row["status"] in {"passed", "failed", "skipped"}:
                proof["status"] = "bounded"
            else:
                proof["problem"] = "instrumentation-unconfirmed"
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        proof["problem"] = type(error).__name__
        if isinstance(error, EnvironmentLost):
            row["environmentLost"] = True
    finally:
        row["logcat"] = proof
    return row


TCP_TRACE_METHOD = "repeatedSessionsCarryTcpUdpAndDnsWithoutAccumulatingResources"
TCP_TRACE = re.compile(
    r" TunTransportTest: TCP_TRACE session=([0-9a-f-]{36}) attempt=([0-9]{1,3}) "
    r"phase=(connect|write|read) result=([A-Za-z]+) received=([0-5])$"
)
TCP_PHASES = [("connect", "start"), ("connect", "ok"), ("write", "ok"), ("read", "ok")]
TCP_STOP = re.compile(r" ExtendedTunTest: RESOURCE session=((?:warmup|load)-[0-9]+) "
                      r"id=([0-9a-f-]{36}) status=stopping$")
TCP_GROUPS = {"warmup-1": range(0, 4), "warmup-2": range(4, 8),
              **{f"load-{i + 1}": range(8 + i * 12, 20 + i * 12) for i in range(10)}}


def correlate_tcp_attempts(android, fixture_text):
    """Join on the synthetic destination ordinal, with no comparison of clocks."""
    app, host = {}, {}
    stopping = {}
    for line in android.splitlines():
        boundary = TCP_STOP.search(line)
        if boundary:
            label, session = boundary.groups()
            if (str(UUID(session)) != session or session in stopping or label in stopping.values()
                    or label not in TCP_GROUPS):
                raise ValueError("invalid or duplicate session stop")
            stopping[session] = label
        if "TCP_TRACE " not in line:
            continue
        match = TCP_TRACE.search(line)
        if not match:
            raise ValueError("unrecognized client observation")
        session, ordinal, phase, result, size = match.groups()
        attempt = int(ordinal)
        if str(UUID(session)) != session or not 0 <= attempt < 128:
            raise ValueError("client session or attempt outside fixture scope")
        app.setdefault(attempt, []).append((session, phase, result, int(size), session in stopping))
    for line in fixture_text.splitlines():
        if not line.startswith("TCP_EVENT "):
            continue
        event = json.loads(line.removeprefix("TCP_EVENT "))
        if "attempt" not in event:
            continue
        attempt = event["attempt"]
        if type(attempt) is not int or not 0 <= attempt < 128 or event["fixture"] != "echo":
            raise ValueError("fixture attempt outside echo range")
        host.setdefault(attempt, []).append(event)

    connections = {}
    for attempt, items in host.items():
        for event in items:
            connection = event["connection"]
            if type(connection) is not int or connection <= 0:
                raise ValueError("invalid fixture connection")
            connections.setdefault(connection, set()).add(attempt)
    attempts = {}
    for attempt in sorted(app.keys() | host.keys()):
        phases, events = app.get(attempt, []), host.get(attempt, [])
        shape = [(phase, result) for _, phase, result, _, _ in phases]
        # An exception can end the sequence at connect, write, or read.
        normal_prefix = shape[:-1] == TCP_PHASES[:len(shape) - 1]
        failed = (1 < len(shape) <= 4 and shape[-1][0] == TCP_PHASES[len(shape) - 1][0]
                  and shape[-1][1].endswith("Exception"))
        client_bound = len({row[0] for row in phases}) == 1 and normal_prefix and (
            (shape == TCP_PHASES and phases[-1][3] == 5) or (failed and phases[-1][3] < 5)
        ) and all(row[3] == 0 for row in phases if row[1] != "read")
        events_by_name = [event["event"] for event in events]
        host_bound = len({event["connection"] for event in events}) == 1 and events_by_name in (
            ["handler-start", "finish"], ["handler-start", "first-read", "finish"],
        )
        if host_bound:
            start, end = events[0], events[-1]
            for event in events:
                if any(type(event[k]) is not int or event[k] < 0 for k in ("monotonicNs", "received", "payloadReceived", "sent")):
                    raise ValueError("invalid fixture counters")
            host_bound = (
                len(connections[start["connection"]]) == 1
                and all(start[k] == 0 for k in ("received", "payloadReceived", "sent"))
                and all(0 <= event["sent"] <= event["payloadReceived"] == event["received"] <= 5 for event in events)
                and (end["received"] > 0) == (len(events) == 3)
                and (len(events) != 3 or events[1]["received"] > 0)
                and all(left[key] <= right[key] for left, right in zip(events, events[1:])
                        for key in ("monotonicNs", "received", "sent"))
            )
        session_label = stopping.get(phases[-1][0]) if client_bound else None
        generation_confirmed = session_label is not None and attempt in TCP_GROUPS[session_label]
        if not client_bound:
            relationship = "client-unconfirmed"
        elif not generation_confirmed:
            relationship = "generation-unconfirmed"
        elif not host_bound:
            relationship = "fixture-incomplete" if events else "fixture-unobserved"
        elif not any(phase == "write" for phase, _ in shape) and events[-1]["received"] > 0:
            relationship = "contradictory-stages"
        elif phases[-1][3] > events[-1]["sent"] or (shape == TCP_PHASES and events[-1]["received"] != 5):
            relationship = "contradictory-byte-counts"
        else:
            relationship = "matched"
        attempts[str(attempt)] = {
            "clientConfirmed": client_bound, "fixtureConfirmed": host_bound, "relationship": relationship,
            "generation": session_label,
            "terminalBeforeStop": bool(generation_confirmed and not phases[-1][4]),
            "client": phases,
            "fixture": [{key: event[key] for key in ("connection", "event", "monotonicNs", "received",
                         "payloadReceived", "sent", "error", "errno")} for event in events],
        }
    planned = [str(i) for label in TCP_GROUPS if label in stopping.values() for i in TCP_GROUPS[label]]
    return {"scope": "synthetic TCP destination ordinal and stopped generation", "attempts": attempts,
            "coverage": {"stoppedGenerations": list(stopping.values()), "scheduled": len(planned),
                         "withoutMatchedEvidence": [i for i in planned if attempts.get(i, {}).get("relationship") != "matched"]}}


def observed_failure(attempts):
    return any(row["clientConfirmed"] and row["terminalBeforeStop"] and row["client"][-1][2].endswith("Exception")
               and row["relationship"] in {"matched", "fixture-unobserved"} for row in attempts.values())


def trace_complete(attempts, verdict):
    if not attempts or any(row["relationship"] != "matched" for row in attempts.values()):
        return False
    if verdict == "passed":
        return len(attempts) == 128 and all(
            row["terminalBeforeStop"] and row["client"][-1][1:4] == ("read", "ok", 5)
            for row in attempts.values()
        )
    if verdict == "failed":
        generations = {row["generation"] for row in attempts.values()}
        expected = {str(i) for label in generations for i in TCP_GROUPS[label]}
        return set(attempts) == expected and observed_failure(attempts)
    return False


TCP_RELAY = re.compile(r" ExtendedTunTest: TCP_RELAY session=([0-9a-f-]{36}) attempt=([0-9]{1,3}) "
                       r"(?:phase=first-read bytes=([0-9]+)|phase=outcome stage=(CONNECT|NO_RESPONSE|FIRST_CHUNK|EXCHANGED) "
                       r"sent=([0-9]+) read=([0-9]+) connectMs=([0-9]+) "
                       r"category=([A-Z_]+|null) code=([A-Z_]+|null) errno=(-?[0-9]+|null) operation=([A-Z_]+|null))$")


def relay_boundaries(android, attempts):
    result = {}
    for line in android.splitlines():
        if "TCP_RELAY" not in line:
            continue
        match = TCP_RELAY.search(line)
        if not match:
            return {"status": "incomplete", "problem": "invalid-or-overflowed-relay-capture", "attempts": result}
        session, ordinal, incoming, stage, sent, read, connect, category, code, errno, operation = match.groups()
        attempt = attempts.get(ordinal, {})
        if not attempt.get("clientConfirmed") or session != attempt["client"][0][0]:
            return {"status": "incomplete", "problem": "unconfirmed-relay-generation-or-attempt", "attempts": result}
        row = result.setdefault(ordinal, {})
        key = "firstRead" if incoming is not None else "outcome"
        if key in row:
            return {"status": "incomplete", "problem": "duplicate-relay-boundary", "attempts": result}
        row[key] = int(incoming) if incoming is not None else {
            "stage": stage, "outboundSent": int(sent), "outboundRead": int(read), "connectMs": int(connect),
            "category": category, "code": code, "errno": None if errno == "null" else int(errno), "operation": operation,
        }
    for ordinal, row in result.items():
        outcome = row.get("outcome")
        first = row.get("firstRead")
        attempt = attempts[ordinal]
        terminal = attempt["client"][-1]
        no_write = not any(phase[1] == "write" for phase in attempt["client"])
        row["consistent"] = False
        if no_write and (first is not None or (outcome and (outcome["outboundSent"] or outcome["outboundRead"]))):
            row["relationship"] = "contradictory-stages"
            continue
        if outcome is None:
            row["relationship"] = "outcome-unobserved"
            continue
        host = attempt["fixture"][-1] if attempt["fixtureConfirmed"] else None
        sent, read, stage = (outcome[k] for k in ("outboundSent", "outboundRead", "stage"))
        category = outcome["category"]
        if ((first is not None and not 0 < first <= 5) or not 0 <= sent <= 5 or not terminal[3] <= read <= 5
                or (stage == "CONNECT" and (first is not None or sent or read or category == "null"))
                or ((stage in {"FIRST_CHUNK", "EXCHANGED"}) != (read > 0))
                or (terminal[1:4] == ("read", "ok", 5) and (sent, read) != (5, 5))):
            row["relationship"] = "contradictory-byte-counts"
        elif first is None and sent > 0:
            row["relationship"] = "first-read-unobserved"
        elif host is None:
            row["relationship"] = "fixture-unconfirmed"
        elif host["received"] > sent or read > host["sent"]:
            # The counters count completed writes. An exception can hide progress made by that call.
            partial_write = ((host["received"] <= sent or outcome["operation"] == "WRITE")
                             and (read <= host["sent"] or host["error"] is not None))
            row["relationship"] = "partial-write-unconfirmed" if partial_write else "contradictory-byte-counts"
        else:
            row["relationship"] = "matched"
        row["consistent"] = row["relationship"] == "matched"
    missing = sorted(attempts.keys() - {i for i, row in result.items() if row.get("consistent")}, key=int)
    return {"status": "observed" if result and not missing else "incomplete",
            "attempts": result, "withoutMatchedEvidence": missing}


def collect_tcp_trace(output, verdict):
    android = output / f"{TCP_TRACE_METHOD}-android.log"
    if not android.is_file():
        return {"status": "incomplete", "problem": "window-unconfirmed"}
    try:
        with (output / "fixture.log").open("rb") as host:
            raw = host.read(LOGCAT_BYTES + 1)
        if len(raw) > LOGCAT_BYTES:
            return {"status": "incomplete", "problem": "fixture-output-limit"}
        log = android.read_text(encoding="utf-8")
        observed = correlate_tcp_attempts(log, raw.decode())
        attempts = observed["attempts"]
        relay = relay_boundaries(log, attempts)
        observed["relay"] = relay
        unreliable = {i for i, row in relay["attempts"].items()
                      if row.get("relationship", "").startswith("contradictory-")}
        partial = verdict == "failed" and observed_failure(
            {i: row for i, row in attempts.items() if i not in unreliable}
        )
        confirmed = trace_complete(attempts, verdict) and not observed["coverage"]["withoutMatchedEvidence"]
        if verdict == "passed":
            confirmed = confirmed and relay["status"] == "observed" and relay["attempts"].keys() == attempts.keys()
        if verdict == "failed":
            confirmed = confirmed and relay["status"] == "observed" and any(
                observed_failure({i: attempts[i]}) for i in relay["attempts"]
            )
        status = "observed" if confirmed else "partial" if partial else "incomplete"
        return {"status": status, "confirmedClientFailure": partial, **observed}
    except (OSError, ValueError, KeyError, TypeError) as error:
        return {"status": "incomplete", "problem": type(error).__name__}


def package_paths(run_adb):
    result = run_adb(["shell", "pm", "list", "packages", APP], capture_output=True, text=True, timeout=10, check=True)
    lines = result.stdout.splitlines()
    if any(not line.startswith("package:") for line in lines):
        raise EnvironmentLost("unexpected package inventory")
    return set(lines) & {f"package:{APP}", f"package:{APP}.test"}


INTERFACE_END = "ADPI_INTERFACE_LIST_END"
INTERFACE_SOURCES = {
    "/sys/class/net": "ls -1 /sys/class/net",
    "/proc/net/dev": "cat /proc/net/dev",
}
PROC_HEADERS = (
    ("Inter-", "Receive", "Transmit"),
    ("face", "bytes packets errs drop fifo frame compressed multicast",
     "bytes packets errs drop fifo colls carrier compressed"),
)
INTERFACE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,14}")


def parse_interfaces(source, stdout):
    lines = stdout.splitlines()
    if not lines or lines[-1] != INTERFACE_END or not stdout.endswith("\n"):
        raise ValueError("missing-completion-marker")
    raw = lines[:-1]
    if not raw:
        raise ValueError("empty-source")
    if source == "/proc/net/dev":
        headers = tuple(tuple(" ".join(field.split()) for field in line.split("|")) for line in raw[:2])
        if headers != PROC_HEADERS:
            raise ValueError("malformed-proc-header")
        names = []
        for line in raw[2:]:
            name, separator, counters = line.partition(":")
            fields = counters.split()
            if not separator or len(fields) != 16 or any(not re.fullmatch(r"[0-9]{1,20}", field) for field in fields):
                raise ValueError("malformed-proc-row")
            names.append(name.strip())
    else:
        names = raw
    if not names or any(not INTERFACE_NAME.fullmatch(name) for name in names):
        raise ValueError("malformed-interface-name")
    if len(set(names)) != len(names) or "lo" not in names:
        raise ValueError("duplicate-interface-or-missing-loopback")
    return sorted(names), raw


def check_no_tun(run_adb, report, phase):
    observation = {"phase": phase, "status": "incomplete", "sources": {}}
    report.setdefault("tunChecks", []).append(observation)
    for source, command in INTERFACE_SOURCES.items():
        record = observation["sources"][source] = {"exitCode": None}
        try:
            result = run_adb(["shell", f"{command} && echo {INTERFACE_END}"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
        except EnvironmentLost:
            record["problem"] = observation["problem"] = "transport-unconfirmed"
            raise
        except (OSError, subprocess.SubprocessError) as error:
            record["problem"] = type(error).__name__
            continue

        record["exitCode"] = result.returncode
        record["stdout"] = {"characters": len(result.stdout),
                            "sha256Utf8": hashlib.sha256(result.stdout.encode()).hexdigest()}
        if result.returncode or result.stderr:
            record["problem"] = ("permission-denied" if "permission denied" in (result.stderr + result.stdout).lower()
                                 else "command-failed")
            continue
        if len(result.stdout) > 65536:
            record["problem"] = "source-too-large"
            continue
        try:
            record["interfaces"], record["data"] = parse_interfaces(source, result.stdout)
        except ValueError as error:
            record["problem"] = str(error)

    left, right = observation["sources"].values()
    if not all("interfaces" in record for record in (left, right)):
        observation["problem"] = "source-unconfirmed"
    elif left["interfaces"] != right["interfaces"]:
        observation["problem"] = "interface-sets-differ"
    elif any(re.fullmatch(r"tun[0-9]+", name) for name in left["interfaces"]):
        observation.update(status="present", problem="visible-tun-interface")
    else:
        observation["status"] = "absent"
        return
    raise EnvironmentLost("clean Android TUN interface state not confirmed")

def cleanup_packages(run_target, report):
    report["cleanup"] = "incomplete"
    problems = report["cleanupErrors"] = []
    try:
        for package in sorted(package_paths(run_target), reverse=True):
            name = package.removeprefix("package:")
            try:
                run_target(["uninstall", name], check=True, timeout=20)
            except EnvironmentLost:
                raise
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                problems.append({"package": name, "problem": type(error).__name__})
        if not package_paths(run_target):
            report["cleanup"] = "packages-removed"
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        problems.append({"problem": type(error).__name__})


def target_transport(guard, adb, serial):
    try:
        def listed_id():
            result = subprocess.run([adb, "devices", "-l"], capture_output=True, text=True, timeout=10, check=True)
            matches = [token.split(":", 1)[1] for line in result.stdout.splitlines()
                       if line.split()[:2] == [serial, "device"] for token in line.split()[2:]
                       if re.fullmatch(r"transport_id:[1-9][0-9]*", token)]
            if len(matches) != 1:
                raise ValueError("AVD transport identity is ambiguous")
            return matches[0]

        transport = listed_id()
        if guard.resolve_target(adb, serial) != serial or listed_id() != transport:
            raise ValueError("AVD identity changed during confirmation")
        return transport
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        raise EnvironmentLost("unconfirmed emulator transport") from error


def run_avd(guard, installer, serial, output, report):
    validator = load("extended_result", ROOT / ".github/scripts/verify-extended-transport-results.py")
    adb = installer.default_adb()
    transport = target_transport(guard, adb, serial)
    lost = False

    def verify_transport():
        nonlocal lost
        if lost:
            raise EnvironmentLost("original AVD transport already lost")
        try:
            if target_transport(guard, adb, serial) != transport:
                raise EnvironmentLost("original AVD transport changed")
        except EnvironmentLost:
            lost = True
            raise

    def run_target(args, *, recheck=False, **options):
        verify_transport()
        result = subprocess.run([adb, "-t", transport, *args], **options)
        if recheck:
            verify_transport()
        return result

    if package_paths(run_target):
        raise ValueError("requires a disposable AVD without pre-existing project packages")
    environment = {}
    for name, prop in (("api", "ro.build.version.sdk"), ("abi", "ro.product.cpu.abi")):
        result = run_target(["shell", "getprop", prop], capture_output=True, text=True, timeout=10, check=True)
        environment[name] = result.stdout.strip()
    report["avd"] = environment
    if environment != {"api": "34", "abi": "x86_64"}:
        raise ValueError("this trial requires the verified Android API 34 x86_64 profile")
    check_no_tun(run_target, report, "before-install")
    with fixture(output) as child:
        try:
            with (output / "install.log").open("x", encoding="utf-8") as log:
                # Qwen validates both APKs and the selected serial before issuing guarded install calls.
                def record(command, **options):
                    if command[:3] != [adb, "-s", serial] or command[3:5] != ["install", "-r"]:
                        raise EnvironmentLost("unexpected installer target or operation")
                    return run_target(command[3:], **options, stdout=log, stderr=subprocess.STDOUT, timeout=60)

                with patch.object(installer, "run", record):
                    if installer.main(["--serial", serial, "--adb", adb, "--install-only"]):
                        raise ValueError("Qwen guarded installation failed")
            expected_packages = {f"package:{APP}", f"package:{APP}.test"}
            if package_paths(run_target) != expected_packages:
                raise ValueError("both trial packages must be installed")
            run_target(["shell", "pm", "grant", APP, "android.permission.POST_NOTIFICATIONS"], check=True, timeout=10)
            report["consent"] = instrument(run_target, validator, CONSENT, output, consent=True)
            if report["consent"]["status"] != "passed":
                raise ValueError("fresh system VPN consent failed")
            report["status"] = "incomplete"
            for case in CASES:
                if child.poll() is not None or package_paths(run_target) != expected_packages:
                    raise EnvironmentLost("fixture or trial packages unavailable")
                check_no_tun(run_target, report, f"before:{case[1]}")
                row = observed_method(run_target, validator, case, output)
                report["cases"][case[1]] = row
                save(output / "partial.json", report)
                if row["status"] not in {"passed", "failed", "skipped"} or row.get("environmentLost"):
                    break
                check_no_tun(run_target, report, f"after:{case[1]}")
        finally:
            cleanup_packages(run_target, report)
            report["cleanupTun"] = "incomplete"
            try:
                check_no_tun(run_target, report, "after-cleanup")
                report["cleanupTun"] = "absent"
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                report["cleanupErrors"].append({"step": "check-tun", "problem": type(error).__name__})


def trial_status(report):
    rows = report["cases"].values()
    if (report["cleanup"] != "packages-removed" or report["cleanupTun"] != "absent" or report["cleanupErrors"]
            or any(row["status"] not in {"passed", "failed"} or row["logcat"]["status"] != "bounded"
                   for row in rows)):
        return "incomplete"
    return "failed" if any(row["status"] == "failed" for row in rows) else "passed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", nargs=6, required=True,
                        metavar=("ZIP", "MANIFEST", "COMMIT", "TREE", "ZIP_SHA256", "MANIFEST_SHA256"))
    parser.add_argument("--infra", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--serial")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--execute-avd", action="store_true")
    action.add_argument("--check-environment", action="store_true")
    args = parser.parse_args()
    if args.execute_avd and not re.fullmatch(r"emulator-[0-9]+", args.serial or ""):
        parser.error("--execute-avd requires an explicit emulator serial")
    output = args.output.resolve()
    if output.is_relative_to(ROOT):
        parser.error("output must be outside the source snapshot")
    output.mkdir()
    snapshot_version = load("snapshot", ROOT / "scripts/test-lab/verify-source.py")
    report = {"infra": {"commit": INFRA_COMMIT, "tree": INFRA_TREE, "hashes": INFRA_FILES},
              "status": "preparation_error", "cases": {case[1]: {"status": "not_started"} for case in CASES}}
    snapshot = None
    try:
        archive, manifest, commit, tree, zip_sha, manifest_sha = args.snapshot
        verified = snapshot_version.authenticated(Path(archive), Path(manifest), commit, tree, zip_sha, manifest_sha)
        snapshot = snapshot_version.SourceSnapshot(verified, manifest_sha)
        report["source"] = snapshot.revision(ROOT, generated=True)
        guard, installer, doctor = load_infra(args.infra.resolve())
        if args.check_environment or args.execute_avd:
            gradle = offline_gradle(os.environ)
            if doctor.main(["--profile", "build", "--report", str(output / "environment.json")]):
                raise ValueError("Qwen environment build profile failed")
        if not args.execute_avd:
            report["status"] = "inputs_verified"
        else:
            if any((ROOT / path).exists() for path in APK_PATHS):
                raise ValueError("requires a fresh build directory to bind APKs to the snapshot")
            subprocess.run([sys.executable, "-B", "scripts/prepare-hev.py", "--check"], cwd=ROOT, check=True)
            with (output / "build.log").open("xb") as log:
                subprocess.run([str(gradle), "--offline", "--no-daemon", "--no-configuration-cache",
                                "-Pandroid.builder.sdkDownload=false", ":app:assembleDebug", ":app:assembleDebugAndroidTest"],
                               cwd=ROOT,
                               stdout=log, stderr=subprocess.STDOUT, check=True, timeout=600)
            report["apk"] = {Path(path).name: identity(ROOT / path) for path in APK_PATHS}
            snapshot.revision(ROOT, generated=True)
            run_avd(guard, installer, args.serial, output, report)
            report["status"] = trial_status(report)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        report["problem"] = type(error).__name__
        print(f"AVD trial stopped: {type(error).__name__}", file=sys.stderr)
    finally:
        if args.execute_avd and ((output / "fixture.log").is_file() or report["status"] in {"passed", "failed"}):
            try:
                trace = collect_tcp_trace(output, report["cases"][TCP_TRACE_METHOD]["status"])
                save(output / "tcp-trace.json", trace)
                report["tcpTrace"] = trace["status"]
            except OSError:
                report["tcpTrace"] = "incomplete"
            if report["status"] in {"passed", "failed"} and report["tcpTrace"] != "observed":
                report["status"] = "incomplete"
        if snapshot is not None and "source" in report:
            try:
                report["endSource"] = snapshot.revision(ROOT, generated=True)
            except (OSError, ValueError):
                report["status"] = "source_changed"
        save(output / "status.json", report)
    return int(report["status"] not in {"inputs_verified", "passed"})


if __name__ == "__main__":
    sys.exit(main())
