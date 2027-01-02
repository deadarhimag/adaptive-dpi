package org.adaptivedpi.android.vpn.diagnostics

import org.adaptivedpi.android.vpn.VpnTestEvidence
import org.adaptivedpi.android.vpn.VpnState
import org.adaptivedpi.android.vpn.TransportSnapshot
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.time.OffsetDateTime
import java.util.UUID

class CombinedDiagnosticReportTest {
    @get:Rule(order = Int.MIN_VALUE)
    internal val evidence = VpnTestEvidence()

    @get:Rule val folder = TemporaryFolder()

    @Test
    fun includesMetadataAndBothJournalsWithRedactedErrorDetails() {
        val session = UUID.randomUUID()
        val time = OffsetDateTime.parse("2026-11-22T10:30:00+03:00")
        val event = VpnJournalEvent.create(VpnEventType.Started, session, time = time)
        val error = DiagnosticEvent.create(
            DiagnosticCode.TunnelFailed, "0.1.0", 36, VpnSnapshot(VpnState.StartFailed),
            IllegalStateException("Cookie=session-secret https://private.example/access?token=secret"),
        )
        val report = combinedDiagnosticReport(
            "0.1.0", "16", 36, "ReferenceAndroidFixture\u0000", VpnState.TestSessionRunning,
            VpnEventHistoryState(listOf(event), loaded = true), listOf(error),
        )

        val expected = listOf(
            "Версия приложения: 0.1.0", "Версия Android: 16 (API 36)", "Модель устройства: ReferenceAndroidFixture",
            "Состояние VPN: TestSessionRunning", "Сетевой движок: пока не подключён",
            "Журнал событий VPN", "2026-11-22T10:30:00+03:00 · INFO", "Сеанс: $session",
            "Журнал ошибок", error.id.toString(), "Исключение: IllegalStateException",
        )
        expected.forEach { assertTrue(it, report.contains(it)) }
        listOf("Cookie=", "session-secret", "private.example", "token=", "\u0000").forEach {
            assertFalse(it, report.contains(it))
        }
    }

    @Test
    fun explainsMissingEntriesAndHistoryReadFailure() {
        val report = combinedDiagnosticReport(
            null, "16", 36, null, VpnState.Idle, VpnEventHistoryState(loaded = true, storageError = true), emptyList(),
        )
        assertTrue(report.contains("Модель устройства: неизвестна"))
        assertTrue(report.contains("Хранилище журнала недоступно"))
        assertTrue(report.contains("Журнал ошибок\nЗаписей нет."))
    }

    @Test
    fun buildIdentityDistinguishesApksWithTheSameVersionName() {
        fun report(build: BuildIdentity) = combinedDiagnosticReport(
            "0.1.1", "16", 36, "ReferenceAndroidFixture", VpnState.Idle,
            VpnEventHistoryState(loaded = true, unreadableRecords = 2), emptyList(), build = build,
        )
        val first = report(BuildIdentity(25, "41", "a1b2c3d4e5f6", false))
        val second = report(BuildIdentity(26, "42", "0f1e2d3c4b5a", true))
        assertTrue(first.contains("Сборка: код версии 25, запуск CI 41, коммит a1b2c3d4e5f6"))
        assertTrue(second.contains("Сборка: код версии 26, запуск CI 42, коммит 0f1e2d3c4b5a, есть локальные изменения"))
        assertTrue(first.contains("Повреждённые записи на диске: 2. История неполная."))
        val local = report(BuildIdentity(null, "local", "evil\nline", false))
        assertTrue(local.contains("Сборка: код версии неизвестен, локальная сборка, коммит неизвестен"))
        assertFalse(local.contains("evil"))
    }

