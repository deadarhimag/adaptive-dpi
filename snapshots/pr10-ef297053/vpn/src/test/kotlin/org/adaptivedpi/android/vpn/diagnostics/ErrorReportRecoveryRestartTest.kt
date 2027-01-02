package org.adaptivedpi.android.vpn.diagnostics

import org.adaptivedpi.android.vpn.VpnTestEvidence
import org.adaptivedpi.android.vpn.VpnState
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.nio.file.Files
import java.util.UUID

class ErrorReportRecoveryRestartTest {
    @get:Rule(order = Int.MIN_VALUE)
    internal val evidence = VpnTestEvidence()

    @get:Rule val folder = TemporaryFolder()

    @Test
    fun restoredCrashSlotAppearsInTxtAndStaysReadableAfterRestart() {
        val directory = folder.newFolder()
        evidence.perform("report-with-crash-slot-blocked") { reportWhileSlotIsBlocked(directory) }
        evidence.perform("report-after-crash-slot-restore") { reportAfterRestoringSlot(directory) }
        evidence.perform("report-after-restart") { reportAfterRestart(directory) }
    }

    internal fun reportWhileSlotIsBlocked(directory: File) {
        val journal = DiagnosticJournal(directory)
        val idle = VpnSnapshot(VpnState.Idle)
        val seeded = center(journal)
        assertEquals(historyId, seeded.persistCritical(DiagnosticCode.SaveFailed, idle, null, historyId))
        seeded.captureCrash(idle, IllegalStateException("fixture"), crashId)
        assertEquals(crashId, journal.readCrash()?.id)
        val slot = directory.resolve("last-crash").toPath()
        val original = Files.readAllBytes(slot)
        val held = directory.resolve("held-crash").toPath()
        Files.move(slot, held)
        Files.createDirectory(slot)

        evidence.withCleanup("verify-blocked-crash-slot", "restore-crash-slot-fixture", cleanup = {
            Files.delete(slot)
            Files.move(held, slot)
        }) {
            val blocked = center(DiagnosticJournal(directory))
            assertTrue(blocked.recovered.isEmpty())
            val section = errorSection(blocked)
            assertTrue(section, section.startsWith("$warning\n"))
            assertTrue(section, section.lineSequence().count { historyId.toString() in it } == 1)
            assertFalse(section, section.contains(crashId.toString()))
            assertFalse(section, section.lineSequence().any { it == unknown || it == "Записей нет." })
        }
        assertArrayEquals(original, Files.readAllBytes(slot))
    }

    internal fun reportAfterRestoringSlot(directory: File) {
        val journal = DiagnosticJournal(directory)
        val restored = center(journal)
        assertEquals(crashId, restored.recovered.single().first.id)
        assertEquals(setOf(crashId, historyId), journal.read().map { it.id }.toSet())
        assertKnownEntries(restored)
    }

    internal fun reportAfterRestart(directory: File) {
        val restarted = center(DiagnosticJournal(directory))
        assertTrue(restarted.recovered.isEmpty())
        assertKnownEntries(restarted)
    }

    private fun assertKnownEntries(center: DiagnosticCenter) {
        val entries = center.errorReport.entries
        assertEquals(2, entries.size)
        assertEquals(mapOf(crashId to DiagnosticCode.AppCrash, historyId to DiagnosticCode.SaveFailed),
            entries.associate { it.id to it.code })
        val section = errorSection(center)
        assertEquals(section, 1, section.lineSequence().count { crashId.toString() in it })
        assertEquals(section, 1, section.lineSequence().count { historyId.toString() in it })
        assertFalse(section, section.lineSequence().any { it == warning || it == unknown || it == "Записей нет." })
    }

    private fun center(journal: DiagnosticJournal) = DiagnosticCenter(journal, "0.1.0", 36, "16") { false }

    private fun errorSection(center: DiagnosticCenter): String {
        val errors = center.errorReport
        return combinedDiagnosticReport(
            null, "16", 36, null, VpnState.Idle, VpnEventHistoryState(loaded = true), errors.entries,
            unreadableErrors = errors.unreadableRecords, errorHistoryRead = errors.historyRead,
            errorRecoveryReadFailed = errors.recoveryReadFailed,
        ).substringAfter("\nЖурнал ошибок\n", "").trimEnd()
    }

    private companion object {
        val crashId = UUID(0, 53)
        val historyId = UUID(0, 54)
        const val warning = "Не удалось прочитать слот восстановления журнала ошибок."
        const val unknown = "Количество записей неизвестно."
    }
}
