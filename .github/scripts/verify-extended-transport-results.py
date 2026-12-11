import argparse
import json
import re
import uuid
from pathlib import Path
from xml.etree import ElementTree as ET


SUITE = "org.adaptivedpi.android.ExtendedTunTransportInstrumentedTest"
TESTS = {
    "tcpDownloadSurvivesSeventySecondsThroughTun",
    "tcpUploadSurvivesSeventySecondsThroughTun",
    "fullyIdleTcpClosesThroughTunAndReleasesTheConnection",
    "stopClosesTcpHeldInPrepareBeforeServerAccepts",
    "stopCancelsAnAlreadyBlockingSystemConnect",
    "delayedNativePollWarnsAndStopKeepsResourcesUntilMutexReturns",
    "repeatedSessionsCarryTcpUdpAndDnsWithoutAccumulatingResources",
    "blockedSocketCleanupDoesNotHoldVpnRouteOrAdmitAnotherSession",
}
SAF_SUITE = "org.adaptivedpi.android.SafFixtureInstrumentedTest"
SAF_TESTS = {
    "startsInTestPackageAndReceivesExactBytesAfterRelease",
    "requestedOpenAndWriteFailuresAreObservableWithoutFixtureError",
    "prematureAndFaultedPipesFailWithoutPublishingADigest",
    "resetRetiresBothReadingAndBlockedWorkersAndTimeoutIsAnError",
}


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


STATUS_FIELDS = {"id", "numtests", "current", "class", "test"}
TRANSPORT_EVENTS = {"transportPhase", "transportProgress"}
OUTCOMES = {0: None, -1: "error", -2: "failure", -3: "skipped", -4: "skipped"}
READY = re.compile(r"^I/VpnRecoveryTest\(\s*([1-9][0-9]*)\): READY (.*)$")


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


def read_protocol(text, suite=SUITE, tests=TESTS, *, allow_transport_progress=False):
    completed = {}
    active = None
    fields = {}
    summary = []
    in_result = False
    ended = False
    for line in text.splitlines():
        if ended and line.strip():
            raise ValueError("После итогового статуса runner остался вывод")
        if line.startswith(("INSTRUMENTATION_FAILED:", "INSTRUMENTATION_ABORTED:")):
            raise ValueError("Android завершил запуск instrumentation с ошибкой")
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
            if key in (STATUS_FIELDS | TRANSPORT_EVENTS) and key in fields:
                raise ValueError(f"Повтор поля {key} в статусе runner")
            fields[key] = value
        elif line.startswith("INSTRUMENTATION_STATUS_CODE: "):
            if line == "INSTRUMENTATION_STATUS_CODE: 2":
                if (not allow_transport_progress or active is None or len(fields) != 1
                        or not (fields.keys() & TRANSPORT_EVENTS) or not next(iter(fields.values())).strip()):
                    raise ValueError("Некорректное промежуточное событие транспорта")
                fields.clear()
                continue
            if (in_result or fields.keys() & TRANSPORT_EVENTS or not STATUS_FIELDS <= fields.keys()
                    or fields["id"] != "AndroidJUnitRunner"):
                raise ValueError("Неполный статус или неверный runner")
            if fields["numtests"] != str(len(tests)) or fields["current"] != str(len(completed) + 1):
                raise ValueError("Runner сообщил неверный размер набора или номер теста")
            method = fields["test"]
            if fields["class"] != suite or method not in tests or method in completed:
                raise ValueError(f"Неожиданный или повторный тест: {fields['class']}#{method}")
            status = int(line.removeprefix("INSTRUMENTATION_STATUS_CODE: "))
            if status == 1 and active is None:
                active = method
            elif status in OUTCOMES and active == method:
                completed[method] = status
                active = None
            else:
                raise ValueError(f"{method}: неожиданный статус {status}")
            fields.clear()
        elif in_result and not ended:
            summary.append(line.strip())
    if not ended or completed.keys() != tests:
        raise ValueError(f"Неполный прогон. Нет результата для {sorted(tests - completed.keys())}")
    successes = [line for line in summary if line.startswith("OK (")]
    expected_summary = f"OK ({len(tests)} {'test' if len(tests) == 1 else 'tests'})"
    if successes and any(status in (-1, -2) for status in completed.values()):
        raise ValueError("Итог runner противоречит статусам тестов")
    if all(status == 0 for status in completed.values()) and (
        successes != [expected_summary] or any("FAILURES!!!" in line for line in summary)
    ):
        raise ValueError("Итог runner противоречит статусам тестов")
    elapsed = next((match[1] for line in summary if (match := re.fullmatch(r"Time: (\d+(?:\.\d+)?)", line))), None)
    return completed, elapsed


