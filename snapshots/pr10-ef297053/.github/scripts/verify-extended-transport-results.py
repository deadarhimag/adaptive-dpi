import argparse
import json
import os
import re
import stat
import time
import uuid
from pathlib import Path
from xml.etree import ElementTree as ET


SUITE = "org.adaptivedpi.android.ExtendedTunTransportInstrumentedTest"
LONG_DIAL_METHOD = "fullyIdleTcpClosesThroughTunAndReleasesTheConnection"
# Public codes for the synthetic Extended catalogue, kept stable if the test order changes.
EXTENDED_CASES = {
    "E01": "tcpDownloadSurvivesSeventySecondsThroughTun",
    "E02": "tcpUploadSurvivesSeventySecondsThroughTun",
    "E03": LONG_DIAL_METHOD,
    "E04": "stopClosesTcpHeldInPrepareBeforeServerAccepts",
    "E05": "stopCancelsAnAlreadyBlockingSystemConnect",
    "E06": "delayedNativePollWarnsAndStopKeepsResourcesUntilMutexReturns",
    "E07": "repeatedSessionsCarryTcpUdpAndDnsWithoutAccumulatingResources",
    "E08": "blockedSocketCleanupDoesNotHoldVpnRouteOrAdmitAnotherSession",
}
TESTS = set(EXTENDED_CASES.values())
SAF_SUITE = "org.adaptivedpi.android.SafFixtureInstrumentedTest"
SAF_TESTS = {
    "startsInTestPackageAndReceivesExactBytesAfterRelease",
    "requestedOpenAndWriteFailuresAreObservableWithoutFixtureError",
    "prematureAndFaultedPipesFailWithoutPublishingADigest",
    "resetRetiresBothReadingAndBlockedWorkersAndTimeoutIsAnError",
}


STATUS_FIELDS = {"id", "numtests", "current", "class", "test"}
TRANSPORT_EVENTS = {"transportPhase", "transportProgress"}
OUTCOMES = {0: None, -1: "error", -2: "failure", -3: "skipped", -4: "skipped"}
READY = re.compile(r"^I/VpnRecoveryTest\(\s*([1-9][0-9]*)\): READY (.*)$")


APPLICATION_SCOPE_SUITE = "org.adaptivedpi.android.ApplicationTransportInstrumentedTest"
APPLICATION_SCOPE_TESTS = {
    "excludedUidTransfersWithoutAddingTunPackets",
    "concurrentExcludedTaggedTcpStaysOutsideRelay",
}


def scope_filter():
    return ",".join(f"{APPLICATION_SCOPE_SUITE}#{method}" for method in sorted(APPLICATION_SCOPE_TESTS))


def verify_scope_fixture(path):
    events = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("TCP_EVENT "):
            event = json.loads(line.removeprefix("TCP_EVENT "))
            if "attempt" in event:
                if type(event["attempt"]) is not int:
                    raise ValueError("Номер попытки трассы должен быть целым")
                events.append(event)
    if {event["attempt"] for event in events} != {0, 1}:
        raise ValueError("Нет двух трассируемых потоков изоляции приложений")
    used_connections = set()
    for attempt in (0, 1):
        flow = [event for event in events if event["attempt"] == attempt]
        connections = [event.get("connection") for event in flow]
        if any(type(connection) is not int or connection <= 0 for connection in connections):
            raise ValueError(f"Некорректный идентификатор соединения: {attempt}")
        if ([event["event"] for event in flow] != ["handler-start", "first-read", "finish"]
                or any(event["fixture"] != "echo" or event["error"] is not None for event in flow)
                or len(set(connections)) != 1
                or flow[-1]["payloadReceived"] != 2048 or flow[-1]["sent"] != 2048):
            raise ValueError(f"Неполный трассируемый обмен изоляции приложений: {attempt}")
        connection = connections[0]
        if connection in used_connections:
            raise ValueError("Трассируемые потоки используют один идентификатор соединения")
        used_connections.add(connection)


def canonical_uuid(value):
    return str(uuid.UUID(value)) == value


def read_ready(text, run_id):
    if not canonical_uuid(run_id):
        raise ValueError("Некорректный идентификатор эксперимента")
    records = []
    for line in text.splitlines():
        match = READY.fullmatch(line)
        if not match:
            continue
        fields = match[2].split()
        if not fields or fields[0] != run_id:
            continue
        if len(fields) != 3 or fields[1] != match[1] or not canonical_uuid(fields[2]):
            raise ValueError("Некорректная запись READY текущего эксперимента")
        records.append((fields[1], fields[2]))
    if len(records) > 1:
        raise ValueError("Повтор READY текущего эксперимента")
    return records[0] if records else None


class InstrumentationRejectedError(ValueError):
    """The runner explicitly reported an aborted invocation."""


class IncompleteInstrumentationError(ValueError):
    """The captured protocol ended without all required results."""