    @Test
    fun includesAggregatesAndDistinguishesEngineReadinessFromBidirectionalTraffic() {
        val transport = TransportSnapshot(true, 3, 2, 30, 0, 1, 2)
        val report = combinedDiagnosticReport(
            "0.1.1", "16", 36, "ReferenceAndroidFixture", VpnState.EngineRunning,
            VpnEventHistoryState(), emptyList(), transport,
        )
        assertTrue(report.contains("локальный транспорт запущен"))
        assertTrue(report.contains("Передача данных в обе стороны: ожидается"))
        assertTrue(report.contains("Пакеты TUN: отправлено 3, получено 2"))
        assertTrue(transport.copy(receivedBytes = 24).transferred)
        assertFalse(transport.transferred)
    }

    @Test
    fun errorJournalDoesNotReportEmptyWhenReadingFailed() {
        val idle = VpnSnapshot(VpnState.Idle)
        val history = VpnEventHistoryState(loaded = true)
        val empty = "Записей нет."
        val unavailable = "Не удалось прочитать журнал ошибок."
        val unknown = "Количество записей неизвестно."
        fun load(directory: java.io.File) = DiagnosticCenter(DiagnosticJournal(directory), null, 36, "16") { false }

        fun section(center: DiagnosticCenter): String {
            val errors = center.errorReport
            val report = combinedDiagnosticReport(
                null, "16", 36, null, VpnState.Idle, history, errors.entries,
                unreadableErrors = errors.unreadableRecords,
                errorHistoryRead = errors.historyRead,
            )
            return report.substringAfter("\nЖурнал ошибок\n", "").trimEnd()
        }

        val absentFile = load(folder.newFolder())
        val emptyFile = load(folder.newFolder().apply { resolve("journal").writeText("") })
        org.junit.Assert.assertEquals(empty, section(absentFile))
        org.junit.Assert.assertEquals(empty, section(emptyFile))

        val blockedDirectory = folder.newFolder()
        val blockedJournal = blockedDirectory.resolve("journal").apply { check(mkdir()) }
        val failed = load(blockedDirectory)
        org.junit.Assert.assertEquals(0L, failed.unreadableRecords)
        assertTrue(failed.events.value.isEmpty())
        org.junit.Assert.assertEquals("$unavailable\n$unknown", section(failed))

        val entry = failed.record(DiagnosticCode.SaveFailed, idle)
        val partial = section(failed)
        assertTrue(partial.startsWith("$unavailable\n"))
        assertTrue(partial.contains(entry.id.toString()))
        assertFalse(partial.lineSequence().any { it == empty || it == unknown })

        check(blockedJournal.delete())
        blockedJournal.writeText("")
        val next = failed.record(DiagnosticCode.ShareFailed, idle)
        val retried = section(failed)
        assertFalse(retried.lineSequence().any { it == unavailable || it == unknown || it == empty })
        assertTrue(retried.contains(entry.id.toString()))
        assertTrue(retried.contains(next.id.toString()))
    }

    @Test
    fun errorJournalReportIncludesCrashSlotLossesAfterCapture() {
        fun section(snapshot: DiagnosticErrorReportSnapshot): String = combinedDiagnosticReport(
            null, "16", 36, null, VpnState.Idle, VpnEventHistoryState(loaded = true), snapshot.entries,
            unreadableErrors = snapshot.unreadableRecords, errorHistoryRead = snapshot.historyRead,
        ).substringAfter("\nЖурнал ошибок\n", "").trimEnd()

        org.junit.Assert.assertEquals("Журнал ошибок загружается.", section(DiagnosticErrorReportSnapshot()))

        val directory = folder.newFolder()
        val journal = DiagnosticJournal(directory)
        val center = DiagnosticCenter(journal, null, 36, "16") { false }
        val idle = VpnSnapshot(VpnState.Idle)
        val entry = center.record(DiagnosticCode.SaveFailed, idle)
        assertFalse(section(center.errorReport).contains("Нечитаемые записи"))

        directory.resolve("last-crash").writeText("повреждённая строка\n")
        center.captureCrash(idle, IllegalStateException("fixture"))
        org.junit.Assert.assertEquals(1L, center.unreadableRecords)

        val report = section(center.errorReport)
        assertTrue(report, report.startsWith(
            "Нечитаемые записи журнала ошибок и слотов восстановления: 1. Журнал неполон.\n",
        ))
        assertTrue(report.contains(entry.id.toString()))
        assertFalse(report.lineSequence().any { it == "Записей нет." || it == "Количество записей неизвестно." })
    }

