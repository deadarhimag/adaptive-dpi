import argparse
import importlib.util
import json
import os
import re
import stat
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree


PACKAGE = "org.adaptivedpi.android."
CONSENT_CLASS = PACKAGE + "VpnConsentInstrumentedTest"
CONSENT_METHOD = "grantsVpnThroughAndroidConfirmationDialog"
CALLBACK_CLASS = PACKAGE + "VpnCallbackHandlerInstrumentedTest"
CALLBACK_METHOD = "partialRegistrationRemovesItsCallbackBeforeQueuedAppWorkRuns"
# Точные имена: замена одного теста другим при том же количестве должна обнаруживаться.
# При намеренном изменении набора список обновляется вместе с тестами.
LANGUAGE_CLASSES = {
    PACKAGE + "AppLanguageInstrumentedTest": ("languageChoiceSurvivesRecreationAndCanReturnToPhoneWithoutResettingAppearance",),
    PACKAGE + "PhoneLanguageResourcesInstrumentedTest": ("primaryLocaleSelectsRealResourcesWithoutSettingAnAppOverride",),
}
CLASSES = {
    **LANGUAGE_CLASSES,
    PACKAGE + "VpnJournalUiInstrumentedTest": ("opensTheSelectedJournalEventBeyondTheFirstViewport",),
    PACKAGE + "AdaptiveLayoutInstrumentedTest": ("navigationAndPaneWidthFollowWindowAndFontScale",),
    PACKAGE + "BuildAndDiagnosticsUiTest": (
        "uiTracksTheRunningServiceAndReturnsToIdleAfterStop",
        "diagnosticsShowsExportAndVpnHistoryWithoutScrollingPastTheStatus",
        "individualErrorUsesTheSameExportActionsAndReturnsToItsReportOnCancel",
        "transportExportOffersSaveShareAndCancelFromOneButton",
        "aboutShowsBuildNumberAndPackagedCommit",
        "bottomNavigationOpensSectionsAndKeepsSettingsSelectedInsideItsSubscreens",
        "themeChoiceIsAppliedImmediatelyAndStored",
        "appearanceSettingsPreserveUnknownFieldsAndRestoreFailedWrites",
        "anotherVpnDialogOffersThreeIndependentActions",
        "configurationRestrictionOffersSettingsWithoutSwitching",
    ),
    PACKAGE + "VpnLifecycleInstrumentedTest": (
        "recreatingTheActivityDoesNotStartVpn",
        "oneHundredAndroidServiceSessionsRejectDuplicateStartsAndReachIdle",
        "immediateStopWhileStartingReleasesServiceAndAllowsNewSession",
        "androidServiceDestructionCleansUpBeforeRestart",
        "missingTargetPackageFailsStartupAndAllowsAnotherSession",
        "activeSessionSurvivesRecreationAndOldNotificationCannotStopItsSuccessor",
    ),
    PACKAGE + "TunTransportInstrumentedTest": (
        "tcpUdpAndDnsTraverseTunAcrossTwoSessions",
        "protectedResourceProbeAvoidsTunAndVerifiesFixtureContent",
    ),
    PACKAGE + "ApplicationTransportInstrumentedTest": ("separatePackageUsesTcpUdpDnsAndHttpsAcrossTwoVpnSessions",),
    PACKAGE + "KernelCapabilitiesInstrumentedTest": ("everyOperationReportsOkOrErrnoOnALoopbackPair",),
    CALLBACK_CLASS: (CALLBACK_METHOD,),
}
DIAGNOSTICS_CLASS = PACKAGE + "DiagnosticsInstrumentedTest"
DIAGNOSTICS_METHODS = (
    "sharesOnlyAReadableDiagnosticCacheFileAndUsesTheDocumentPickerForSaving",
    "sharesTheExactCombinedReportSnapshotAsUtf8",
    "savesAndSharesIdenticalTransportTextAndKeepsRecentAttachmentsReadable",
    "parallelLargeTxtAttachmentsKeepIndependentUrisNamesAndBytes",
    "criticalErrorPostsOneNotificationAndOpensItsDiagnosticEvent",
    "pendingCombinedReportSnapshotIsAPrivateFileUntilDeleted",
    "recreatingDuringSnapshotPreparationLaunchesSafOnceAndSavesTheSameText",
    "recreatingDuringSafWriteKeepsOneWriteAndUnblocksAnotherExport",
    "recreatingAfterSafResultBeforeReadPreservesThePendingWrite",
    "consumedSafSnapshotCannotBeClaimedAgainUntilExplicitRetry",
    "queuedSafResultUsesItsRestoredSnapshotBeforeFallback",
    "registeredSafResultWinsOverInFlightRecovery",
    "restoringSafWithoutResultOffersExplicitRetry",
    "lateSafResultCannotWriteOrCancelWhileRetryWaits",
    "lateSafResultCannotWriteOrCancelANewAttempt",
    "restoredSafCancellationPreservesTheInterruptedWrite",
    "restoringSafWithoutSnapshotUnblocksFutureExport",
    "recreatingActivityTwiceKeepsOneSafRecovery",
    "clearingSafRecoveryOwnerLeavesSnapshotForFreshRecovery",
    "cancelSafClearsSnapshotAndAllowsAnotherSave",
    "failingSafOpenOrWriteRetainsTheSnapshotForExplicitRetry",
    "failedSafRetryPreparationKeepsInterruptedSnapshot",
    "failedReadingRestoredPreparationKeepsSnapshot",
    "missingCorruptAndUncreatedSnapshotsLeaveExportAvailable",
    "recentOrFutureOrphansCannotBlockExportAndActiveSnapshotsSurviveReclamation",
    "finishingAfterSafFailureStopsRetainingTheAbandonedSnapshot",
)