def read_protocol(text, suite=SUITE, tests=TESTS, *, allow_transport_progress=False, result_summary=None):
    """Read one suite, or exact (class, method) identities when suite is None."""
    # splitlines() also treats control characters as separators. For the public
    # abort classification require the same last line when split only on LF.
    abort_line = next((line.removesuffix("\r") for line in reversed(text.split("\n")) if line.strip(" \t\r")), "")
    return read_protocol_lines(text.splitlines(), suite, tests, allow_transport_progress=allow_transport_progress,
                               result_summary=result_summary, abort_line=abort_line)


def extended_progress_frame(lines, current, method, status):
    if status not in (0, 1):
        return False
    expected = [
        f"INSTRUMENTATION_STATUS: class={SUITE}",
        f"INSTRUMENTATION_STATUS: current={current}",
        "INSTRUMENTATION_STATUS: id=AndroidJUnitRunner",
        f"INSTRUMENTATION_STATUS: numtests={len(TESTS)}",
        "INSTRUMENTATION_STATUS: stream=" + ("." if status == 0 else ""),
    ]
    if status == 1 and current == 1:
        expected.append(f"{SUITE}:")
    expected.extend((f"INSTRUMENTATION_STATUS: test={method}", f"INSTRUMENTATION_STATUS_CODE: {status}"))
    return lines == expected


def read_protocol_lines(lines, suite, tests, *, allow_transport_progress=False, result_summary=None,
                        progress=None, abort_line=None):
    completed = {}
    active = None
    fields = {}
    summary = []
    in_result = False
    ended = False
    abort = False
    live_frame = []
    for line in lines:
        if progress is not None and not in_result:
            # Untrusted stream/stack text can resemble a Bundle. After a noncanonical
            # frame, only the complete terminal verifier may publish outcomes.
            if len(live_frame) >= 8 or len(line) > 512:
                progress = None
                live_frame.clear()
            else:
                live_frame.append(line)
        if ended and line.strip():
            raise ValueError("После итогового статуса runner остался вывод")
        if abort:
            if line.strip():
                raise ValueError("После прерывания runner остался вывод")
            continue
        if line.startswith("INSTRUMENTATION_FAILED:"):
            raise ValueError("Android отклонил запуск instrumentation")
        if line.startswith("INSTRUMENTATION_ABORTED:"):
            prefix = "INSTRUMENTATION_ABORTED: "
            detail = line.removeprefix(prefix) if line.startswith(prefix) else ""
            if (line != abort_line or fields or in_result or not 1 <= len(detail) <= 512
                    or detail != detail.strip() or not detail.isprintable()):
                raise ValueError("Неподтверждённое прерывание runner")
            abort = True
            continue
        if line.startswith("INSTRUMENTATION_CODE:"):
            if not in_result or fields or active is not None or line != "INSTRUMENTATION_CODE: -1":
                raise ValueError("Некорректный итоговый статус runner")
            ended = True
            continue
        if line.startswith("INSTRUMENTATION_RESULT: stream="):
            if in_result or fields or active is not None:
                raise ValueError("Runner начал итоговый вывод до завершения статусов тестов")
            in_result = True
            summary.append(line.removeprefix("INSTRUMENTATION_RESULT: stream=").strip())
            continue
        if line.startswith("INSTRUMENTATION_RESULT:"):
            raise ValueError("Неожиданное поле результата runner")
        if line.startswith("INSTRUMENTATION_STATUS: "):
            if in_result:
                raise ValueError("Статус теста после итогового вывода")
            key, _, value = line.removeprefix("INSTRUMENTATION_STATUS: ").partition("=")
            if key in STATUS_FIELDS or (allow_transport_progress and key in TRANSPORT_EVENTS):
                if key in fields:
                    raise ValueError(f"Повтор поля {key} в статусе runner")
                fields[key] = value
            elif allow_transport_progress:
                fields[key] = value
        elif line.startswith("INSTRUMENTATION_STATUS_CODE: "):
            if line == "INSTRUMENTATION_STATUS_CODE: 2" and allow_transport_progress:
                if (in_result or active is None or len(fields) != 1
                        or not (fields.keys() & TRANSPORT_EVENTS) or not next(iter(fields.values())).strip()):
                    raise ValueError("Некорректное промежуточное событие транспорта")
                fields.clear()
                continue
            valid_fields = (not (fields.keys() & TRANSPORT_EVENTS) and STATUS_FIELDS <= fields.keys()
                            if allow_transport_progress else fields.keys() == STATUS_FIELDS)
            if in_result or not valid_fields or fields["id"] != "AndroidJUnitRunner":
                raise ValueError("Неполный статус или неверный runner")
            if fields["numtests"] != str(len(tests)) or fields["current"] != str(len(completed) + 1):
                raise ValueError("Runner сообщил неверный размер набора или номер теста")
            method = fields["test"]
            test = (fields["class"], method) if suite is None else method
            if (suite is not None and fields["class"] != suite) or test not in tests or test in completed:
                raise ValueError(f"Неожиданный или повторный тест: {fields['class']}#{method}")
            status = int(line.removeprefix("INSTRUMENTATION_STATUS_CODE: "))
            if progress is not None and not extended_progress_frame(live_frame, len(completed) + 1, method, status):
                progress = None
            live_frame.clear()
            if status == 1 and active is None:
                active = test
                if progress is not None:
                    progress("start", method)
            elif status in OUTCOMES and active == test:
                completed[test] = status
                active = None
                if progress is not None:
                    progress("returned", method)
            else:
                raise ValueError(f"{method}: неожиданный статус {status}")
            fields.clear()
        elif in_result and not ended:
            summary.append(line.strip())
    if abort:
        raise InstrumentationRejectedError("Android завершил запуск instrumentation с ошибкой")
    if not ended or completed.keys() != tests:
        raise IncompleteInstrumentationError(f"Неполный прогон. Нет результата для {sorted(tests - completed.keys())}")
    successes = [line for line in summary if line.startswith("OK (")]
    expected_summary = f"OK ({len(tests)} {'test' if len(tests) == 1 else 'tests'})"
    if all(status == 0 for status in completed.values()) and (
        successes != [expected_summary] or any("FAILURES!!!" in line for line in summary)
    ):
        raise ValueError("Итог runner противоречит статусам тестов")
    # Runner's localized Time line has no reliable unit/locale provenance.
    # An absent XML time represents a duration we could not establish.
    if result_summary is not None:
        result_summary.extend(summary)
    return completed, None


