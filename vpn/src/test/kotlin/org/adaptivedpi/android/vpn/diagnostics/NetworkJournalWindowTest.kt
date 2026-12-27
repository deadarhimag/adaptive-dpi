package org.adaptivedpi.android.vpn.diagnostics

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import org.adaptivedpi.android.engine.TransportCategory
import org.adaptivedpi.android.engine.TransportCode
import org.adaptivedpi.android.engine.TransportDirection
import org.adaptivedpi.android.engine.TransportDisposition
import org.adaptivedpi.android.engine.TransportFailure
import org.adaptivedpi.android.engine.TransportOperation
import org.adaptivedpi.android.engine.TransportProtocol
import org.adaptivedpi.android.engine.TransportSite
import org.adaptivedpi.android.engine.TransportSubsystem
import org.adaptivedpi.android.vpn.VpnState
import org.adaptivedpi.android.vpn.reporter
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.io.IOException
import java.util.UUID

/** Только сохранённые эффекты в двух журналах. Доставка работы и состояние службы требуют отдельных доказательств. */
class NetworkJournalWindowTest {
    @get:Rule val files = TemporaryFolder()
    private val stop = TransportSite(TransportSubsystem.LIFECYCLE, TransportOperation.STOP)
    private val lost = TransportFailure(stop, TransportCategory.UNREACHABLE, TransportCode.NETWORK_LOST)
    private val changed = TransportFailure(stop, TransportCategory.CANCELLED, TransportCode.NETWORK_CHANGED)

    @Test
    fun existingNetworkRecordsAndUnrelatedAppendsAreNotNewNetworkEffects() = observe {
        val before = snapshot()
        append(VpnEventType.TransportTraffic, b.id)
        val delta = checkNotNull(changes(before))
        assertTrue(delta.noNetworkChanges)
        assertFalse(delta.confirms(b.id, VpnEventType.TransportNetworkLost))
    }

    @Test
    fun bothVpnReasonsCountEvenWithoutAnOwnerOrOutsideTheTwoSessions() = observe {
        for (owner in listOf(null, a.id, b.id, UUID(0, 3))) {
            for (reason in listOf(VpnEventType.TransportNetworkLost, VpnEventType.TransportNetworkChanged)) {
                val before = snapshot()
                append(reason, owner)
                val delta = checkNotNull(changes(before))
                assertFalse(delta.noNetworkChanges)
                assertEquals(owner, delta.vpn.single().sessionId)
                assertFalse(delta.confirms(b.id, reason))
            }
        }
    }

    @Test
    fun completedAStillWritesAndMergedOccurrencesAreCountedWithBSelected() = observe {
        val before = snapshot()
        repeat(2) { a.reporter().record(lost) }
        val delta = checkNotNull(changes(before))
        assertEquals(b.id, journal.state.value.session?.sessionId)
        assertEquals(a.id, delta.transport.single().sessionId)
        assertEquals(2L, delta.transport.single().repeats)
        assertFalse(delta.noNetworkChanges)
    }

    @Test
    fun currentOwnerRequiresOneMatchingExpectedStopInEachJournal() = observe {
        for ((event, failure) in listOf(
            VpnEventType.TransportNetworkLost to lost, VpnEventType.TransportNetworkChanged to changed,
        )) {
            val before = snapshot()
            b.reporter().record(failure)
            append(event, b.id)
            val delta = checkNotNull(changes(before))
            assertFalse(delta.noNetworkChanges)
            assertTrue(delta.confirms(b.id, event))
            assertFalse(delta.confirms(a.id, event))
            assertEquals(0L, b.problems)
        }
    }

    @Test
    fun extraOrMismatchedEffectsCannotConfirmTheControl() = observe {
        suspend fun reject(write: () -> Unit) {
            val before = snapshot()
            write()
            val delta = checkNotNull(changes(before))
            assertFalse(delta.noNetworkChanges)
            assertFalse(delta.confirms(b.id, VpnEventType.TransportNetworkLost))
        }
        reject { b.reporter().record(lost) }
        reject {
            a.reporter().record(lost)
            append(VpnEventType.TransportNetworkLost, b.id)
        }
        reject {
            b.reporter().record(lost)
            append(VpnEventType.TransportNetworkLost, null)
        }
        reject {
            b.reporter().record(changed)
            append(VpnEventType.TransportNetworkLost, b.id)
        }
        reject {
            b.reporter().record(lost.copy(site = stop.copy(operation = TransportOperation.RUN)))
            append(VpnEventType.TransportNetworkLost, b.id)
        }
        reject {
            repeat(2) { b.reporter().record(lost) }
            append(VpnEventType.TransportNetworkLost, b.id)
        }
        reject {
            b.reporter().record(lost)
            append(VpnEventType.TransportNetworkLost, b.id)
            append(VpnEventType.TransportNetworkChanged, null)
        }
    }

