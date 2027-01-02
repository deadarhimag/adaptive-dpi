package org.adaptivedpi.android.vpn.diagnostics

import org.adaptivedpi.android.vpn.VpnTestEvidence
import android.app.ApplicationExitInfo
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.adaptivedpi.android.engine.TransportCategory
import org.adaptivedpi.android.engine.TransportCode
import org.adaptivedpi.android.engine.TransportFailure
import org.adaptivedpi.android.engine.TransportOperation
import org.adaptivedpi.android.engine.TransportSite
import org.adaptivedpi.android.engine.TransportSubsystem
import org.adaptivedpi.android.engine.flow.FlowKind
import org.adaptivedpi.android.engine.flow.FlowRecord
import org.adaptivedpi.android.engine.flow.FlowStage
import org.adaptivedpi.android.engine.flow.UdpRecord
import org.adaptivedpi.android.vpn.NativeTransportObserver
import org.adaptivedpi.android.vpn.VpnState
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.io.IOException
import java.io.StringWriter
import java.time.Instant
import java.util.UUID
import java.util.concurrent.CountDownLatch
import kotlin.coroutines.CoroutineContext

class LogClearTest {
    @get:Rule(order = Int.MIN_VALUE)
    internal val evidence = VpnTestEvidence()

    @get:Rule val folder = TemporaryFolder()
    private val idle = VpnSnapshot(VpnState.Idle)

    @Test fun clearsRecoverySlotsAndSuppressesSystemReplayAcrossRestart() {
        val directory = folder.newFolder("diagnostics")
        val sentinel = folder.newFile("settings").apply { writeText("keep") }
        var now = 100L
        fun journal() = DiagnosticJournal(directory, clock = { now })
        fun center() = DiagnosticCenter(journal(), "1", 36, "16", notify = { true })
        val before = center()
        val old = before.record(DiagnosticCode.SaveFailed, idle)
        val oldExit = ProcessExitRecord(1, 80, ApplicationExitInfo.REASON_ANR, "test")
        val unimported = oldExit.copy(pid = 2)
        val skewed = oldExit.copy(pid = 3, timestampMillis = 200)
        val oldSystemRecords = listOf(oldExit, unimported, skewed) +
            (10..35).map { oldExit.copy(pid = it) }
        before.recordProcessExits(listOf(oldExit))
        before.captureCrash(idle, IllegalStateException())
        before.markActive(VpnSnapshot(VpnState.EngineRunning))
        File(directory, "last-crash.tmp").writeText("old temporary record")
        assertTrue(before.clearLogs(null) { oldSystemRecords })
        assertTrue(before.clearLogs(null) { oldSystemRecords })
        assertFalse(File(directory, "last-crash.tmp").exists())
        assertEquals("keep", sentinel.readText())
        val laterCrash = UUID.randomUUID()
        before.captureCrash(idle, IllegalStateException(), laterCrash)
        assertEquals(laterCrash, journal().readCrash()?.id)
        val active = UUID.randomUUID() to VpnSnapshot(VpnState.EngineRunning)
        now = 55 // Повторная очистка после перевода часов сохраняет точную границу источника.
        assertTrue(before.clearLogs(active) { oldSystemRecords })
        assertEquals(active.first, journal().readActive()?.id)
        before.clearActive(active.first)

        now = 60
        val restarted = center()
        assertTrue(restarted.recovered.isEmpty())
        assertTrue(restarted.errorReport.entries.isEmpty())
        val late = oldExit.copy(pid = 4, timestampMillis = 59)
        restarted.recordProcessExits(oldSystemRecords + late)
        assertEquals(listOf(ExitReasonReader.idOf(late)), restarted.events.value.map { it.id })
        val report = combinedDiagnosticReport("1", "16", 36, "test", VpnState.Idle,
            VpnEventHistoryState(), restarted.events.value)
        assertFalse(report.contains(old.id.toString()))
        assertTrue(report.contains(ExitReasonReader.idOf(late).toString()))
        restarted.captureCrash(idle, IllegalStateException())
        assertTrue(center().recovered.any { it.first.code == DiagnosticCode.AppCrash })
    }