# Только для публичной аннотации. Обычная проверка протокола остаётся прежней.
TRACE = (
    r"[A-Za-z_$][A-Za-z0-9_$.]*(?:: [^\n]*)?\n"
    r"(?:(?:\t+(?:at [^\n]+|\.{3} [0-9]+ (?:more|trimmed))|(?:Caused by: |\t+Suppressed: )[^\n]+)\n)+"
)


def framed_failure(text, completed, failed_method):
    # am -r печатает поля Bundle по порядку ключей. Произвольный stream
    # или stack не может служить границей следующего статуса.
    suite = re.escape(SUITE)
    parts = []
    for current, (method, status) in enumerate(completed.items(), 1):
        header = (
            rf"INSTRUMENTATION_STATUS: class={suite}\n"
            rf"INSTRUMENTATION_STATUS: current={current}\n"
            r"INSTRUMENTATION_STATUS: id=AndroidJUnitRunner\n"
            rf"INSTRUMENTATION_STATUS: numtests={len(TESTS)}\n"
        )
        footer = rf"INSTRUMENTATION_STATUS: test={re.escape(method)}\nINSTRUMENTATION_STATUS_CODE: "
        first_stream = rf"{suite}:\n" if current == 1 else ""
        parts.append(header + r"INSTRUMENTATION_STATUS: stream=\n" + first_stream + footer + r"1\n")
        if status == -2:
            stream = (
                rf"INSTRUMENTATION_STATUS: stack=(?P<trace>{TRACE})\n"
                rf"INSTRUMENTATION_STATUS: stream=\nError in {re.escape(method)}\({suite}\):\n"
                r"(?P=trace)\n"
            )
        else:
            stream = r"INSTRUMENTATION_STATUS: stream=\.\n"
        parts.append(header + stream + footer + rf"{status}\n")
    parts.append(r"INSTRUMENTATION_RESULT: stream=\n{1,3}Time: [0-9]+(?:[.,][0-9]+)?\n")
    if failed_method is None:
        parts.append(rf"\n{{0,2}}OK \({len(TESTS)} tests\)\n")
    else:
        parts.append(
            rf"There was 1 failure:\n1\) {re.escape(failed_method)}\({suite}\)\n(?P<summary_trace>{TRACE})\n"
            rf"FAILURES!!!\nTests run: {len(TESTS)},  Failures: 1\n"
        )
    parts.append(r"\n{1,3}INSTRUMENTATION_CODE: -1\n")
    return re.fullmatch("".join(parts), text)


def has_framed_failure(text, completed, failed_method):
    return framed_failure(text, completed, failed_method) is not None


E03_OPERATIONS = {
    "DIAL": "dial",
    "ECHO": "echo",
    "IDLE_READ": "idle-read",
    "IDLE_WINDOW": "idle-window",
    "CLEANUP": "cleanup",
}
E03_TIMEOUT_OPERATIONS = {
    "engineRunning": "vpn-start",
    "fixtureRoute": "route",
    "idleCounters": "counters",
    "idleReleased": "idle-release",
    "sessionIdle": "cleanup",
    "activityCleanupIdle": "cleanup",
    "finishedJournal": "journal",
}


