package org.adaptivedpi.android.vpn.diagnostics

import android.app.ApplicationExitInfo
import org.adaptivedpi.android.vpn.VpnState
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

class DiagnosticJournalRecoveryTest {
    @get:Rule
    val temporary = TemporaryFolder()

    @Test
    fun damagedHistoryRecoversNeighborsAndKeepsAnOrphanedImportKey() {
        val directory = temporary.newFolder("diagnostics")
        val file = File(directory, "journal")
        val wall = 10_000L
        val exit = ProcessExitRecord(7, wall - 100, ApplicationExitInfo.REASON_ANR, "fixture")
        val exitId = ExitReasonReader.idOf(exit)
        val idle = VpnSnapshot(VpnState.Idle)
        fun journal() = DiagnosticJournal(directory, clock = { wall }, monotonicMillis = { 100L }, bootCount = 1)
        fun center(journal: DiagnosticJournal) = DiagnosticCenter(journal, "1", 36, "16") { false }

        val firstJournal = journal()
        val first = center(firstJournal)
        first.recordProcessExits(listOf(exit))
        assertEquals(exitId, first.events.value.single().id)
        assertEquals(listOf(exitId), firstJournal.processExitIds)

        val right = first.record(DiagnosticCode.SaveFailed, idle)
        val middle = first.record(DiagnosticCode.ShareFailed, idle)
        val left = first.record(DiagnosticCode.SaveFailed, idle)
        val intactEvents = listOf(left, middle, right)
        // Задаём журнал с уже учтённым ключом и без события завершения.
        firstJournal.write(intactEvents)
        val baselineJournal = journal()
        val baseline = center(baselineJournal)
        assertEquals(intactEvents, baseline.events.value)
        assertEquals(listOf(exitId), baselineJournal.processExitIds)
        assertEquals(0L, baseline.unreadableRecords)
        val intactRows = file.readLines()
        assertEquals(4, intactRows.size)
        assertEquals("exits\t$exitId", intactRows.first())
        assertEquals(middle.id.toString(), intactRows[2].split('\t')[1])

        val damagedRow = "2\ttruncated-fixture"
        val damagedRows = listOf(intactRows[0], intactRows[1], damagedRow, intactRows[3])
        file.writeText(damagedRows.joinToString("\n", postfix = "\n"))
        println("Damaged input\n" + file.readText())

        val survivors = listOf(left, right)
        val recovered = center(journal())
        assertEquals("recovery retains both neighboring events in order", survivors, recovered.events.value)
        assertEquals("one bad row increments the loss count once", 1L, recovered.unreadableRecords)
        val recoveredBytes = file.readBytes()
        val recoveredRows = file.readLines()
        assertEquals("loss\t1", recoveredRows.first())
        assertEquals(listOf(intactRows[1], intactRows[3]), recoveredRows.takeLast(2))
        println("After recovery rewrite\n" + recoveredBytes.toString(Charsets.UTF_8))

        val reopenedJournal = journal()
        val reopened = center(reopenedJournal)
        assertEquals("reopening must not recount the recovered loss", 1L, reopened.unreadableRecords)
        assertEquals(survivors, reopened.events.value)
        reopened.recordProcessExits(listOf(exit))
        assertEquals("replaying the exit must not restore its event", survivors, reopened.events.value)
        assertEquals(listOf(exitId), reopenedJournal.processExitIds)
        assertEquals(listOf("loss\t1", intactRows[0], intactRows[1], intactRows[3]), recoveredRows)
        assertArrayEquals("reopen and replay preserve recovered bytes", recoveredBytes, file.readBytes())

        val finalJournal = journal()
        val final = center(finalJournal)
        assertEquals(survivors, final.events.value)
        assertEquals(listOf(exitId), finalJournal.processExitIds)
        assertEquals(1L, final.unreadableRecords)
        assertArrayEquals(recoveredBytes, file.readBytes())
        println("After replay and final reopen: events=${final.events.value.size}, keys=${finalJournal.processExitIds.size}, loss=${final.unreadableRecords}, bytes unchanged")
    }
}