    @Test fun retriesKeepFailuresVisibleAndDoNotTouchUnexpectedDirectories() {
        val directory = folder.newFolder("diagnostics")
        val center = DiagnosticCenter(DiagnosticJournal(directory), "1", 36, "16", notify = { true })
        center.record(DiagnosticCode.SaveFailed, idle)
        val blocked = File(directory, "last-crash.tmp").apply { mkdir() }
        val protected = File(blocked, "keep.txt").apply { writeText("keep") }
        evidence.repeatCases("verify-blocked-history-clear-retry", 2) {
            assertFalse(center.clearLogs(null) { emptyList() })
        }
        assertTrue(center.events.value.isEmpty())
        assertEquals("keep", protected.readText())
        assertTrue(protected.delete())
        assertTrue(blocked.delete())
        assertTrue(center.clearLogs(null) { emptyList() })
    }

    @Test fun clearsRecoveryReadFailureFromPublishedHistory() {
        val directory = folder.newFolder("diagnostics")
        val snapshots = mutableListOf<DiagnosticErrorReportSnapshot>()
        val center = DiagnosticCenter(
            DiagnosticJournal(directory), "1", 36, "16",
            onErrorHistoryChanged = { snapshots.add(it) },
            notify = { true },
        )
        val unreadableMarker = File(directory, "active-vpn").apply { assertTrue(mkdir()) }
        center.clearActive(UUID.randomUUID())
        assertTrue(snapshots.last().recoveryReadFailed)
        assertTrue(unreadableMarker.delete())

        assertTrue(center.clearLogs(null) { emptyList() })
        assertEquals(DiagnosticErrorReportSnapshot(historyRead = true), snapshots.last())
        assertEquals(center.errorReport, snapshots.last())
    }

    @Test fun nativeBatchAndTransportSummaryBeforeClearStayOutOfLaterExports() = runBlocking {
        val directory = folder.newFolder("transport")
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        val entered = CountDownLatch(1)
        val proceed = CountDownLatch(1)
        var epoch = 0L
        fun make() = TransportJournal(scope, batchMillis = 60_000, resetNative = {
            evidence.perform("reset-native-counters") {
                entered.countDown()
                check(evidence.awaitLatch("release-native-reset", proceed, 5))
                ++epoch
            }
        }) { TransportLogStore(directory, segmentBytes = 4096) }
        try {
            val journal = make()
            val session = TransportSessionDiagnostics(UUID.randomUUID(), journal)
            journal.useSession(session)
            val site = TransportSite(TransportSubsystem.TUN, TransportOperation.READ)
            val failure = TransportFailure(site, TransportCategory.TUN_IO, TransportCode.TUN_READ)
            for (index in 1..60) {
                session.record(VpnState.EngineRunning, failure, 111)
                journal.flush()
            }
            assertTrue(directory.listFiles()!!.count { it.name.startsWith("transport-log-") } > 1)
            session.recordFlowSummary("old synthetic telemetry")
            session.record(VpnState.EngineRunning, failure, 111) // Буфер ещё не записан на диск.
            val oldBatch = longArrayOf(0, 111, 0, 0, 2, 0, 0, 0, 6, -1, 5, 2, VpnState.EngineRunning.ordinal.toLong(), 9, 111, 111)
            val clearing = async(Dispatchers.IO) { journal.clear() }
            assertTrue("native reset must start", evidence.awaitLatch("enter-native-reset", entered, 5))
            val lateDelivery = async(Dispatchers.IO) { NativeTransportObserver(session).accept(oldBatch) }
            proceed.countDown()
            val clear = evidence.begin("await-transport-clear", mapOf("cleared" to true, "storageError" to false))
            val cleared = clearing.await()
            val observed = mapOf("cleared" to cleared, "storageError" to journal.state.value.storageError)
            if (cleared) clear.passed(observed) else clear.failed(observed)
            assertTrue("transport journal clear must succeed", cleared)
            evidence.watch(
                "receive-old-native-batch", mapOf("completed" to true),
                observed = { mapOf("completed" to lateDelivery.isCompleted) },
            ) { lateDelivery.await() }
            assertTrue(journal.state.value.entries.isEmpty())
            assertEquals(0L, journal.state.value.session?.total)
            val newBatch = oldBatch.clone().apply { this[0] = epoch; this[1] = 222; this[14] = 222; this[15] = 222 }
            NativeTransportObserver(session).accept(newBatch)
            session.finishFlowSummary(null)
            session.finish()
            val report = StringWriter().also { journal.export(it) }.toString()
            assertFalse(report.contains("old synthetic telemetry"))
            assertFalse(report.contains(Instant.ofEpochMilli(111).toString()))
            assertTrue(report.contains(Instant.ofEpochMilli(222).toString()))
            assertEquals(11L, journal.state.value.session?.total)
            val restarted = make()
            val view = evidence.watch(
                "reopen-cleared-journal", mapOf("ready" to true), 5_000,
                { mapOf("ready" to restarted.state.value.ready, "storageError" to restarted.state.value.storageError) },
            ) { withTimeout(5_000) { restarted.state.first { it.ready } } }
            assertEquals(listOf(Instant.ofEpochMilli(222)), view.entries.map { it.firstTime })
            assertEquals(11L, view.session?.total)
            assertTrue(journal.clear())
            assertTrue(journal.clear())
            assertFalse(StringWriter().also { journal.export(it) }.toString().contains(Instant.ofEpochMilli(222).toString()))
        } finally {
            proceed.countDown()
            scope.cancel()
        }
    }