def e03_failure_operation(text, completed):
    if (completed.keys() != TESTS or completed.get(LONG_DIAL_METHOD) != -2
            or any(status != 0 for test, status in completed.items() if test != LONG_DIAL_METHOD)
            or len(text) > 256 * 1024 or len(text.encode("utf-8")) > 256 * 1024
            or re.search(r"::|##\[|[\x00-\x08\x0b-\x1f\x7f-\x9f]", text)):
        return None
    framed = framed_failure(text, completed, LONG_DIAL_METHOD)
    if framed is None or framed["trace"] != framed["summary_trace"]:
        return None
    trace = framed["trace"]
    direct = trace.partition("\nCaused by: ")[0]
    operations = set()
    markers = (
        ("FullyIdleTcpOperationEvidence", "operation", E03_OPERATIONS),
        ("FullyIdleTcpTimeoutEvidence", "phase", E03_TIMEOUT_OPERATIONS),
    )
    for name, field, allowed in markers:
        marker = f"org.adaptivedpi.android.{name}"
        occurrences = trace.count(marker)
        if not occurrences:
            continue
        match = re.search(rf"(?m)^\tSuppressed: {re.escape(marker)}: {field}=([A-Za-z_]+)$", direct)
        if occurrences != 1 or match is None or match[1] not in allowed:
            return None
        if field == "phase" and not re.match(r"kotlinx\.coroutines\.TimeoutCancellationException(?=[:\n])", trace):
            return None
        operations.add(allowed[match[1]])
    return next(iter(operations)) if len(operations) == 1 else None


def long_dial_qualification(instrumentation, witness):
    limit = 256 * 1024
    with instrumentation.open("rb") as source:
        raw = source.read(limit + 1)
    if len(raw) > limit or re.search(rb"::|##\[|[\x00-\x08\x0b-\x1f\x7f]", raw):
        return None
    text = raw.decode("utf-8")
    completed, _ = read_protocol(text)
    if completed.get(LONG_DIAL_METHOD) != 0 or any(status not in (0, -2) for status in completed.values()):
        return None
    failed = [test for test, status in completed.items() if status == -2]
    if len(failed) > 1:
        return None
    framed = framed_failure(text, completed, next(iter(failed), None))
    if framed is None or (failed and framed["trace"] != framed["summary_trace"]):
        return None
    with witness.open("rb") as source:
        record = source.read(64)
    if not record:
        return "markerMissing"
    allowed = (b"socketCreated\n", b"bindUnavailable\n", b"armUnavailable\n", b"admissionUnconfirmed\n")
    return record[:-1].decode("ascii") if record in allowed else None


def marker_stage(marker, failed_method):
    number = r"[0-9]{1,19}"
    boolean = r"(?:true|false)"
    iteration = rf"(?:warmup|measured)/{number}"
    upload = "tcpUploadSurvivesSeventySecondsThroughTun"
    repeated = "repeatedSessionsCarryTcpUdpAndDnsWithoutAccumulatingResources"
    if failed_method == upload and re.fullmatch(
        rf"tcpUpload phase=writeInt failedOrdinal={number} completedWrites={number}\n", marker
    ):
        return "writeInt"
    if failed_method != repeated:
        return None
    for stage in ("tcpConnect", "tcpWrite", "tcpReadFully"):
        if re.fullmatch(
            rf"repeatedSessions phase={stage} iteration={iteration} worker={number} exchange={number}\n", marker
        ):
            return stage
    counters = (
        rf"examined sameSession={boolean} beforeSessionKnown={boolean} lastSessionKnown={boolean}"
        rf" tunSent={number}>{number}:{boolean} tunReceived={number}>{number}:{boolean}"
        rf" payloadSent={number}=={number}:{boolean} payloadReceived={number}=={number}:{boolean}"
    )
    if re.fullmatch(rf"repeatedSessions phase=verifyCounters iteration={iteration} snapshot=(?:none|{counters})\n",
                    marker):
        return "verifyCounters"
    return None


def counter_comparisons(marker):
    # The caller has already checked the complete marker against the allowlist.
    fields = dict(field.split("=", 1) for field in marker.split()[1:])
    phase, ordinal = fields["iteration"].split("/")
    index = int(ordinal)
    if not 1 <= index <= {"warmup": 2, "measured": 10}[phase]:
        return ""
    iteration = f" iteration={phase}/{index}"
    if fields["snapshot"] == "none":
        return iteration + " counterSnapshot=none"
    if fields["beforeSessionKnown"] != "true" or fields["lastSessionKnown"] != "true":
        return iteration + " counterSnapshot=session-unknown"
    if fields["sameSession"] != "true":
        return iteration + " counterSnapshot=other-session"

    growth = []
    for key in ("tunSent", "tunReceived"):
        values, reported = fields[key].split(":")
        actual, baseline = map(int, values.split(">"))
        grew = actual > baseline
        if grew != (reported == "true"):
            return ""
        growth.append(f"{key}Grew={'true' if grew else 'false'}")

    relations = []
    for key in ("payloadSent", "payloadReceived"):
        values, equality = fields[key].split(":")
        actual, expected = map(int, values.split("=="))
        if (actual == expected) != (equality == "true"):
            return ""
        if actual < expected:
            relation = "below"
        elif actual > expected:
            relation = "above"
        else:
            relation = "equal"
        relations.append(f"{key}Relation={relation}")
    return iteration + " counterSnapshot=baseline-session " + " ".join(growth + relations)