    @Test
    fun positiveControlRejectsIncompatibleRowsAndCompletedOwner() = observe {
        val accepted = mutableListOf<String>()
        suspend fun probe(
            field: String,
            session: TransportSessionDiagnostics = b,
            failure: TransportFailure = lost,
            transportState: VpnState = VpnState.EngineRunning,
            vpnState: VpnState = VpnState.EngineRunning,
            code: DiagnosticCode? = null,
        ) {
            val before = snapshot()
            session.record(transportState, failure)
            append(VpnEventType.TransportNetworkLost, session.id, vpnState, code)
            val delta = checkNotNull(changes(before))
            assertEquals(failure, delta.transport.single().failure)
            assertEquals(transportState, delta.transport.single().vpnState)
            assertEquals(vpnState, delta.vpn.single().state)
            assertEquals(code, delta.vpn.single().code)
            if (delta.confirms(session.id, VpnEventType.TransportNetworkLost)) accepted.add(field)
        }

        probe("transport.state", transportState = VpnState.Stopping)
        probe("vpn.state", vpnState = VpnState.Stopping)
        probe("vpn.code", code = DiagnosticCode.VpnCleanupFailed)
        probe("protocol", failure = lost.copy(site = stop.copy(protocol = TransportProtocol.TCP)))
        probe("direction", failure = lost.copy(site = stop.copy(direction = TransportDirection.INBOUND)))
        probe("errno", failure = lost.copy(errno = 101))
        probe("result", failure = lost.copy(result = -1))
        probe("completed A", session = a)
        assertEquals(emptyList<String>(), accepted)
    }

    @Test
    fun acceptedButUndrainedVpnAppendIsUnknown() = observe {
        val before = snapshot()
        writerJob.cancel()
        append(VpnEventType.TransportNetworkLost, null)
        assertNull(changes(before))
    }

    @Test
    fun lostOrIncompleteEvidenceIsUnknown() {
        observe {
            val before = snapshot()
            a.recordDropped(TransportCategory.UNREACHABLE, 1, 1)
            assertNull(changes(before))
        }
        observe(vpnLimit = 2) {
            val before = snapshot()
            append(VpnEventType.TransportNetworkChanged, null)
            assertNull(changes(before))
        }
        observe(visibleLimit = 1) {
            val before = snapshot()
            b.reporter().record(changed)
            assertNull(changes(before))
        }
        observe {
            val before = snapshot()
            vpnFile.appendText("invalid\n")
            assertNull(changes(before))
        }
        observe {
            val before = snapshot()
            directory.listFiles()!!.single { it.name.startsWith("transport-log-") }.appendText("invalid\n")
            assertNull(changes(before))
        }
    }