    @Test fun clearDistinguishesNativeResetFromExportCleanupFailure() = runBlocking {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        try {
            for (fault in ClearFault.entries) {
                val directory = folder.newFolder()
                var resetCalls = 0
                var exportCleanupCalls = 0
                val journal = TransportJournal(scope, batchMillis = 60_000, resetNative = {
                    resetCalls++
                    evidence.perform("reset-native-counters", expectedFailure = fault == ClearFault.NATIVE) {
                        if (fault == ClearFault.NATIVE) throw IOException("synthetic native reset failure")
                        1L
                    }
                }, deleteExportFile = {
                    exportCleanupCalls++
                    evidence.perform("remove-export-snapshot", expectedFailure = fault == ClearFault.EXPORT) {
                        if (fault == ClearFault.EXPORT) throw IOException("synthetic export cleanup failure")
                    }
                }) { TransportLogStore(directory) }
                journal.useSession(TransportSessionDiagnostics(UUID.randomUUID(), journal))
                journal.flush()
                assertFalse(journal.state.value.storageError)
                val expected = mapOf(
                    "cleared" to (fault == ClearFault.NONE), "storageError" to (fault != ClearFault.NONE),
                    "resetCalls" to 1, "exportCleanupCalls" to 1,
                )
                val control = evidence.begin("compare-clear-result", expected)
                val cleared = journal.clear()
                val actual = mapOf(
                    "cleared" to cleared, "storageError" to journal.state.value.storageError,
                    "resetCalls" to resetCalls, "exportCleanupCalls" to exportCleanupCalls,
                )
                if (expected == actual) control.passed(actual) else control.failed(actual)
                assertEquals(fault == ClearFault.NONE, cleared)
                assertEquals(fault != ClearFault.NONE, journal.state.value.storageError)
                assertEquals("native reset callback calls", 1, resetCalls)
                assertEquals("export cleanup callback calls", 1, exportCleanupCalls)
            }
        } finally {
            scope.cancel()
        }
    }

    private enum class ClearFault { NATIVE, EXPORT, NONE }

    @Test fun transportClearRetriesAnUnremovedOwnedSlotWithoutTouchingOtherFiles() {
        val directory = folder.newFolder("transport")
        val store = TransportLogStore(directory)
        val blocked = File(directory, "transport-log-2").apply { mkdir() }
        val protected = File(blocked, "keep.txt").apply { writeText("keep") }
        val unrelated = File(directory, "other.txt").apply { writeText("other") }
        evidence.repeatCases("verify-blocked-transport-clear-retry", 2) { assertFalse(store.clear()) }
        assertTrue(store.storageError)
        assertEquals("keep", protected.readText())
        assertEquals("other", unrelated.readText())
        assertTrue(protected.delete())
        assertTrue(blocked.delete())
        assertTrue(store.clear())
        assertFalse(store.storageError)
        assertEquals("other", unrelated.readText())
    }