def tcp_connect_evidence(trace, marker):
    coordinates = re.fullmatch(
        r"repeatedSessions phase=tcpConnect (iteration=measured/(?:[1-9]|10) worker=[1-4] exchange=[1-3])\n",
        marker,
    )
    if coordinates is None:
        return None

    outer, separator, cause = trace.partition("\nCaused by: ")
    heading, _, body = outer.partition("\n")
    if not separator or not re.fullmatch(r"java\.util\.concurrent\.ExecutionException(?:: .*)?", heading):
        return None
    outer_frames = re.match(r"(?:\tat [^\n]+\n)+", body + "\n")
    if outer_frames is None:
        return None
    frames = outer_frames[0].splitlines()
    first_project = next((index for index, frame in enumerate(frames)
                          if frame.startswith("\tat org.adaptivedpi.android.")), 0)
    if (first_project < 1
            or frames[first_project] != f"\tat {SUITE}.exerciseSession(ExtendedTunTransportInstrumentedTest.kt:707)"
            or not re.fullmatch(r"\tat java\.util\.concurrent\.FutureTask\.get\(FutureTask\.java:[1-9][0-9]*\)",
                                frames[first_project - 1])):
        return None

    cause_match = re.match(
        r"(java\.(?:net\.(?:ConnectException|SocketException|SocketTimeoutException)|io\.IOException))"
        r"(?:: [^\n]*)?\n((?:\tat [^\n]+\n)+)",
        cause,
    )
    connect_frame = "\tat org.adaptivedpi.android.TunTransportInstrumentedTest.exchangeTcp(TunTransportInstrumentedTest.kt:356)"
    if cause_match is None or next((frame for frame in cause_match[2].splitlines()
                                    if frame.startswith("\tat org.adaptivedpi.android.")), None) != connect_frame:
        return None

    evidence = "org.adaptivedpi.android.TcpConnectEvidence"
    if trace.count(evidence) != 1:
        return None
    match = re.search(
        rf"(?m)^\tSuppressed: {re.escape(evidence)}: scenario=repeatedSessions "
        rf"{re.escape(coordinates[1])} category=(ECONNREFUSED|ECONNRESET|ECONNABORTED|ETIMEDOUT|ENETUNREACH|EHOSTUNREACH|EADDRNOTAVAIL|EACCES|EPERM|java-timeout|other-errno)$",
        outer,
    )
    if match is None or (match[1] == "java-timeout" and cause_match[1] != "java.net.SocketTimeoutException"):
        return None
    return match[1], cause_match[1]



def failure_annotation(instrumentation, filtered_log, include_connect_category=False):
    # Читаем ограниченный объём и различаем конец строки и обрыв файла.
    limit = 256 * 1024
    with instrumentation.open("rb") as source:
        raw = source.read(limit + 1)
    if len(raw) > limit:
        return None
    text = raw.decode("utf-8")
    if re.search(r"::|##\[|[\x00-\x08\x0b-\x1f\x7f]", text):
        return None
    completed, _ = read_protocol(text)
    failures = [method for method, status in completed.items() if status == -2]
    if len(failures) != 1 or any(status not in (0, -2) for status in completed.values()):
        return None
    method = failures[0]
    framed = framed_failure(text, completed, method)
    if framed is None:
        return None
    with filtered_log.open("rb") as source:
        marker = source.read(1024).decode("ascii")
    stage = marker_stage(marker, method)
    if stage is None:
        return None
    annotation = f"method={method} classification=test-failure stage={stage}"
    if stage == "verifyCounters":
        annotation += counter_comparisons(marker)
    elif stage == "tcpConnect" and include_connect_category:
        evidence = tcp_connect_evidence(framed["trace"], marker)
        if evidence and evidence == tcp_connect_evidence(framed["summary_trace"], marker):
            category, _ = evidence
            annotation += f"\nExtended TCP connect category={category}"
    return annotation


def junit_outcome_counts(completed):
    outcomes = [OUTCOMES[status] for status in completed.values()]
    return {"failures": str(outcomes.count("failure")), "errors": str(outcomes.count("error")),
            "skipped": str(outcomes.count("skipped"))}


def write_junit(path, completed, elapsed, class_name=SUITE):
    suite = ET.Element("testsuite", name=class_name, tests=str(len(completed)))
    for attribute, value in junit_outcome_counts(completed).items():
        suite.set(attribute, value)
    if elapsed is not None:
        suite.set("time", elapsed)
    for method, status in completed.items():
        case = ET.SubElement(suite, "testcase", classname=class_name, name=method)
        outcome = OUTCOMES[status]
        if outcome is not None:
            ET.SubElement(case, outcome, message=f"AndroidJUnitRunner status {status}")
    ET.indent(suite, space="  ")
    ET.ElementTree(suite).write(path, encoding="utf-8", xml_declaration=True)


class JUnitTestResultError(ValueError):
    """The JUnit rejection agrees with an already parsed non-passing test."""


def junit_matches_outcomes(suite, cases, completed):
    if any(suite.get(key) != value for key, value in junit_outcome_counts(completed).items()):
        return False
    for case in cases:
        outcome = OUTCOMES[completed[case.get("name")]]
        if [child.tag for child in case] != ([outcome] if outcome else []):
            return False
    return True


