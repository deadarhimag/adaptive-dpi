package org.adaptivedpi.android.vpn.diagnostics

import android.app.ApplicationExitInfo
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

class DiagnosticCrossBootAgeTest {
    @get:Rule
    val temporary = TemporaryFolder()

    @Test
    fun reopenedJournalKeepsForeignAgeAndExpiresCurrentBootWithoutReimport() {
        val expiry = 500L
        val wall = 1_000_000L
        val bootAElapsed = 200L
        val bootBFirstElapsed = 10_000L
        var bootBElapsed = bootBFirstElapsed

        val exitA = ProcessExitRecord(7, wall - 1_000, ApplicationExitInfo.REASON_ANR, "fixture")
        val exitB = exitA.copy(timestampMillis = wall - 1)
        val idA = ExitReasonReader.idOf(exitA)
        val idB = ExitReasonReader.idOf(exitB)

        val directory = temporary.newFolder("diagnostics")
        val file = File(directory, "journal")
        fun bootA() = DiagnosticJournal(directory, maxAgeMillis = expiry, clock = { wall },
            monotonicMillis = { bootAElapsed }, bootCount = 1)
        fun bootB() = DiagnosticJournal(directory, maxAgeMillis = expiry, clock = { wall },
            monotonicMillis = { bootBElapsed }, bootCount = 2)
        fun center(journal: DiagnosticJournal) = DiagnosticCenter(journal, "1", 36, "16") { false }

        val first = center(bootA())
        first.recordProcessExits(listOf(exitA))
        val old = first.events.value.single()
        assertEquals(idA, old.id)
        assertEquals(DiagnosticCode.ProcessExitAnr, old.code)
        assertEquals(exitA.timestampMillis, old.timeMillis)
        assertEquals(DiagnosticAge("1", bootAElapsed), old.age)
        println("A persisted\n" + file.readText())

        val nextJournal = bootB()
        val next = center(nextJournal)
        assertEquals("foreign observation survives reopening", listOf(old), next.events.value)
        assertEquals("foreign age is not a read loss", 0L, next.unreadableRecords)
        next.recordProcessExits(listOf(exitB, exitA))
        val current = next.events.value.first()
        assertEquals(idB, current.id)
        assertEquals(exitB.timestampMillis, current.timeMillis)
        assertEquals(DiagnosticAge("2", bootBFirstElapsed), current.age)
        assertEquals("one observation per exit", listOf(current, old), next.events.value)

        bootBElapsed = bootBFirstElapsed + expiry - 1
        next.prune()
        assertEquals("current observation survives immediately before its deadline", listOf(current, old), next.events.value)
        println("B at deadline minus 1\n" + file.readText())

        bootBElapsed++
        next.prune()
        assertEquals("only current observation expires at its deadline", listOf(old), next.events.value)
        println("B at deadline\n" + file.readText())

        val restoredJournal = bootB()
        val restored = center(restoredJournal)
        assertEquals(listOf(old), restored.events.value)
        restored.recordProcessExits(listOf(exitB, exitA))
        assertEquals("reopen and replay must not import the expired exit again", listOf(old), restored.events.value)
        assertEquals(listOf(old), restoredJournal.read())
        assertEquals(listOf(idB, idA), restoredJournal.processExitIds)
        assertEquals(0L, restored.unreadableRecords)
        assertTrue(restored.recovered.isEmpty())
        println("B reopened and replayed\n" + file.readText())
    }
}
