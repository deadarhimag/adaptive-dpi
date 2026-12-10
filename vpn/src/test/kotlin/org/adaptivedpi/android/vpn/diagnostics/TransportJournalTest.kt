package org.adaptivedpi.android.vpn.diagnostics

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.asCoroutineDispatcher
import kotlinx.coroutines.async
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.withTimeout
import org.adaptivedpi.android.engine.TransportCategory
import org.adaptivedpi.android.engine.TransportCode
import org.adaptivedpi.android.engine.TransportFailure
import org.adaptivedpi.android.engine.TransportFailureReporter
import org.adaptivedpi.android.engine.TransportOperation
import org.adaptivedpi.android.engine.TransportSite
import org.adaptivedpi.android.engine.TransportSubsystem
import org.adaptivedpi.android.vpn.VpnState
import org.adaptivedpi.android.vpn.NativeTransportObserver
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.StringWriter
import java.io.Writer
import java.net.SocketException
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.locks.ReentrantLock
import kotlin.concurrent.withLock

class TransportJournalTest {
    @get:Rule val temporary = TemporaryFolder()
    private val site = TransportSite(TransportSubsystem.UDP, TransportOperation.RECEIVE)
    private val timeout = TransportFailure(site, TransportCategory.TIMEOUT)

    @Test
    fun tenThousandIdenticalFailuresRemainOneRecordAndFullCounters() = runBlocking {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        val directory = temporary.newFolder()
        try {
            val journal = TransportJournal(scope, batchMillis = 60_000) { TransportLogStore(directory) }
            val session = TransportSessionDiagnostics(UUID.randomUUID(), journal).also(journal::useSession)
            repeat(10_000) { session.record(VpnState.EngineRunning, timeout, it.toLong()) }
            session.record(VpnState.Stopping, TransportFailure(site, TransportCategory.CANCELLED), 10_001)
            session.record(VpnState.Stopping, TransportFailure(site, TransportCategory.CLEANUP), 10_002)
            session.record(VpnState.Stopping, TransportFailure(site, TransportCategory.UNKNOWN), 10_003)
            session.finish()
            journal.flush()
            val output = journal.state.value
            val summary = checkNotNull(output.session)
            assertEquals(10_003L, summary.total)
            assertEquals(10_001L, summary.expected)
            assertEquals(1L, summary.unexpected)
            assertEquals(1L, summary.unknown)
            assertEquals(9_999L, summary.merged)
            assertEquals(0L, summary.dropped)
            assertEquals(4, output.storedRecords)
            val row = output.entries.last()
            assertEquals(10_000, row.repeats.toInt())
            assertEquals(0, row.firstTime.toEpochMilli().toInt())
            assertEquals(9_999, row.lastTime.toEpochMilli().toInt())
            assertEquals(summary, TransportLogStore(directory).readSummary())
        } finally {
            scope.cancel()
        }
    }

    @Test
    fun flowSummaryIsSavedWithTheSessionSummaryAndOversizedTextIsCutAtACharacterBoundary() = runBlocking {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        val directory = temporary.newFolder()
        try {
            val journal = TransportJournal(scope, batchMillis = 60_000) { TransportLogStore(directory) }
            val session = TransportSessionDiagnostics(UUID.randomUUID(), journal).also(journal::useSession)
            session.record(VpnState.EngineRunning, timeout, 1)
            // Двухбайтные символы и табуляция: обрезка идёт по байтам и не рвёт символ, табуляция не ломает формат файла.
            session.recordFlowSummary("Телеметрия\tсеанса\n" + "я".repeat(5_000))
            session.finish()
            journal.flush()
            val stored = checkNotNull(TransportLogStore(directory).readSummary())
            val text = checkNotNull(stored.flowText)
            assertTrue(text.startsWith("Телеметрия сеанса\n"))
            assertTrue(text.toByteArray(Charsets.UTF_8).size <= 3_000)
            assertTrue(text.all { it != '\uFFFD' })
            assertTrue(stored.text().contains("Телеметрия сеанса"))
            assertEquals(1L, stored.total)
        } finally {
            scope.cancel()
        }
    }