def verify_junit(path, class_name=SUITE, tests=TESTS, *, completed=None, diagnostic_outcomes=None):
    suite = ET.parse(path).getroot()
    cases = suite.findall("testcase")
    expected = {(class_name, name) for name in tests}
    if suite.tag != "testsuite" or suite.get("name") != class_name or suite.get("tests") != str(len(tests)):
        raise ValueError("В JUnit XML неверный набор тестов")
    if len(cases) != len(tests) or {(case.get("classname"), case.get("name")) for case in cases} != expected:
        raise ValueError("В JUnit XML отсутствует тест или есть дубликат")
    inconsistent = completed is not None and not junit_matches_outcomes(suite, cases, completed)
    has_result_errors = any(suite.get(key) != "0" for key in ("failures", "errors", "skipped"))
    if inconsistent or has_result_errors or any(len(case) for case in cases):
        message = "JUnit XML содержит ошибку, отказ или пропуск"
        confirmed = completed is not None and not inconsistent
        if diagnostic_outcomes is not None and has_result_errors:
            confirmed = junit_matches_outcomes(suite, cases, diagnostic_outcomes)
        if confirmed:
            raise JUnitTestResultError(message)
        raise ValueError(message)
    return {"executed": len(cases), "failed": 0, "errors": 0, "skipped": 0, "tests": sorted(tests)}


def verify_scope_uid(path):
    rows = [line.partition("UID_SCOPE ")[2] for line in path.read_text(encoding="utf-8").splitlines()
            if "UID_SCOPE " in line]
    if len(rows) != 1 or not re.fullmatch(r"counts=[0-9]{1,5}(?:,[0-9]{1,5}){7}", rows[0]):
        raise ValueError("Нет единственной полной квитанции восьми наблюдений TUN")
    counts = [int(value) for value in rows[0].removeprefix("counts=").split(",")]
    if not all(0 < value <= 65535 for value in counts[:4]) or any(counts[4:]):
        raise ValueError("Квитанция TUN не подтверждает изоляцию и положительный контроль")
    return counts


def write_public_extended(title, local_prefix, payload):
    channel = os.environ.get("ADAPTIVE_EXTENDED_RESULTS")
    try:
        if channel == "checks":
            os.write(1, f"::notice title={title}::{payload}\n".encode("ascii"))
        elif channel == "local":
            os.write(2, f"{local_prefix} area=extended {payload}\n".encode("ascii"))
    except OSError:
        pass