    @Test fun activeSessionIgnoresWholeConnectionCountersFromBeforeClear() = runBlocking {
        val directory = folder.newFolder("flow")
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        try {
            val journal = TransportJournal(scope, batchMillis = 60_000) {
                TransportLogStore(directory)
            }
            val session = TransportSessionDiagnostics(UUID.randomUUID(), journal)
            journal.useSession(session)
            session.stateChanged(VpnState.EngineRunning)
            val observations = session.flowObserver
            val oldEpoch = observations.epoch
            val tcp = FlowRecord(0, 443, FlowKind.TLS, null, FlowStage.EXCHANGED, null, 2, null,
                40, 70, false, 97_000)
            val udp = UdpRecord(443, 9, 0)
            assertTrue(journal.clear())
            // Соединения заканчиваются после очистки. Их счётчики получены до неё.
            observations.onOutcome(tcp, oldEpoch)
            observations.onUdp(udp, oldEpoch)
            observations.onActive(19, oldEpoch)
            session.finishFlowSummary(null)
            val empty = StringWriter().also { journal.export(it) }.toString()
            assertTrue(empty.contains("TCP-соединений 0"))
            assertTrue(empty.contains("UDP: ассоциаций 0, датаграмм исходящих 0"))
            assertTrue(empty.contains("Пик одновременных TCP-соединений: 0"))
            assertFalse(empty.contains("97000"))
            assertEquals(VpnState.EngineRunning, session.state)
            assertFalse(session.summary().finished)

            val epoch = observations.epoch
            observations.onOutcome(tcp.copy(receiveBytesPerSecond = 4_000), epoch)
            observations.onUdp(udp.copy(outDatagrams = 2, inDatagrams = 1), epoch)
            observations.onActive(2, epoch)
            observations.onActive(19, oldEpoch)
            session.finishFlowSummary(null)
            val updated = StringWriter().also { journal.export(it) }.toString()
            assertTrue(updated.contains("TCP-соединений 1"))
            assertTrue(updated.contains("UDP: ассоциаций 1, датаграмм исходящих 2, входящих 1"))
            assertTrue(updated.contains("Пик одновременных TCP-соединений: 2"))
            assertFalse(updated.contains("97000"))
            assertEquals(session.id, journal.state.value.session?.sessionId)
        } finally {
            scope.cancel()
        }
    }

    @Test fun fullVpnQueueSeparatesLossesOnBothSidesOfTheClearCommand() = runBlocking {
        val tasks = ArrayDeque<Runnable>()
        val dispatcher = object : CoroutineDispatcher() {
            override fun dispatch(context: CoroutineContext, block: Runnable) { tasks.addLast(block) }
        }
        fun runWriter() { while (tasks.isNotEmpty()) tasks.removeFirst().run() }
        val scope = CoroutineScope(SupervisorJob() + dispatcher)
        try {
            val file = File(folder.root, "events")
            val writer = VpnEventWriter(VpnEventStore(file), scope)
            val ordinary = VpnJournalEvent.create(VpnEventType.Started)
            val critical = VpnJournalEvent.create(VpnEventType.StartError)
            repeat(256) { assertTrue(writer.record(ordinary)) }
            repeat(32) { assertTrue(writer.record(critical)) }
            repeat(2) { assertFalse(writer.record(ordinary)) }
            repeat(3) { assertFalse(writer.record(critical)) }
            val clearing = async(start = CoroutineStart.UNDISPATCHED) { writer.clear(resetDrops = true) }
            assertFalse(clearing.isCompleted)
            assertFalse(writer.record(ordinary))
            assertFalse(writer.record(critical))
            runWriter()
            evidence.watch(
                "drain-queue-and-clear-drops", mapOf("completed" to true),
                observed = { mapOf("completed" to clearing.isCompleted, "queuedTasks" to tasks.size) },
            ) { assertTrue(clearing.await()) }
            assertTrue(writer.state.value.entries.isEmpty())
            assertEquals(1L, writer.state.value.droppedInformational)
            assertEquals(1L, writer.state.value.droppedCritical)
            val next = VpnJournalEvent.create(VpnEventType.Stopped)
            assertTrue(writer.record(next))
            runWriter()
            assertEquals(listOf(next), VpnEventStore(file).read())
            val selective = async(start = CoroutineStart.UNDISPATCHED) { writer.clear() }
            runWriter()
            evidence.watch(
                "drain-queue-and-keep-drops", mapOf("completed" to true),
                observed = { mapOf("completed" to selective.isCompleted, "queuedTasks" to tasks.size) },
            ) { assertTrue(selective.await()) }
            assertTrue(VpnEventStore(file).read().isEmpty())
            assertEquals(1L, writer.state.value.droppedInformational)
            assertEquals(1L, writer.state.value.droppedCritical)
        } finally {
            scope.cancel()
            runWriter()
        }
    }
}