    @Test
    fun nativeLossAndMergedDetailAreAlreadyInOperationTotals() = runBlocking {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        val directory = temporary.newFolder()
        try {
            val journal = TransportJournal(scope, batchMillis = 60_000) { TransportLogStore(directory) }
            val session = TransportSessionDiagnostics(UUID.randomUUID(), journal).also(journal::useSession)
            NativeTransportObserver(session).accept(longArrayOf(
                // Заголовок native: время, затем счётчики потерь по категориям.
                40, 0, 0, 2, 1, 0, 0,
                // Один сохранённый ключ TUN_READ / CANCELLED с тремя операциями.
                6, -1, 0, 3, VpnState.Stopping.ordinal.toLong(), 3, 10, 30,
            ))
            session.record(VpnState.EngineRunning, timeout, 11)
            session.record(VpnState.EngineRunning, TransportFailure(site, TransportCategory.UNKNOWN), 12)
            session.finish()
            journal.flush()

            val view = journal.state.value
            val summary = checkNotNull(view.session)
            assertEquals(8L, summary.total)
            assertEquals(5L, summary.expected)
            assertEquals(2L, summary.unexpected)
            assertEquals(1L, summary.unknown)
            assertEquals(mapOf(TransportDropSource.NATIVE to 3L), summary.dropsBySource)
            assertEquals(2L, summary.merged)
            assertEquals(5L, view.entries.sumOf { it.repeats })
            assertEquals(4L, summary.byCategory[TransportCategory.CANCELLED])
            assertEquals(summary, TransportLogStore(directory).readSummary())
        } finally {
            scope.cancel()
        }
    }

    @Test
    fun storageCanLoseOperationsAfterTheirDetailsWereMerged() = runBlocking {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        try {
            val journal = TransportJournal(scope, batchMillis = 60_000) {
                throw java.io.IOException("Недоступное хранилище испытания")
            }
            val session = TransportSessionDiagnostics(UUID.randomUUID(), journal).also(journal::useSession)
            session.recordBatch(VpnState.Stopping, timeout, 10, 13, 4)
            session.finish()
            journal.flush()

            val view = journal.state.value
            val summary = checkNotNull(view.session)
            assertEquals(4L, summary.total)
            assertEquals(3L, summary.merged)
            assertEquals(4L, summary.dropped)
            assertEquals(mapOf(TransportDropSource.STORAGE to 4L), summary.dropsBySource)
            assertTrue(view.entries.isEmpty())
            assertTrue(view.storageError)
        } finally {
            scope.cancel()
        }
    }

    @Test
    fun fullPendingWindowDropsDistinctRecordsButStillMergesAndCountsEveryOperation() = runBlocking {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        val directory = temporary.newFolder()
        try {
            val journal = TransportJournal(scope, batchMillis = 60_000) { TransportLogStore(directory) }
            val session = TransportSessionDiagnostics(UUID.randomUUID(), journal).also(journal::useSession)
            repeat(100) { index -> session.record(VpnState.EngineRunning, timeout.copy(result = index), index.toLong()) }
            repeat(3) { session.record(VpnState.EngineRunning, timeout.copy(result = 0), 200) }
            journal.flush()
            val summary = checkNotNull(journal.state.value.session)
            assertEquals(103L, summary.total)
            assertEquals(36L, summary.dropped)
            assertEquals(mapOf(TransportDropSource.LIMIT to 36L), summary.dropsBySource)
            assertEquals(3L, summary.merged)
            assertEquals(64, journal.state.value.storedRecords)
        } finally {
            scope.cancel()
        }
    }

    @Test
    fun busyJournalDropsCancellationDetailButKeepsItsAggregate() = runBlocking {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        val holder = Executors.newSingleThreadExecutor()
        val release = CountDownLatch(1)
        try {
            val directory = temporary.newFolder()
            val journal = TransportJournal(scope, batchMillis = 60_000) { TransportLogStore(directory) }
            val session = TransportSessionDiagnostics(UUID.randomUUID(), journal).also(journal::useSession)
            journal.flush()
            val failure = TransportFailure(site, TransportCategory.CANCELLED, TransportCode.FLOW_CANCELLED)
            val entered = CountDownLatch(1)
            // Synchronize with the real admission lock without adding production callbacks.
            val lock = journal.javaClass.getDeclaredField("pendingLock").apply { isAccessible = true }
                .get(journal) as ReentrantLock
            val held = holder.submit {
                lock.withLock {
                    entered.countDown()
                    check(release.await(5, TimeUnit.SECONDS))
                }
            }
            assertTrue(entered.await(3, TimeUnit.SECONDS))
            session.record(VpnState.Stopping, failure, 1)
            release.countDown()
            held.get(3, TimeUnit.SECONDS)
            session.finish()
            journal.flush()
            val lost = checkNotNull(journal.state.value.session)
            assertTrue(lost.finished)
            assertEquals(1L, lost.total)
            assertEquals(1L, lost.expected)
            assertEquals(mapOf(TransportDropSource.BUSY to 1L), lost.dropsBySource)
            assertTrue(journal.state.value.entries.isEmpty())

            val control = TransportSessionDiagnostics(UUID.randomUUID(), journal).also(journal::useSession)
            control.record(VpnState.Stopping, failure, 2)
            control.finish()
            journal.flush()
            assertEquals(failure, journal.state.value.entries.single().failure)
            assertEquals(0L, journal.state.value.session?.dropped)
        } finally {
            release.countDown()
            holder.shutdownNow()
            scope.cancel()
        }
    }

