package org.adaptivedpi.android.vpn.diagnostics

import org.adaptivedpi.android.vpn.VpnTestEvidence
import android.app.ApplicationExitInfo
import org.adaptivedpi.android.vpn.VpnState
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

class ProcessExitWindowTest {
    @get:Rule(order = Int.MIN_VALUE)
    internal val evidence = VpnTestEvidence()

    @get:Rule
    val temporary = TemporaryFolder()

    @Test
    fun fullExitWindowSurvivesRotationAndImportsOnlyTheNewExit() {
        val now = 1_000_000L
        val syntheticProcess = "example.invalid:fixture"
        fun record(number: Int) = ProcessExitRecord(
            10_000 + number, now - 100 + number, ApplicationExitInfo.REASON_ANR, syntheticProcess,
        )
        fun journal() = DiagnosticJournal(temporary.root, clock = { now }, monotonicMillis = { 100L }, bootCount = 1)
        fun center(journal: DiagnosticJournal) = DiagnosticCenter(journal, "1.0", 36, "16", notify = { false })

        val initialWindow = (16 downTo 1).map(::record)
        val initialIds = initialWindow.map(ExitReasonReader::idOf)
        val firstJournal = journal()
        val first = center(firstJournal)
        first.recordProcessExits(initialWindow)
        assertEquals("Полный импорт", initialIds, first.events.value.map { it.id })
        assertEquals("16 сохранённых ключей", initialIds, firstJournal.processExitIds)

        val regularIds = List(24) {
            first.record(DiagnosticCode.SaveFailed, VpnSnapshot(VpnState.Idle)).id
        }.asReversed()
        val afterRotation = regularIds + initialIds.take(8)
        val file = File(temporary.root, "journal")
        val rotatedBytes = file.readBytes()
        assertEquals("Квота вытеснила восемь событий с сохранёнными ключами", afterRotation, first.events.value.map { it.id })
        assertTrue(rotatedBytes.size <= 32 * 1024)

        val restartedJournal = journal()
        val restarted = center(restartedJournal)
        assertEquals(afterRotation, restarted.events.value.map { it.id })
        assertEquals(initialIds, restartedJournal.processExitIds)
        restarted.recordProcessExits(initialWindow)
        assertEquals(afterRotation, restarted.events.value.map { it.id })
        assertArrayEquals("Повтор исходного окна сохраняет файл", rotatedBytes, file.readBytes())

        val newest = record(17)
        val newId = ExitReasonReader.idOf(newest)
        val advancedWindow = listOf(newest) + initialWindow.dropLast(1)
        val advancedIds = listOf(newId) + initialIds.dropLast(1)
        val afterAdvance = listOf(newId) + afterRotation.dropLast(1)
        restarted.recordProcessExits(advancedWindow)
        assertEquals("Добавилось только одно событие, последнее вытеснено квотой", afterAdvance, restarted.events.value.map { it.id })
        assertEquals("15 пересекающихся ключей и один новый", advancedIds, restartedJournal.processExitIds)
        val advancedBytes = file.readBytes()
        assertTrue(advancedBytes.size <= 32 * 1024)
        assertFalse(advancedBytes.toString(Charsets.UTF_8).contains(syntheticProcess))

        val finalJournal = journal()
        val reopened = center(finalJournal)
        assertEquals(afterAdvance, reopened.events.value.map { it.id })
        assertEquals(advancedIds, finalJournal.processExitIds)
        reopened.recordProcessExits(advancedWindow)
        assertEquals(afterAdvance, reopened.events.value.map { it.id })
        assertArrayEquals("Повтор сдвинутого окна сохраняет файл", advancedBytes, file.readBytes())
        assertEquals(0L, reopened.unreadableRecords)
    }
}