def read_completed_cases(results, *, for_dependency_cache=False):
    reports = sorted(results.rglob("TEST-*.xml"))
    if not reports:
        raise ValueError("Gradle не создал ни одного XML-отчёта Android-тестов")

    cases = set()
    assertion_failures = 0
    for path in reports:
        root = ElementTree.parse(path).getroot()
        suites = list(root.iter("testsuite"))
        if for_dependency_cache and (not suites or
                sum(len(suite.findall("testcase")) for suite in suites) != len(list(root.iter("testcase")))):
            raise ValueError(f"Некорректная структура квитанции Android-тестов в {path.name}")
        for suite in suites:
            rejected_totals = ("errors", "skipped") if for_dependency_cache else ("failures", "errors", "skipped")
            if any(int(suite.attrib[key] if for_dependency_cache else suite.get(key, "0")) for key in rejected_totals):
                raise ValueError(f"Есть ошибки или пропуски в {path.name}")
            if for_dependency_cache:
                # Для сохранения зависимостей подходит полный завершённый набор, даже при assertion failure.
                tests = suite.findall("testcase")
                if (int(suite.attrib["tests"]) != len(tests)
                        or int(suite.attrib["failures"]) != sum(case.find("failure") is not None for case in tests)):
                    raise ValueError(f"Неполная квитанция Android-тестов в {path.name}")
        rejected_cases = ("error", "skipped") if for_dependency_cache else ("failure", "error", "skipped")
        for case in root.iter("testcase"):
            key = (case.attrib["classname"], case.attrib["name"])
            if key in cases or any(case.find(tag) is not None for tag in rejected_cases):
                raise ValueError(f"Тест повторён, пропущен или завершился ошибкой: {key}")
            if for_dependency_cache:
                failures = case.findall("failure")
                if failures:
                    first_line = (failures[0].text or "").partition("\n")[0]
                    exception_class = first_line.partition(": ")[0]
                    if len(failures) != 1 or exception_class not in (
                        "java.lang.AssertionError", "junit.framework.AssertionFailedError"
                    ):
                        raise ValueError(f"Нет подтверждённого assertion failure: {key}")
                    assertion_failures += 1
            cases.add(key)

    expected = {(klass, method) for klass, methods in {**CLASSES, DIAGNOSTICS_CLASS: DIAGNOSTICS_METHODS}.items()
                for method in methods}
    missing, unexpected = sorted(expected - cases), sorted(cases - expected)
    if missing or unexpected:
        raise ValueError(f"Набор Android-тестов не совпадает с ожидаемым: не выполнены {missing}, лишние {unexpected}")
    return cases, assertion_failures


