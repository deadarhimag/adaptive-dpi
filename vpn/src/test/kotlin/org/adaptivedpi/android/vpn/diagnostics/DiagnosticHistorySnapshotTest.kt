package org.adaptivedpi.android.vpn.diagnostics

import kotlinx.coroutines.flow.MutableStateFlow
import org.adaptivedpi.android.vpn.VpnState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

class DiagnosticHistorySnapshotTest {
    @get:Rule val folder = TemporaryFolder()
    private val vpn = VpnSnapshot(VpnState.Idle)

    @Test
    fun capturedUnavailableSnapshotStaysUnknownAfterSuccessfulWrite() {
        val path = File(folder.root, "journal")
        assertTrue(path.mkdir())
        val center = center(DiagnosticJournal(folder.root))
        val before = center.history.value
        assertTrue(before.loaded && before.storageError)
        assertTrue(before.entries.isEmpty())
        assertTrue(path.delete())
        val event = center.record(DiagnosticCode.ConsentFailed, vpn)
        val after = center.history.value

        assertEquals(listOf(event.id), after.entries.map { it.id })
        assertFalse(after.incomplete)
        assertTrue(errorSection(before).contains("Число записей неизвестно."))
        assertFalse(errorSection(before).contains("Записей нет."))
        assertTrue(errorSection(after).contains(event.id.toString()))
        assertFalse(errorSection(after).contains("Записей нет."))

        // Если потребитель смешает старый список и новый статус, оракул увидит ложный ноль.
        val mixed = after.copy(entries = before.entries)
        assertTrue(errorSection(mixed).contains("Записей нет."))
        println("MIXED_GENERATION_CONTROL_DETECTED")
    }

    @Test
    fun loadingSnapshotRemainsUntilRecoveryIsResolved() {
        val seed = DiagnosticJournal(folder.root)
        center(seed).markActive(vpn)
        val channel = MutableStateFlow(DiagnosticHistorySnapshot())
        val gate = ClockGate()
        val executor = Executors.newSingleThreadExecutor()
        try {
            // Первый вызов — ограничение прочитанной истории, второй — метка восстановленного слота.
            gate.pauseOn(2)
            val initialization = executor.submit<DiagnosticCenter> {
                DiagnosticCenter(DiagnosticJournal(folder.root, monotonicMillis = gate::tick),
                    "0.1.0", 34, "14", channel) { false }
            }
            gate.await()
            val loading = channel.value
            assertFalse(loading.loaded)
            assertTrue(loading.incomplete)
            assertFalse(loading.storageError)
            assertTrue(errorSection(loading).contains("Число записей неизвестно."))
            gate.release()
            val active = initialization.get(5, TimeUnit.SECONDS)
            assertEquals(1, active.recovered.size)
            val recovered = channel.value
            assertTrue(recovered.loaded)
            assertFalse(recovered.incomplete)
            assertEquals(listOf(DiagnosticCode.VpnInterrupted), recovered.entries.map { it.code })
            assertFalse(loading.loaded)
            assertTrue(loading.entries.isEmpty())
        } finally {
            gate.release()
            executor.shutdownNow()
        }
    }