def write_junit(path, completed, elapsed, class_name=SUITE):
    suite = ET.Element("testsuite", name=class_name, tests=str(len(completed)))
    for outcome, attribute in (("failure", "failures"), ("error", "errors"), ("skipped", "skipped")):
        suite.set(attribute, str(sum(OUTCOMES[status] == outcome for status in completed.values())))
    if elapsed is not None:
        suite.set("time", elapsed)
    for method, status in completed.items():
        case = ET.SubElement(suite, "testcase", classname=class_name, name=method)
        outcome = OUTCOMES[status]
        if outcome is not None:
            ET.SubElement(case, outcome, message=f"AndroidJUnitRunner status {status}")
    ET.indent(suite, space="  ")
    ET.ElementTree(suite).write(path, encoding="utf-8", xml_declaration=True)


def verify_junit(path, class_name=SUITE, tests=TESTS):
    suite = ET.parse(path).getroot()
    cases = suite.findall("testcase")
    expected = {(class_name, name) for name in tests}
    if suite.tag != "testsuite" or suite.get("name") != class_name or suite.get("tests") != str(len(tests)):
        raise ValueError("В JUnit XML неверный набор тестов")
    if len(cases) != len(tests) or {(case.get("classname"), case.get("name")) for case in cases} != expected:
        raise ValueError("В JUnit XML отсутствует тест или есть дубликат")
    if any(suite.get(key) != "0" for key in ("failures", "errors", "skipped")) or any(len(case) for case in cases):
        raise ValueError("JUnit XML содержит ошибку, отказ или пропуск")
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


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--process-recovery", action="store_true")
    mode.add_argument("--saf-fixture", action="store_true")
    mode.add_argument("--ready-run", metavar="RUN_ID")
    mode.add_argument("--scope-filter", action="store_true")
    mode.add_argument("--application-scope-fixture", type=Path, metavar="FIXTURE_LOG")
    parser.add_argument("--application-scope-uid", type=Path, metavar="TUN_LOG")
    parser.add_argument("instrumentation", type=Path, nargs="?")
    parser.add_argument("junit", type=Path, nargs="?")
    parser.add_argument("output", type=Path, nargs="?")
    args = parser.parse_args()
    if (args.application_scope_fixture is None) != (args.application_scope_uid is None):
        parser.error("Для изоляции приложений нужны трасса TCP и квитанция наблюдений TUN")
    if args.scope_filter:
        if any((args.instrumentation, args.junit, args.output)):
            parser.error("Для фильтра изоляции приложения не нужны файлы")
        print(scope_filter())
        return
    if args.instrumentation is None:
        parser.error("Укажите протокол instrumentation")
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
    elif args.saf_fixture:
        suite, tests = SAF_SUITE, SAF_TESTS
        label = "Предварительная проверка SAF"
    elif args.application_scope_fixture is not None:
        suite, tests = APPLICATION_SCOPE_SUITE, APPLICATION_SCOPE_TESTS
        label = "Изоляция приложений"
    else:
        suite, tests = SUITE, TESTS
        label = "Расширенные Android-тесты"
    try:
        args.junit.unlink(missing_ok=True)
        args.output.unlink(missing_ok=True)
        completed, elapsed = read_protocol(args.instrumentation.read_text(encoding="utf-8"), suite, tests)
        write_junit(args.junit, completed, elapsed, suite)
        result = verify_junit(args.junit, suite, tests)
        if args.application_scope_fixture is not None:
            verify_scope_fixture(args.application_scope_fixture)
            result["tracedExchanges"] = 2
            result["tunScopeCounts"] = verify_scope_uid(args.application_scope_uid)
        args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError, ET.ParseError, KeyError, TypeError) as error:
        parser.exit(1, f"Android-прогон не подтверждён: {error}\n")
    print(f"{label}: выполнено {result['executed']}, ошибок 0, пропусков 0.")


if __name__ == "__main__":
    main()