    @Test
    fun errorReportKeepsRecoveryReadFailureUntilTheSameSlotCanBeRead() {
        val directory = folder.newFolder()
        val active = directory.resolve("active-vpn").apply { check(mkdir()) }
        val journal = DiagnosticJournal(directory)
        val center = DiagnosticCenter(journal, null, 36, "16") { false }
        val idle = VpnSnapshot(VpnState.Idle)
        val warning = "Не удалось прочитать слот восстановления журнала ошибок."
        val unknown = "Количество записей неизвестно."
        fun section(): String {
            val errors = center.errorReport
            return combinedDiagnosticReport(
                null, "16", 36, null, VpnState.Idle, VpnEventHistoryState(loaded = true), errors.entries,
                unreadableErrors = errors.unreadableRecords, errorHistoryRead = errors.historyRead,
                errorRecoveryReadFailed = errors.recoveryReadFailed,
            ).substringAfter("\nЖурнал ошибок\n", "").trimEnd()
        }

        org.junit.Assert.assertEquals(0L, center.errorReport.unreadableRecords)
        org.junit.Assert.assertEquals("$warning\n$unknown", section())

        org.junit.Assert.assertEquals(null, journal.readCrash())
        val entry = center.record(DiagnosticCode.SaveFailed, idle)
        assertTrue(journal.read().any { it.id == entry.id })
        val partial = section()
        assertTrue(partial.startsWith("$warning\n"))
        assertTrue(partial.contains(entry.id.toString()))
        assertFalse(partial.lineSequence().any { it == unknown || it == "Записей нет." })

        check(active.delete())
        active.writeText("")
        val marker = UUID.randomUUID()
        center.markActive(idle, marker)
        assertFalse(section().contains(warning))
        org.junit.Assert.assertEquals(marker, journal.readActive()?.id)

        val crash = directory.resolve("last-crash").apply { check(mkdir()) }
        assertTrue(runCatching(journal::readCrash).isFailure)
        assertTrue(section().contains(warning))
        org.junit.Assert.assertEquals(marker, journal.readActive()?.id)
        assertTrue(section().contains(warning))

        check(crash.delete())
        org.junit.Assert.assertEquals(null, journal.readCrash())
        assertFalse(section().contains(warning))
        assertTrue(section().contains(entry.id.toString()))
    }

    @Test
    fun errorRecoveryProvidesTheOldSessionOnce() {
        val journal = DiagnosticJournal(folder.root)
        val session = UUID.randomUUID()
        val snapshot = VpnSnapshot(VpnState.TestSessionRunning)
        DiagnosticCenter(journal, "0.1.0", 36, "16") { false }.apply {
            markActive(snapshot, session)
            captureCrash(snapshot, IllegalStateException("secret"), session)
        }

        val (event, recoveredSession) = DiagnosticCenter(journal, "0.1.0", 36, "16") { false }.recovered.single()
        assertTrue(event.code == DiagnosticCode.AppCrash)
        assertTrue(recoveredSession == session)
        assertTrue(DiagnosticCenter(journal, "0.1.0", 36, "16") { false }.recovered.isEmpty())
    }

    @Test
    fun aCrashDoesNotInheritTheMarkerOfAnUnrelatedSession() {
        val journal = DiagnosticJournal(folder.root)
        val snapshot = VpnSnapshot(VpnState.TestSessionRunning)
        DiagnosticCenter(journal, "0.1.0", 36, "16") { false }.apply {
            markActive(snapshot, UUID.randomUUID())
            captureCrash(snapshot, IllegalStateException("secret"), UUID.randomUUID())
        }
        val recovered = DiagnosticCenter(journal, "0.1.0", 36, "16") { false }.recovered.single()
        assertTrue(recovered.first.code == DiagnosticCode.AppCrash)
        assertTrue(recovered.second == null)
    }
}