def read_instrumentation(capture, limit, suite, tests, *, allow_transport_progress=False):
    with capture.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit or not raw.endswith(b"\n") or b"\0" in raw:
        raise ValueError("Неполный или некорректный протокол instrumentation")
    path = Path(__file__).with_name("verify-extended-transport-results.py")
    spec = importlib.util.spec_from_file_location("transport_protocol", path)
    protocol = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(protocol)
    completed, _ = protocol.read_protocol(
        raw.decode("utf-8"), suite=suite, tests=tests, allow_transport_progress=allow_transport_progress,
    )
    return completed


def verify_consent(consent_log):
    try:
        completed = read_instrumentation(consent_log, 65536, CONSENT_CLASS, {CONSENT_METHOD})
    except ValueError as error:
        raise ValueError(f"Некорректный протокол системного согласия: {error}") from error
    if completed != {CONSENT_METHOD: 0}:
        raise ValueError("Системный тест согласия на VPN не прошёл")


def summarize(cases):
    counts = Counter(klass for klass, _ in cases)

    return {"executed": len(cases) + 1, "failed": 0, "skipped": 0, "mainSuite": len(cases),
            "systemVpnConsent": 1, "classes": dict(sorted({**counts, CONSENT_CLASS: 1}.items()))}


def verify(results, consent_log):
    verify_consent(consent_log)
    cases, _ = read_completed_cases(results)
    return summarize(cases)


def verify_instrumentation(capture, consent_log):
    """Verify Basic on the exact pair already installed by the operator."""
    verify_consent(consent_log)
    expected = {tuple(selector.split("#", 1)) for selector in selected_methods()}
    completed = read_instrumentation(capture, 4 * 1024 * 1024, None, expected, allow_transport_progress=True)
    if any(status != 0 for status in completed.values()):
        raise ValueError("В основном наборе Basic есть ошибки или пропуски")
    return summarize(completed)


def selected_methods():
    return [f"{class_name}#{method}" for class_name, methods in
            {**CLASSES, DIAGNOSTICS_CLASS: DIAGNOSTICS_METHODS}.items() for method in methods]


EXPORT_CHANGE_CASES = {
    PACKAGE + "BuildAndDiagnosticsUiTest#transportExportOffersSaveShareAndCancelFromOneButton",
    PACKAGE + "DiagnosticsInstrumentedTest#savesAndSharesIdenticalTransportTextAndKeepsRecentAttachmentsReadable",
}


def connected_failure_kind(results):
    """Project current Basic JUnit evidence without emitting test names or payloads."""
    try:
        mode = results.lstat().st_mode
    except FileNotFoundError:
        return "no-junit"
    if not stat.S_ISDIR(mode):
        return None

    def unreadable(error):
        raise error

    expected = set(selected_methods())
    seen = set()
    report_count = 0
    remaining = 4 * 1024 * 1024
    failed_groups = set()
    failed_outcomes = set()
    directory_count = 0
    for directory, children, files in os.walk(results, onerror=unreadable):
        directory_count += 1
        if directory_count > 64 or any((Path(directory) / child).is_symlink() for child in children):
            return None
        for name in files:
            if not (name.startswith("TEST-") and name.endswith(".xml")):
                continue
            report_count += 1
            report = Path(directory) / name
            if report_count > len(expected) or not stat.S_ISREG(report.lstat().st_mode):
                return None
            with report.open("rb") as stream:
                payload = stream.read(remaining + 1)
            remaining -= len(payload)
            if remaining < 0:
                return None
            document = payload.decode("utf-8-sig")
            if "<!DOCTYPE" in document:
                return None
            root = ElementTree.fromstring(document)
            if root.tag not in ("testsuite", "testsuites"):
                return None
            suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
            if (not suites or len(suites) != sum(1 for _ in root.iter("testsuite"))
                    or sum(len(suite.findall("testcase")) for suite in suites) != sum(1 for _ in root.iter("testcase"))):
                return None
            document_totals = Counter()
            for suite in suites:
                cases = suite.findall("testcase")
                outcomes = {"failure": 0, "error": 0, "skipped": 0}
                for case in cases:
                    selector = f'{case.attrib["classname"]}#{case.attrib["name"]}'
                    tags = [child.tag for child in case]  # Attributes and payloads of outcome elements are unused.
                    if selector not in expected or selector in seen or len(tags) > 1 or any(tag not in outcomes for tag in tags):
                        return None
                    seen.add(selector)
                    for tag in tags:
                        outcomes[tag] += 1
                        if tag in ("failure", "error"):
                            failed_groups.add("export" if selector in EXPORT_CHANGE_CASES else "other")
                            failed_outcomes.add(tag)
                totals = {"tests": len(cases), "failures": outcomes["failure"],
                          "errors": outcomes["error"], "skipped": outcomes["skipped"]}
                if any(suite.get(key) != str(value) for key, value in totals.items()):
                    return None
                document_totals.update(totals)
            if root.tag == "testsuites" and any(
                key in root.attrib and root.get(key) != str(value)
                for key, value in document_totals.items()
            ):
                return None
    if report_count == 0:
        return "no-junit"
    if seen == expected and failed_outcomes:
        if not EXPORT_CHANGE_CASES <= expected:
            return "junit-test-failed"
        group = "both" if len(failed_groups) == 2 else failed_groups.pop()
        outcome = "mixed" if len(failed_outcomes) == 2 else failed_outcomes.pop()
        return f"junit-test-failed-{group}-{outcome}"
    return None


