package org.adaptivedpi.android.vpn.diagnostics

import org.adaptivedpi.android.vpn.VpnState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.time.Instant
import java.util.UUID

class ErrorReportRecoveryTimeTest {
    @get:Rule val folder = TemporaryFolder()

    @Test
    fun recoveredAndStoredErrorsKeepTheirOwnUtcTimesInTxt() {
        val directory = folder.newFolder()
        val crashId = UUID(0, 531)
        val historyId = UUID(0, 532)
        val laterHistoryId = UUID(0, 533)
        val crashUtc = "2026-01-02T03:04:05.123Z"
        val historyUtc = "2026-01-02T04:05:06.789Z"
        val laterHistoryUtc = "2026-01-02T06:07:08.234Z"
        val recoveryUtc = "2026-01-03T05:06:07.456Z"
        val expected = mapOf(crashId to crashUtc, historyId to historyUtc, laterHistoryId to laterHistoryUtc)
        var now = Instant.parse(historyUtc).toEpochMilli()
        fun journal() = DiagnosticJournal(directory, clock = { now }, monotonicMillis = { 10_000 }, bootCount = 1)
        fun center(journal: DiagnosticJournal) = DiagnosticCenter(journal, "0.1.0", 36, "16") { false }
        val idle = VpnSnapshot(VpnState.Idle)
        val seedJournal = journal()
        val seeded = center(seedJournal)
        assertEquals(historyId, seeded.persistCritical(DiagnosticCode.SaveFailed, idle, null, historyId))
        now = Instant.parse(laterHistoryUtc).toEpochMilli()
        assertEquals(laterHistoryId, seeded.persistCritical(DiagnosticCode.ShareFailed, idle, null, laterHistoryId))
        now = Instant.parse(crashUtc).toEpochMilli()
        seeded.captureCrash(idle, IllegalStateException("fixture"), crashId)
        assertEquals(crashId, seedJournal.readCrash()?.id)

        fun verify(phase: String, center: DiagnosticCenter): List<Pair<UUID, String>> {
            val errors = center.errorReport
            val section = combinedDiagnosticReport(
                null, "16", 36, null, VpnState.Idle, VpnEventHistoryState(loaded = true), errors.entries,
                unreadableErrors = errors.unreadableRecords, errorHistoryRead = errors.historyRead,
                errorRecoveryReadFailed = errors.recoveryReadFailed,
            ).substringAfter("\nЖурнал ошибок\n", "")
            val blocks = section.split("Диагностический отчёт adaptive-dpi-android\n").drop(1)
            val rendered = blocks.map { block ->
                val lines = block.lineSequence().toList()
                val id = UUID.fromString(lines.single { it.startsWith("Идентификатор: ") }.removePrefix("Идентификатор: "))
                val utc = lines.single { it.startsWith("Дата и время (UTC): ") }.removePrefix("Дата и время (UTC): ")
                id to utc
            }
            assertEquals(expected.size, rendered.size)
            assertEquals(expected, rendered.toMap())
            assertEquals(errors.entries.map { it.id }, rendered.map { it.first })
            println("$phase: $rendered; recovery at $recoveryUtc; TXT order matches published list")
            return rendered
        }

        now = Instant.parse(recoveryUtc).toEpochMilli()
        val restored = center(journal())
        assertEquals(crashId, restored.recovered.single().first.id)
        val initial = verify("restored", restored)
        val chronological = initial.sortedBy { Instant.parse(it.second) }
        assertTrue("Фикстура должна различать порядок списка и сортировку по UTC",
            initial != chronological && initial != chronological.asReversed())
        val reread = center(journal())
        assertTrue(reread.recovered.isEmpty())
        assertEquals(initial, verify("reread", reread))
    }
}