    @Test
    fun finishedSessionCanBePublishedBeforeItsCancellationDetail() = runBlocking {
        val executor = Executors.newSingleThreadExecutor()
        val dispatcher = executor.asCoroutineDispatcher()
        val scope = CoroutineScope(SupervisorJob() + dispatcher)
        val release = CountDownLatch(1)
        try {
            val entered = CountDownLatch(1)
            val directory = temporary.newFolder()
            val journal = TransportJournal(scope, batchMillis = 60_000) {
                entered.countDown()
                check(release.await(5, TimeUnit.SECONDS))
                TransportLogStore(directory)
            }
            assertTrue(entered.await(3, TimeUnit.SECONDS))
            val session = TransportSessionDiagnostics(UUID.randomUUID(), journal).also(journal::useSession)
            val failure = TransportFailure(site, TransportCategory.CANCELLED, TransportCode.SESSION_CANCELLED)
            session.record(VpnState.Stopping, failure, 1)
            session.finish()
            release.countDown()
            val early = withTimeout(3_000) { journal.state.first { it.ready && it.session?.finished == true } }
            assertEquals(1L, early.session?.total)
            assertEquals(0L, early.session?.dropped)
            assertTrue(early.entries.isEmpty())
            journal.flush()
            assertEquals(failure, journal.state.value.entries.single().failure)
        } finally {
            release.countDown()
            scope.cancel()
            dispatcher.close()
        }
    }

    @Test
    fun unavailableStorageDropsDetailButKeepsCancellationAndTimeoutSeparate() = runBlocking {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        try {
            val journal = TransportJournal(scope, batchMillis = 60_000) { throw java.io.IOException() }
            val session = TransportSessionDiagnostics(UUID.randomUUID(), journal).also(journal::useSession)
            journal.flush()
            session.record(VpnState.EngineRunning, timeout, 1)
            session.record(VpnState.Stopping, TransportFailure(site, TransportCategory.CANCELLED,
                TransportCode.FLOW_CANCELLED), 2)
            session.finish()
            journal.flush()
            val view = journal.state.value
            val summary = checkNotNull(view.session)
            assertTrue(view.storageError)
            assertTrue(summary.finished)
            assertEquals(mapOf(TransportCategory.TIMEOUT to 1L, TransportCategory.CANCELLED to 1L), summary.byCategory)
            assertEquals(mapOf(TransportDropSource.STORAGE to 2L), summary.dropsBySource)
            assertTrue(view.entries.isEmpty())
        } finally {
            scope.cancel()
        }
    }

    @Test
    fun slowExportDoesNotBlockProducersOrSessionStopAndContainsConsistentRecordsWithoutSecrets() = runBlocking {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        val directory = temporary.newFolder()
        val entered = CountDownLatch(1)
        val release = CountDownLatch(1)
        val output = StringWriter()
        val writer = object : Writer() {
            override fun write(buffer: CharArray, offset: Int, length: Int) {
                entered.countDown()
                check(release.await(5, TimeUnit.SECONDS))
                output.write(buffer, offset, length)
            }
            override fun flush() = Unit
            override fun close() = Unit
        }
        val producer = Executors.newFixedThreadPool(4)
        try {
            val journal = TransportJournal(scope, batchMillis = 60_000) { TransportLogStore(directory) }
            val session = TransportSessionDiagnostics(UUID.randomUUID(), journal).also(journal::useSession)
            val privateData = "https://secret.test:4567/secret?token=secret Cookie=secret payload=secret"
            TransportFailureReporter(sink = { session.record(VpnState.EngineRunning, it, 1) })
                .recordError(site, SocketException(privateData))
            val export = async(Dispatchers.IO) { journal.export(writer) }
            try {
                assertTrue(entered.await(3, TimeUnit.SECONDS))
                val jobs = List(4) {
                    producer.submit { repeat(2_500) { session.record(VpnState.Stopping, timeout, 2) } }
                }
                jobs.forEach { it.get(3, TimeUnit.SECONDS) }
                session.finish()
                withTimeout(3_000) { journal.flush() }
                assertEquals(10_001L, TransportLogStore(directory).readSummary()?.total)
                assertEquals(2, journal.state.value.storedRecords)
                assertFalse(export.isCompleted)
            } finally {
                release.countDown()
            }
            export.await()
            assertTrue(output.toString().contains("Всего отказов операций 1."))
            assertFalse(output.toString().contains("secret"))
            assertFalse(directory.listFiles().orEmpty().any { it.readText().contains("secret") })
            journal.flush()
            assertEquals(10_001L, TransportLogStore(directory).readSummary()?.total)
            assertEquals(2, journal.state.value.storedRecords)
        } finally {
            producer.shutdownNow()
            scope.cancel()
        }
    }
}