def verify_cache_ready(results, release, outcome):
    cases, failures = read_completed_cases(results, for_dependency_cache=True)
    if outcome not in ("success", "failure") or (outcome == "failure") != bool(failures):
        raise ValueError("Исход Android-шага расходится с квитанцией базового набора")
    lines = release.read_text(encoding="utf-8").splitlines()
    status = 1 if outcome == "failure" else 0
    for required in (f"test_status {status}", "cleanup_status 0", "FIXTURE_RELEASE closed", "avd absent"):
        field = required.split()[0] + " "
        if [line for line in lines if line.startswith(field)] != [required]:
            raise ValueError("Нет согласованной квитанции освобождения Android-стенда")
    return len(cases)


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--filter", action="store_true")
    mode.add_argument("--instrumentation", action="store_true")
    mode.add_argument("--connected-failure-kind", type=Path, metavar="RESULTS")
    mode.add_argument("--cache-ready", nargs=3, metavar=("RESULTS", "RELEASE", "OUTCOME"))
    parser.add_argument("paths", nargs="*", type=Path)
    args = parser.parse_args()
    if args.filter:
        selectors = []
        for class_name, methods in CLASSES.items():
            if class_name in LANGUAGE_CLASSES or class_name == PACKAGE + "ApplicationTransportInstrumentedTest":
                # Проверки изоляции приложения выполняются отдельным scope-сценарием.
                selectors.extend(f"{class_name}#{method}" for method in methods)
            elif class_name == CALLBACK_CLASS:
                selectors.append(f"{class_name}#{CALLBACK_METHOD}")
            else:
                selectors.append(class_name)
        selectors.extend(f"{DIAGNOSTICS_CLASS}#{method}" for method in DIAGNOSTICS_METHODS)
        print(",".join(selectors))
        return
    if args.connected_failure_kind is not None:
        if args.paths:
            parser.error("--connected-failure-kind accepts only the results directory")
        try:
            kind = connected_failure_kind(args.connected_failure_kind)
        except (OSError, ValueError, KeyError, ElementTree.ParseError):
            kind = None
        if kind is not None:
            print(kind)
        return
    if args.cache_ready is not None:
        if args.paths:
            parser.error("--cache-ready принимает каталог отчётов, квитанцию освобождения и исход Android-шага")
        try:
            results, release, outcome = args.cache_ready
            completed = verify_cache_ready(Path(results), Path(release), outcome)
        except (OSError, ValueError, KeyError, ElementTree.ParseError) as error:
            parser.exit(1, f"Готовность кэша по Android-тестам не подтверждена: {error}\n")
        print(f"Квитанция подготовки зависимостей: завершены {completed} базовых Android-тестов.")
        return
    if len(args.paths) != 3:
        parser.error("Укажите вход тестов, протокол согласия и путь итогового JSON")
    results, consent_log, summary_file = args.paths
    try:
        verifier = verify_instrumentation if args.instrumentation else verify
        summary = verifier(results, consent_log)
        summary_file.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError, KeyError, ElementTree.ParseError) as error:
        parser.exit(1, f"Android-тесты не подтверждены: {error}\n")
    print(f"Android-тесты: выполнено {summary['executed']}, ошибок 0, пропусков 0.")


if __name__ == "__main__":
    main()