    @Test
    fun blockedWriteKeepsPreviousPublicationUntilOutcomeIsKnown() {
        val gate = ClockGate()
        val center = center(DiagnosticJournal(folder.root, monotonicMillis = gate::tick))
        val before = center.history.value
        assertTrue(before.loaded && !before.incomplete && before.entries.isEmpty())
        assertTrue(errorSection(before).contains("Записей нет."))

        val obstacle = File(folder.root, "journal.tmp")
        assertTrue(obstacle.mkdir())
        val marker = File(obstacle, "marker").apply { writeText("test") }
        val executor = Executors.newSingleThreadExecutor()
        try {
            // Метка события, ограничение списка, затем ограничение внутри записи самого журнала.
            gate.pauseOn(3)
            val write = executor.submit<DiagnosticEvent> { center.record(DiagnosticCode.ConsentFailed, vpn) }
            gate.await()
            assertSame(before, center.history.value)
            gate.release()
            val event = write.get(5, TimeUnit.SECONDS)
            val failed = center.history.value
            assertTrue(failed.loaded && failed.incomplete && failed.storageError)
            assertEquals(listOf(event.id), failed.entries.map { it.id })
            assertTrue(errorSection(failed).contains("Хранилище журнала ошибок недоступно"))
            assertTrue(errorSection(failed).contains(event.id.toString()))
            assertTrue(marker.delete())
            assertTrue(obstacle.delete())
            val next = center.record(DiagnosticCode.ConsentFailed, vpn)
            val saved = center.history.value
            assertFalse(saved.incomplete)
            assertEquals(setOf(event.id, next.id), saved.entries.map { it.id }.toSet())
            assertEquals(setOf(event.id, next.id), DiagnosticJournal(folder.root).read().map { it.id }.toSet())
            assertTrue(failed.storageError)
            assertEquals(listOf(event.id), failed.entries.map { it.id })
        } finally {
            gate.release()
            executor.shutdownNow()
        }
    }

    @Test
    fun partialHistoryPublishesUsableEntriesAndLossTogether() {
        val stored = center(DiagnosticJournal(folder.root)).record(DiagnosticCode.ConsentFailed, vpn)
        File(folder.root, "journal").appendText("unsupported record\n")
        val state = center(DiagnosticJournal(folder.root)).history.value
        assertTrue(state.loaded && state.incomplete)
        assertFalse(state.storageError)
        assertEquals(1L, state.unreadableRecords)
        assertEquals(listOf(stored.id), state.entries.map { it.id })
        assertTrue(errorSection(state).contains(stored.id.toString()))
        assertTrue(errorSection(state).contains("Нечитаемые записи журнала ошибок и слотов восстановления: 1."))
    }

    @Test
    fun markActivePublishesLossFromTheReplacedSlotImmediately() {
        val journal = DiagnosticJournal(folder.root)
        val center = center(journal)
        val before = center.history.value
        assertTrue(before.loaded && !before.incomplete && before.entries.isEmpty())
        assertTrue(errorSection(before).contains("Записей нет."))

        val slot = File(folder.root, "active-vpn")
        slot.writeText("unsupported record\n")
        center.markActive(vpn)

        assertEquals(1L, journal.unreadableRecords)
        assertEquals("loss\t1", slot.useLines { it.first() })
        val after = center.history.value
        val report = errorSection(after)
        val falseEmpty = report.contains("Записей нет.")
        println("ACTIVE_SLOT_CONTROL disk=${journal.unreadableRecords} published=${after.unreadableRecords} " +
            "incomplete=${after.incomplete} falseEmpty=$falseEmpty")

        assertEquals("published active-slot loss", 1L, after.unreadableRecords)
        assertTrue(after.loaded && after.incomplete && after.entries.isEmpty())
        assertFalse(after.storageError)
        assertTrue(report.contains("Число записей неизвестно."))
        assertFalse(falseEmpty)
        assertEquals(0L, before.unreadableRecords)
        assertFalse(before.incomplete)
        assertTrue(errorSection(before).contains("Записей нет."))
    }

    private fun center(journal: DiagnosticJournal) = DiagnosticCenter(journal, "0.1.0", 34, "14") { false }

    private fun errorSection(snapshot: DiagnosticHistorySnapshot) = combinedDiagnosticReport(
        null, null, 34, null, VpnState.Idle, VpnEventHistoryState(loaded = true), snapshot,
    ).substringAfter("Журнал ошибок")

    private class ClockGate {
        private val remaining = AtomicInteger()
        private val entered = CountDownLatch(1)
        private val released = CountDownLatch(1)
        fun pauseOn(call: Int) { remaining.set(call) }
        fun await() { assertTrue(entered.await(5, TimeUnit.SECONDS)) }
        fun release() { released.countDown() }
        fun tick(): Long {
            if (remaining.decrementAndGet() == 0) {
                entered.countDown()
                check(released.await(5, TimeUnit.SECONDS))
            }
            return 100
        }
    }
}