    private fun observe(
        vpnLimit: Int = 128,
        visibleLimit: Int = TransportJournal.VISIBLE_LIMIT,
        test: suspend Journals.() -> Unit,
    ) = runBlocking {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)
        try {
            Journals(scope, vpnLimit, visibleLimit).test()
        } finally {
            scope.cancel()
        }
    }

    // Исключительные писатели чистой фикстуры. Учитываем все поданные UUID VPN.
    // Транспорт выгружаем вручную после синхронных производителей, без ожидания по таймеру.
    private inner class Journals(scope: CoroutineScope, vpnLimit: Int, visibleLimit: Int) {
        val vpnFile = File(files.newFolder(), "vpn")
        private val store = VpnEventStore(vpnFile, maxEntries = vpnLimit)
        val writerJob = SupervisorJob(scope.coroutineContext[kotlinx.coroutines.Job])
        private val writer = VpnEventWriter(store, CoroutineScope(scope.coroutineContext + writerJob))
        private val submitted = mutableListOf<UUID>()
        val directory = files.newFolder()
        private val disk = TransportLogStore(directory, visibleLimit = visibleLimit)
        val journal = TransportJournal(scope, batchMillis = Long.MAX_VALUE, directoryProvider = { directory }) { disk }
        val a = TransportSessionDiagnostics(UUID(0, 1), journal)
        val b = TransportSessionDiagnostics(UUID(0, 2), journal)

        init {
            journal.useSession(a)
            a.stateChanged(VpnState.EngineRunning)
            a.reporter().record(lost)
            append(VpnEventType.TransportNetworkLost, a.id)
            a.finish()
            journal.useSession(b)
            b.stateChanged(VpnState.EngineRunning)
            append(VpnEventType.TransportStarted, b.id)
        }

        fun append(
            type: VpnEventType,
            owner: UUID?,
            state: VpnState = VpnState.EngineRunning,
            code: DiagnosticCode? = null,
        ) {
            val event = VpnJournalEvent.create(type, owner, code = code, state = state)
            submitted.add(event.id)
            check(writer.record(event))
        }

        suspend fun snapshot() = checkNotNull(read()) { "Исходные журналы неполны" }

        // null означает UNKNOWN. Одна сводка B не показывает ни потери A, ни вытеснение старых строк.
        private suspend fun read(): Rows? {
            journal.flush()
            val history = writer.state.value
            val view = journal.state.value
            if (!history.loaded || history.storageError || history.droppedCritical != 0L ||
                history.droppedInformational != 0L || history.unreadableRecords != 0L ||
                history.entries.map { it.id } != submitted.asReversed()) return null
            if (!view.ready || view.storageError || view.cleared || view.restoredSummary ||
                !view.indexComplete || !view.bytesComplete || view.storedRecords != view.entries.size) return null
            val vpn = store.readStored()
            if (vpn.unreadable != 0 || vpn.entries != history.entries) return null
            val rows = buildList<TransportLogEntry> { disk.forEachEntry { add(it) } }
            val old = a.summary()
            val active = b.summary()
            if (!old.finished || active.finished || view.session != active || disk.readSummary() != old ||
                disk.storageError || !disk.indexComplete || rows.asReversed() != view.entries) return null
            for (summary in listOf(old, active)) {
                val own = rows.filter { it.sessionId == summary.sessionId }
                if (summary.dropped != 0L || summary.total != own.sumOf { it.repeats } ||
                    summary.merged != summary.total - own.size) return null
            }
            return Rows(vpn.entries.asReversed(), rows)
        }

        suspend fun changes(before: Rows): Rows? {
            val after = try { read() } catch (_: IOException) { null } catch (_: IllegalStateException) { null }
            if (after == null || after.vpn.take(before.vpn.size) != before.vpn ||
                after.transport.take(before.transport.size) != before.transport) return null
            return Rows(
                after.vpn.drop(before.vpn.size).filter {
                    it.type == VpnEventType.TransportNetworkLost || it.type == VpnEventType.TransportNetworkChanged
                },
                after.transport.drop(before.transport.size).filter {
                    it.failure.code == TransportCode.NETWORK_LOST || it.failure.code == TransportCode.NETWORK_CHANGED
                },
            )
        }

        // read() уже сверил выбранную сводку с B. Две согласованные строки A не подтверждают B.
        fun Rows.confirms(owner: UUID, reason: VpnEventType): Boolean {
            val event = vpn.singleOrNull() ?: return false
            val row = transport.singleOrNull() ?: return false
            val expected = when (reason) {
                VpnEventType.TransportNetworkLost -> lost
                VpnEventType.TransportNetworkChanged -> changed
                else -> return false
            }
            return owner == b.id && event.sessionId == owner && row.sessionId == owner &&
                event.type == reason && event.code == null && event.state == VpnState.EngineRunning &&
                row.vpnState == VpnState.EngineRunning && row.repeats == 1L &&
                row.failure.category.disposition == TransportDisposition.EXPECTED && row.failure == expected
        }
    }

    private class Rows(val vpn: List<VpnJournalEvent>, val transport: List<TransportLogEntry>) {
        val noNetworkChanges get() = vpn.isEmpty() && transport.isEmpty()
    }
}