def follow_instrumentation_lines(path, deadline):
    descriptor = None
    owner = os.getppid()
    while descriptor is None and time.monotonic() < deadline and os.getppid() == owner:
        try:
            if path.is_symlink():
                return
            descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0))
        except FileNotFoundError:
            time.sleep(0.1)
    if descriptor is None:
        return
    with os.fdopen(descriptor, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            return
        buffer = b""
        total = 0
        while time.monotonic() < deadline and os.getppid() == owner:
            chunk = stream.read1(8192)
            if not chunk:
                time.sleep(0.1)
                continue
            total += len(chunk)
            if total > 2 * 1024 * 1024:
                return
            *lines, buffer = (buffer + chunk).split(b"\n")
            for line in lines:
                yield line.decode("utf-8", errors="strict")


def observe_extended(path, limit, channel):
    public_codes = {method: code for code, method in EXTENDED_CASES.items()}
    began = time.monotonic()
    epoch = os.environ.get("ADPI_CI_PROGRESS_STARTED", "")
    offset = max(0, int(time.time()) - int(epoch)) if re.fullmatch(r"[0-9]{1,10}", epoch) else 0

    def report(event, method):
        # A returned frame is distinct from an outcome verified against the complete suite and JUnit.
        elapsed = offset + int(time.monotonic() - began)
        line = f"CI_PROGRESS area=extended event={event} stage={public_codes[method]} elapsed_s={elapsed}"
        try:
            os.write(2, (line + "\n").encode("ascii"))
            if channel == "checks" and event == "start":
                os.write(1, f"::notice title=CIProgress::{line}\n".encode("ascii"))
        except OSError:
            pass

    try:
        # The observer reads the fresh tee capture without joining the instrumentation pipeline.
        read_protocol_lines(follow_instrumentation_lines(path, began + limit), SUITE, TESTS, progress=report)
    except (OSError, ValueError):
        # This producer reports live boundaries only. The existing terminal verifier decides the result.
        pass


def report_extended_verifier_failure(kind, *, target_passed=None, e03_operation=None):
    details = f" case=E03 operation={e03_operation}" if e03_operation is not None else ""
    write_public_extended("ExtendedVerification", "CI_VERIFICATION", f"stage={kind}{details}")
    output = os.environ.get("ADAPTIVE_EXTENDED_VERIFIER_OUTPUT")
    if output:
        try:
            with open(output, "a", encoding="ascii", newline="\n") as stream:
                stream.write(f"extended_verifier_failure={kind}\n")
                if target_passed is not None:
                    outcome = "pass" if target_passed else "non-pass"
                    stream.write(f"extended_target_result={outcome}\n")
        except OSError:
            pass


def agrees_with_terminal_summary(completed, summary):
    count_cases = len(completed)
    failed = sum(status in (-1, -2) for status in completed.values())
    skipped = sum(OUTCOMES[status] == "skipped" for status in completed.values())
    successes = [line for line in summary if line.startswith("OK (")]
    failures = [line for line in summary if line == "FAILURES!!!"]
    counts = [line for line in summary if line.startswith("Tests run:")]
    # The existing verdict accepts the parsed statuses. Public per-case evidence
    # additionally needs a terminal summary consistent with those statuses.
    if failed:
        if successes or len(failures) != 1 or len(counts) != 1:
            return False
        count = re.fullmatch(r"Tests run: ([0-9]{1,3}), +Failures: ([0-9]{1,3})", counts[0])
        if count is None or int(count[2]) != failed or not count_cases - skipped <= int(count[1]) <= count_cases:
            return False
    elif failures or counts or len(successes) != 1:
        return False
    else:
        count = re.fullmatch(r"OK \(([0-9]{1,3}) tests?\)", successes[0])
        if count is None or not count_cases - skipped <= int(count[1]) <= count_cases:
            return False

    return True


def report_extended_cases(completed, summary):
    if completed.keys() != TESTS or not agrees_with_terminal_summary(completed, summary):
        return
    codes = " ".join(f"{case}={OUTCOMES[completed[method]] or 'pass'}" for case, method in EXTENDED_CASES.items())
    write_public_extended("ExtendedCases", "CI_CASES", codes)


def record_scope_verification_failure(kind, test_outcome=None):
    output = os.environ.get("ADAPTIVE_SCOPE_VERIFICATION_OUTPUT")
    if not output:
        return
    try:
        with open(output, "x", encoding="ascii", newline="\n") as stream:
            outcome = f"test-outcome={test_outcome}\n" if test_outcome is not None else ""
            stream.write(f"verification-{kind}\n{outcome}")
    except OSError:
        pass


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--observe-extended", action="store_true")
    parser.add_argument("--observe-limit", type=int)
    mode.add_argument("--process-recovery", action="store_true")
    mode.add_argument("--saf-fixture", action="store_true")
    mode.add_argument("--d01", action="store_true")
    mode.add_argument("--ready-run", metavar="RUN_ID")
    mode.add_argument("--failure-annotation", type=Path, metavar="FILTERED_LOG")
    mode.add_argument("--long-dial-witness", type=Path, metavar="FILTERED_LOG")
    mode.add_argument("--scope-filter", action="store_true")
    mode.add_argument("--application-scope-fixture", type=Path, metavar="FIXTURE_LOG")
    parser.add_argument("--application-scope-uid", type=Path, metavar="TUN_LOG")
    parser.add_argument("--include-tcp-connect-category", action="store_true")
    parser.add_argument("instrumentation", type=Path, nargs="?")
    parser.add_argument("junit", type=Path, nargs="?")
    parser.add_argument("output", type=Path, nargs="?")
    args = parser.parse_args()
    if args.observe_extended:
        if (args.instrumentation is None or args.junit is not None or args.output is not None
                or args.observe_limit is None or not 1 <= args.observe_limit <= 600):
            parser.error("--observe-extended requires the capture and a bounded --observe-limit")
        channel = os.environ.get("ADAPTIVE_EXTENDED_RESULTS")
        if channel in ("local", "checks"):
            observe_extended(args.instrumentation, args.observe_limit, channel)
        return
    if args.observe_limit is not None:
        parser.error("--observe-limit requires --observe-extended")
    if (args.application_scope_fixture is None) != (args.application_scope_uid is None):
        parser.error("Для изоляции приложений нужны трасса TCP и квитанция наблюдений TUN")
    if args.scope_filter:
        if any((args.instrumentation, args.junit, args.output, args.include_tcp_connect_category)):
            parser.error("Для фильтра изоляции приложения не нужны файлы")
        print(scope_filter())
        return
    if args.instrumentation is None:
        parser.error("Укажите протокол instrumentation")
    if args.long_dial_witness is not None:
        if any((args.junit, args.output, args.application_scope_uid)):
            parser.error("Для long dial нужны только протокол и отфильтрованный маркер")
        try:
            outcome = long_dial_qualification(args.instrumentation, args.long_dial_witness)
            if outcome is not None:
                print(f"Extended long dial qualification={outcome}")
        except (OSError, ValueError):
            pass
        return
    if args.include_tcp_connect_category and args.failure_annotation is None:
        parser.error("--include-tcp-connect-category requires --failure-annotation")
    if args.failure_annotation is not None:
        if args.junit is not None or args.output is not None:
            parser.error("Для аннотации нужны только протокол и отфильтрованный журнал")
        try:
            annotation = failure_annotation(
                args.instrumentation, args.failure_annotation, args.include_tcp_connect_category,
            )
        except (OSError, ValueError):
            return
        if annotation is not None:
            print(annotation)
        return
    if args.ready_run is not None:
        if args.junit is not None or args.output is not None:
            parser.error("Для READY укажите только журнал")
        try:
            result = read_ready(args.instrumentation.read_text(encoding="utf-8"), args.ready_run)
        except (OSError, ValueError) as error:
            parser.exit(1, f"Готовность не подтверждена: {error}\n")
        if result is None:
            parser.exit(3)
        print(*result)
        return
    if args.junit is None or args.output is None:
        parser.error("Укажите протокол, JUnit XML и JSON")
    if args.process_recovery:
        suite = "org.adaptivedpi.android.DiagnosticsInstrumentedTest"
        tests = {"anAbortedVpnProcessIsReportedAfterTheNextLaunch"}
        label = "Восстановление процесса"
    elif args.d01:
        suite = "org.adaptivedpi.android.D01OutboundCloseInstrumentedTest"
        tests = {"outboundRetryKeepsStartBlockedUntilSocketRelease"}
        label = "D01 Stop → Start"
    elif args.saf_fixture:
        suite, tests = SAF_SUITE, SAF_TESTS
        label = "Предварительная проверка SAF"
    elif args.application_scope_fixture is not None:
        suite, tests = APPLICATION_SCOPE_SUITE, APPLICATION_SCOPE_TESTS
        label = "Изоляция приложений"
    else:
        suite, tests = SUITE, TESTS
        label = "Расширенные Android-тесты"
    failure_kind = "io"
    is_scope = args.application_scope_fixture is not None
    summary = [] if suite == SUITE or is_scope else None
    scope_test_outcome = None
    try:
        args.junit.unlink(missing_ok=True)
        args.output.unlink(missing_ok=True)
        failure_kind = "protocol"
        instrumentation = args.instrumentation.read_text(encoding="utf-8")
        completed, elapsed = read_protocol(instrumentation, suite, tests, result_summary=summary)
        scope_junit_error = None
        scope_summary_matches = is_scope and agrees_with_terminal_summary(completed, summary)
        try:
            failure_kind = "io"
            write_junit(args.junit, completed, elapsed, suite)
            failure_kind = "junit-xml"
            if is_scope and not scope_summary_matches:
                raise ValueError("Итог Scope противоречит статусам тестов")
            result = verify_junit(args.junit, suite, tests,
                                  completed=completed if suite == SUITE or scope_summary_matches else None)
        except (OSError, ValueError, ET.ParseError) as error:
            if not is_scope:
                raise
            scope_junit_error = (failure_kind, error)
            if scope_summary_matches and isinstance(error, JUnitTestResultError):
                scope_test_outcome = ("failed" if any(status in (-1, -2) for status in completed.values())
                                      else "incomplete")
        else:
            if is_scope:
                scope_test_outcome = "passed"
        scope_results = {}
        if is_scope:
            failure_kind = "fixture-evidence"
            try:
                verify_scope_fixture(args.application_scope_fixture)
            except (KeyError, TypeError) as error:
                raise ValueError("Некорректная структура квитанции стенда") from error
            failure_kind = "uid-evidence"
            scope_results = {"tracedExchanges": 2, "tunScopeCounts": verify_scope_uid(args.application_scope_uid)}
        if scope_junit_error is not None:
            failure_kind, error = scope_junit_error
            raise error
        result.update(scope_results)
        failure_kind = "io"
        args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError, ET.ParseError) as error:
        if suite == SUITE:
            target_passed = None
            operation = None
            if isinstance(error, OSError):
                failure_kind = "io"
            elif isinstance(error, InstrumentationRejectedError):
                failure_kind = "interrupted"
            elif isinstance(error, JUnitTestResultError):
                failure_kind = "test-result"
                target_passed = completed[LONG_DIAL_METHOD] == 0
                report_extended_cases(completed, summary)
                operation = e03_failure_operation(instrumentation, completed)
            report_extended_verifier_failure(failure_kind, target_passed=target_passed, e03_operation=operation)
        elif is_scope:
            if isinstance(error, InstrumentationRejectedError):
                failure_kind = "interrupted"
            elif isinstance(error, IncompleteInstrumentationError):
                failure_kind = "protocol-incomplete"
            elif isinstance(error, JUnitTestResultError):
                failure_kind = ("test-result" if any(status in (-1, -2) for status in completed.values())
                                else "tests-incomplete")
            elif isinstance(error, OSError) and failure_kind not in {"fixture-evidence", "uid-evidence"}:
                failure_kind = "io"
            record_scope_verification_failure(
                failure_kind, scope_test_outcome if failure_kind in {"fixture-evidence", "uid-evidence"} else None,
            )
        parser.exit(1, f"Android-прогон не подтверждён: {error}\n")
    if suite == SUITE:
        report_extended_cases(completed, summary)
    print(f"{label}: выполнено {result['executed']}, ошибок 0, пропусков 0.")


if __name__ == "__main__":
    main()
