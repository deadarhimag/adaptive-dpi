package org.adaptivedpi.android.vpn.diagnostics

import org.adaptivedpi.android.vpn.VpnTestEvidence
import org.adaptivedpi.android.vpn.VpnState
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.nio.file.Files
import java.util.UUID

class ErrorReportReasonRecoveryTest {
    @get:Rule(order = Int.MIN_VALUE)
    internal val evidence = VpnTestEvidence()

    @get:Rule val folder = TemporaryFolder()

    @Test
    fun retryPublishesSpecificReasonAndBothFlagsBeforeAnyFurtherWrite() {
        val id = UUID(0, 52)
        val running = VpnSnapshot(VpnState.TestSessionRunning)
        for (retryOnImport in listOf(false, true)) {
            val root = folder.newFolder()
            fun journal() = DiagnosticJournal(root)
            val seed = DiagnosticCenter(journal(), "0.1.0", 36, "16") { it.id == id }
            seed.markActive(running, id)
            val marker = checkNotNull(journal().readActive())
            seed.persistCritical(DiagnosticCode.VpnUnexpectedStop, running, null, id)
            seed.notifyOnce(id)
            val saved = journal().read().single()
            assertEquals(DiagnosticCode.VpnUnexpectedStop, saved.code)
            assertEquals(id, saved.id)
            assertEquals(true, saved.notified)
            assertEquals(false, saved.acknowledged)
            // На диске сохранился и маркер того же сеанса.
            journal().markActive(marker)
            val file = root.resolve("journal").toPath()
            val backup = Files.move(file, file.resolveSibling("saved-history"))
            Files.createDirectory(file)
            val center = DiagnosticCenter(journal(), "0.1.0", 36, "16") { false }
            val pending = center.events.value.single()
            assertEquals(DiagnosticCode.VpnInterrupted, pending.code)
            assertEquals(id, pending.id)
            checkReport(center, pending, historyRead = false)

            if (retryOnImport) center.acknowledge(id)
            Files.delete(file)
            Files.move(backup, file)
            if (retryOnImport) {
                evidence.perform("import-after-journal-recovery") { center.recordProcessExits(emptyList()) }
            } else {
                evidence.perform("acknowledge-after-journal-recovery") { center.acknowledge(id) }
            }

            // До любой следующей записи, которая могла бы заново опубликовать снимок.
            val expected = saved.copy(acknowledged = true)
            checkReport(center, expected, historyRead = true)
            // Пустой импорт публикует снимок без записи. Для store проверяем также повторное открытие.
            if (!retryOnImport) {
                assertEquals(expected, journal().read().single())
                checkReport(DiagnosticCenter(journal(), "0.1.0", 36, "16") { false }, expected, historyRead = true)
            }
        }
    }

    private fun checkReport(center: DiagnosticCenter, expected: DiagnosticEvent, historyRead: Boolean) {
        val snapshot = center.errorReport
        assertEquals(listOf(expected), center.events.value)
        assertEquals(DiagnosticErrorReportSnapshot(listOf(expected), historyRead = historyRead), snapshot)
        val section = combinedDiagnosticReport(
            null, "16", 36, null, VpnState.Idle, VpnEventHistoryState(loaded = true), snapshot.entries,
            unreadableErrors = snapshot.unreadableRecords, errorHistoryRead = snapshot.historyRead,
            errorRecoveryReadFailed = snapshot.recoveryReadFailed,
        ).substringAfter("\nЖурнал ошибок\n", "")
        val warning = if (historyRead) "" else "Не удалось прочитать журнал ошибок.\n"
        assertEquals(warning + "\n" + expected.report(), section)
        assertEquals("Идентификатор: ${expected.id}", section.lineSequence().single { it.startsWith("Идентификатор:") })
        assertEquals("Код: ${expected.code}", section.lineSequence().single { it.startsWith("Код:") })
    }
}
