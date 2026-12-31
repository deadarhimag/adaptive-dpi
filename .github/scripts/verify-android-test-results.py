import argparse
import json
import re
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree


PACKAGE = "org.adaptivedpi.android."
CONSENT_CLASS = PACKAGE + "VpnConsentInstrumentedTest"
CONSENT_METHOD = "grantsVpnThroughAndroidConfirmationDialog"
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

    reports = sorted(results.rglob("TEST-*.xml"))
    if not reports:
        raise ValueError("Gradle не создал ни одного XML-отчёта Android-тестов")

    cases = set()
    for path in reports:
        root = ElementTree.parse(path).getroot()
        for suite in root.iter("testsuite"):
            if any(int(suite.get(key, "0")) for key in ("failures", "errors", "skipped")):
                raise ValueError(f"Есть ошибки или пропуски в {path.name}")
        for case in root.iter("testcase"):
            key = (case.attrib["classname"], case.attrib["name"])
            if key in cases or any(case.find(tag) is not None for tag in ("failure", "error", "skipped")):
                raise ValueError(f"Тест повторён, пропущен или завершился ошибкой: {key}")
            cases.add(key)

    expected = {(klass, method) for klass, methods in {**CLASSES, DIAGNOSTICS_CLASS: DIAGNOSTICS_METHODS}.items()
                for method in methods}
    missing, unexpected = sorted(expected - cases), sorted(cases - expected)
    if missing or unexpected:
        raise ValueError(f"Набор Android-тестов не совпадает с ожидаемым: не выполнены {missing}, лишние {unexpected}")
    counts = Counter(klass for klass, _ in cases)

    return {"executed": len(cases) + 1, "failed": 0, "skipped": 0, "mainSuite": len(cases),
            "systemVpnConsent": 1, "classes": dict(sorted({**counts, CONSENT_CLASS: 1}.items()))}


def selected_methods():
    return [f"{class_name}#{method}" for class_name, methods in
            {**CLASSES, DIAGNOSTICS_CLASS: DIAGNOSTICS_METHODS}.items() for method in methods]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--filter", action="store_true")
    parser.add_argument("paths", nargs="*", type=Path)
    args = parser.parse_args()
    if args.filter:
        language = (f"{klass}#{method}" for klass, methods in LANGUAGE_CLASSES.items() for method in methods)
        diagnostics = (f"{DIAGNOSTICS_CLASS}#{method}" for method in DIAGNOSTICS_METHODS)
        print(",".join((*(klass for klass in CLASSES if klass not in LANGUAGE_CLASSES), *language, *diagnostics)))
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
