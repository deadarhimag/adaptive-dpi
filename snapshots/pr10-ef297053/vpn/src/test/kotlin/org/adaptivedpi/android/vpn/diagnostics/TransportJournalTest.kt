package org.adaptivedpi.android.vpn.diagnostics

import org.adaptivedpi.android.vpn.VpnTestEvidence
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
import java.io.File
import java.io.StringWriter
import java.io.Writer
import java.net.SocketException
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.locks.ReentrantLock
import kotlin.concurrent.withLock

class TransportJournalTest {
    @get:Rule(order = Int.MIN_VALUE)
    internal val evidence = VpnTestEvidence()

    @get:Rule val temporary = TemporaryFolder()
    private val site = TransportSite(TransportSubsystem.UDP, TransportOperation.RECEIVE)
    private val timeout = TransportFailure(site, TransportCategory.TIMEOUT)


    @Test
    fun appendAfterRemovalBeforeMeasurementRetainsNewRecord() = runBlocking {
        exerciseRemovalBeforeMeasurement(append = true)
    }

    @Test
    fun directExportAfterRemovalIncludesWarning() = runBlocking {
        exerciseRemovalBeforeMeasurement(append = false)
    }

    private suspend fun exerciseRemovalBeforeMeasurement(append: Boolean) {
        val directory = temporary.newFolder()
        val export = File(temporary.newFolder(), "transport-export")
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)
        try {
            val journal = TransportJournal(scope, batchMillis = 60_000, exportFile = { export }) {
                TransportLogStore(directory)
            }
            val session = TransportSessionDiagnostics(UUID.randomUUID(), journal).also(journal::useSession)
            session.record(VpnState.EngineRunning, timeout.copy(result = 1), 1000)
            journal.flush()
            val old = journal.state.value.entries.single()
            assertTrue(journal.state.value.indexComplete)
            java.nio.file.Files.delete(File(directory, "transport-log-0").toPath())

            val expected = if (append) {
                session.record(VpnState.EngineRunning, timeout.copy(result = 2), 2000)
                journal.flush()
                journal.state.value.entries.single().text()
            } else null
            val output = StringWriter()
            journal.export(output)
            val lines = output.toString().lines()
            assertEquals(1, lines.count { it == TRANSPORT_STORAGE_WARNING })
            assertFalse(old.text() in lines)
            if (expected != null) assertEquals(1, lines.count { it == expected })
            assertFalse(journal.state.value.indexComplete)
        } finally {
            scope.cancel()
        }
    }

    @Test
    fun missingIndexedSegmentIsNotPublishedAsMeasuredZero() = runBlocking {
        val directory = temporary.newFolder()
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)
        try {
            val journal = TransportJournal(scope, batchMillis = 60_000) { TransportLogStore(directory) }
            journal.flush()
            val empty = journal.state.value
            assertEquals(0L, empty.bytes)
            evidence.assertObserved(
                "empty-journal-completeness",
                mapOf("bytesComplete" to true, "indexComplete" to true, "storageError" to false),
                mapOf("bytesComplete" to empty.bytesComplete, "indexComplete" to empty.indexComplete,
                    "storageError" to empty.storageError),
            )

            val session = TransportSessionDiagnostics(UUID.randomUUID(), journal).also(journal::useSession)
            session.record(VpnState.EngineRunning, timeout, 1)
            journal.flush()
            val before = journal.state.value
            assertEquals(1, before.storedRecords)
            evidence.assertObserved(
                "indexed-journal-completeness",
                mapOf("bytesComplete" to true, "indexComplete" to true, "storageError" to false),
                mapOf("bytesComplete" to before.bytesComplete, "indexComplete" to before.indexComplete,
                    "storageError" to before.storageError),
            )
            assertTrue(checkNotNull(before.bytes) > 0)

            java.nio.file.Files.delete(File(directory, "transport-log-0").toPath())
            journal.flush()
            val missing = journal.state.value
            assertEquals(null, missing.bytes)
            assertFalse(missing.bytesComplete)
            assertFalse(missing.indexComplete)
            assertTrue(missing.storageError)
            evidence.assertObserved(
                "pre-removal-snapshot-completeness", mapOf("bytesComplete" to true, "indexComplete" to true),
                mapOf("bytesComplete" to before.bytesComplete, "indexComplete" to before.indexComplete),
            )

            File(directory, "empty").createNewFile()
            journal.flush()
            val partial = journal.state.value
            assertEquals(0L, partial.bytes)
            assertFalse(partial.bytesComplete)
            assertFalse(partial.indexComplete)
        } finally {
            scope.cancel()
        }
    }

    @Test
    fun appendAfterConfirmedSegmentLossExportsNewRecordWithoutRestoringIndexCompleteness() = runBlocking {
        val directory = temporary.newFolder()
        val export = File(temporary.newFolder(), "transport-export")
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)
        try {
            val journal = TransportJournal(scope, batchMillis = 60_000, exportFile = { export }) {
                TransportLogStore(directory)
            }
            val session = TransportSessionDiagnostics(UUID.randomUUID(), journal).also(journal::useSession)
            session.record(VpnState.EngineRunning, timeout.copy(result = 1), 1000)
            journal.flush()
            val before = journal.state.value
            val old = before.entries.single()
            evidence.assertObserved(
                "pre-append-snapshot-completeness", mapOf("bytesComplete" to true, "indexComplete" to true),
                mapOf("bytesComplete" to before.bytesComplete, "indexComplete" to before.indexComplete),
            )

            java.nio.file.Files.delete(File(directory, "transport-log-0").toPath())
            journal.flush()
            val missing = journal.state.value
            assertFalse(missing.indexComplete)
            assertFalse(missing.bytesComplete)
            assertEquals(null, missing.bytes)

            session.record(VpnState.EngineRunning, timeout.copy(result = 2), 2000)
            journal.flush()
            val appended = journal.state.value
            assertFalse(appended.indexComplete)
            val new = appended.entries.single { it.firstTime.toEpochMilli() == 2000L }
            val output = StringWriter()
            journal.export(output)
            val lines = output.toString().lines()
            assertEquals(listOf(new.text()), lines.filter { it == old.text() || it == new.text() })
            assertEquals(1, lines.count { it == TRANSPORT_STORAGE_WARNING })

            val after = journal.state.value
            assertFalse(after.indexComplete)
            assertTrue(after.storageError)
            assertTrue(after.bytesComplete)
            assertTrue(checkNotNull(after.bytes) > 0)
            assertEquals(1, after.storedRecords)
        } finally {
            scope.cancel()
        }
    }

    @Test
    fun exportDetectsMissingWholeRecordAtEndOfIndexedSegment() = runBlocking {
        val directory = temporary.newFolder()
        val export = File(temporary.newFolder(), "transport-export")
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)
        try {
            val journal = TransportJournal(scope, batchMillis = 60_000, exportFile = { export }) {
                TransportLogStore(directory)
            }
            val session = TransportSessionDiagnostics(UUID.randomUUID(), journal).also(journal::useSession)
            session.record(VpnState.EngineRunning, timeout.copy(result = 1), 1000)
            session.record(VpnState.EngineRunning, timeout.copy(result = 2), 2000)
            journal.flush()
            val original = journal.state.value
            evidence.assertObserved(
                "read-two-indexed-entries", mapOf("enoughEntries" to true),
                mapOf("enoughEntries" to (original.entries.size >= 2)),
            ) { mapOf("entries" to original.entries.size) }
            val (last, first) = original.entries
            assertEquals(2, original.storedRecords)
            evidence.assertObserved(
                "original-export-index-completeness", mapOf("indexComplete" to true, "bytesComplete" to true),
                mapOf("indexComplete" to original.indexComplete, "bytesComplete" to original.bytesComplete),
            )

            val segment = File(directory, "transport-log-0")
            val data = segment.readBytes()
            assertEquals(3, data.count { it == '\n'.code.toByte() })
            assertEquals('\n'.code.toByte(), data.last())
            val prefixLength = data.copyOf(data.lastIndex).lastIndexOf('\n'.code.toByte()) + 1
            java.io.RandomAccessFile(segment, "rw").use { it.setLength(prefixLength.toLong()) }
            journal.flush()
            val measured = journal.state.value
            assertEquals(prefixLength.toLong(), measured.bytes)
            evidence.assertObserved(
                "truncated-export-measurement", mapOf("bytesComplete" to true, "indexComplete" to true),
                mapOf("bytesComplete" to measured.bytesComplete, "indexComplete" to measured.indexComplete),
            )
            assertEquals(2, measured.storedRecords)

            val output = StringWriter()
            journal.export(output)
            val lines = output.toString().lines()
            assertEquals(listOf(first.text()), lines.filter { it == first.text() || it == last.text() })
            assertEquals(1, lines.count { it == TRANSPORT_STORAGE_WARNING })

            journal.flush()
            val observed = journal.state.value
            assertFalse(observed.indexComplete)
            evidence.assertObserved(
                "export-publishes-index-loss-with-measured-bytes", mapOf("storageError" to true, "bytesComplete" to true),
                mapOf("storageError" to observed.storageError, "bytesComplete" to observed.bytesComplete),
            )
            assertEquals(prefixLength.toLong(), observed.bytes)
            assertEquals(2, observed.storedRecords)
        } finally {
            scope.cancel()
        }
    }

    @Test
    fun exportKeepsFirstRecordAppendedAfterActiveSegmentWasEmptied() = runBlocking {
        val directory = temporary.newFolder()
        val export = File(temporary.newFolder(), "transport-export")
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)
        try {
            val journal = TransportJournal(scope, batchMillis = 60_000, exportFile = { export }) {
                TransportLogStore(directory)
            }
            val session = TransportSessionDiagnostics(UUID.randomUUID(), journal).also(journal::useSession)
            session.record(VpnState.EngineRunning, timeout.copy(result = 1), 1000)
            journal.flush()
            val before = journal.state.value
            val old = before.entries.single()
            assertEquals(1, before.storedRecords)
            evidence.assertObserved(
                "pre-truncation-snapshot-completeness", mapOf("indexComplete" to true, "bytesComplete" to true),
                mapOf("indexComplete" to before.indexComplete, "bytesComplete" to before.bytesComplete),
            )

            val segment = File(directory, "transport-log-0")
            val isFile = segment.isFile
            evidence.assertObserved(
                "locate-nonempty-active-segment", mapOf("isFile" to true, "hasBytes" to true),
                mapOf("isFile" to isFile, "hasBytes" to (if (isFile) segment.length() > 0L else null)),
            )
            java.io.RandomAccessFile(segment, "rw").use { it.setLength(0) }
            assertTrue(segment.isFile)
            assertEquals(0L, segment.length())

            session.record(VpnState.EngineRunning, timeout.copy(result = 2), 2000)
            journal.flush()
            val appended = journal.state.value
            val new = appended.entries.single { it.firstTime.toEpochMilli() == 2000L }
            val output = StringWriter()
            journal.export(output)
            val lines = output.toString().lines()
            assertEquals(listOf(new.text()), lines.filter { it == old.text() || it == new.text() })
            assertEquals(1, lines.count { it == TRANSPORT_STORAGE_WARNING })
            assertFalse(appended.indexComplete)
            assertTrue(appended.bytesComplete)
            assertEquals(1, appended.storedRecords)
        } finally {
            scope.cancel()
        }
    }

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
                // Заголовок native: поколение, время, затем счётчики потерь по категориям.
                0, 40, 0, 0, 2, 1, 0, 0,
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
                    check(evidence.awaitLatch("release-pending-lock", release, 5))
                }
            }
            assertTrue("holder must acquire the pending lock", evidence.awaitLatch("acquire-pending-lock", entered, 3))
            session.record(VpnState.Stopping, failure, 1)
            release.countDown()
            evidence.awaitFuture("join-pending-lock-holder", held, 3)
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
                check(evidence.awaitLatch("release-store-factory", release, 5))
                TransportLogStore(directory)
            }
            assertTrue("writer must enter the store factory", evidence.awaitLatch("enter-store-factory", entered, 3))
            val session = TransportSessionDiagnostics(UUID.randomUUID(), journal).also(journal::useSession)
            val failure = TransportFailure(site, TransportCategory.CANCELLED, TransportCode.SESSION_CANCELLED)
            session.record(VpnState.Stopping, failure, 1)
            session.finish()
            release.countDown()
            val early = evidence.watch(
                "publish-finished-session", mapOf("ready" to true, "finished" to true), 3_000,
                {
                    val view = journal.state.value
                    mapOf("ready" to view.ready, "finished" to view.session?.finished, "storageError" to view.storageError)
                },
            ) {
                withTimeout(3_000) { journal.state.first { it.ready && it.session?.finished == true } }
            }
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
                check(evidence.awaitLatch("release-export-writer", release, 5))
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
                assertTrue("export must reach Writer", evidence.awaitLatch("enter-export-writer", entered, 3))
                val jobs = List(4) {
                    producer.submit { repeat(2_500) { session.record(VpnState.Stopping, timeout, 2) } }
                }
                jobs.forEachIndexed { index, job -> evidence.awaitFuture("join-producer-${index + 1}", job, 3) }
                session.finish()
                evidence.watch(
                    "flush-during-export", mapOf("actionReturned" to true), 3_000,
                    { mapOf("exportCompleted" to export.isCompleted) },
                ) { withTimeout(3_000) { journal.flush() } }
                assertEquals(10_001L, TransportLogStore(directory).readSummary()?.total)
                assertEquals(2, journal.state.value.storedRecords)
                val checkExport = evidence.begin("keep-export-blocked", mapOf("exportCompleted" to false))
                val completed = export.isCompleted
                val observed = mapOf("exportCompleted" to completed)
                if (completed) checkExport.failed(observed) else checkExport.passed(observed)
                assertFalse(completed)
            } finally {
                release.countDown()
            }
            evidence.watch(
                "complete-export-after-release", mapOf("exportCompleted" to true),
                observed = { mapOf("exportCompleted" to export.isCompleted) },
            ) { export.await() }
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
