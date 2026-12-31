import argparse
import json
import re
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


def verify(results, consent_log):
    consent = consent_log.read_text(encoding="utf-8")
    for line in (f"INSTRUMENTATION_STATUS: class={CONSENT_CLASS}",
                 f"INSTRUMENTATION_STATUS: test={CONSENT_METHOD}",
                 "INSTRUMENTATION_CODE: -1"):
        if line not in consent.splitlines():
            raise ValueError(f"В протоколе системного согласия отсутствует {line}")
    statuses = re.findall(r"^INSTRUMENTATION_STATUS_CODE: (-?\d+)$", consent, re.MULTILINE)
    if statuses != ["1", "0"] or not re.search(r"^OK \(1 test\)$", consent, re.MULTILINE):
        raise ValueError("Системное согласие на VPN не подтверждено успешным тестом")

    cases, _ = read_completed_cases(results)
    counts = Counter(klass for klass, _ in cases)

    return {"executed": len(cases) + 1, "failed": 0, "skipped": 0, "mainSuite": len(cases),
            "systemVpnConsent": 1, "classes": dict(sorted({**counts, CONSENT_CLASS: 1}.items()))}


def selected_methods():
    return [f"{class_name}#{method}" for class_name, methods in
            {**CLASSES, DIAGNOSTICS_CLASS: DIAGNOSTICS_METHODS}.items() for method in methods]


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
        parser.error("Укажите каталог отчётов, протокол согласия и путь итогового JSON")
    results, consent_log, summary_file = args.paths
    try:
        summary = verify(results, consent_log)
        summary_file.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError, KeyError, ElementTree.ParseError) as error:
        parser.exit(1, f"Android-тесты не подтверждены: {error}\n")
    print(f"Android-тесты: выполнено {summary['executed']}, ошибок 0, пропусков 0.")


if __name__ == "__main__":
    main()
