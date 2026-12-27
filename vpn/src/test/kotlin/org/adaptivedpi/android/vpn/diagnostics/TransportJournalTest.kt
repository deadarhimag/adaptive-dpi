package org.adaptivedpi.android.vpn.diagnostics

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.adaptivedpi.android.engine.TransportCategory
import org.adaptivedpi.android.engine.TransportFailure
import org.adaptivedpi.android.engine.TransportFailureReporter
import org.adaptivedpi.android.engine.TransportOperation
import org.adaptivedpi.android.engine.TransportSite
import org.adaptivedpi.android.engine.TransportSubsystem
import org.adaptivedpi.android.vpn.VpnState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.io.IOException
import java.io.StringWriter
import java.io.Writer
import java.net.SocketException
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

class TransportJournalTest {
    @get:Rule val temporary = TemporaryFolder()
    private val site = TransportSite(TransportSubsystem.UDP, TransportOperation.RECEIVE)
    private val timeout = TransportFailure(site, TransportCategory.TIMEOUT)

    @Test
    fun independentStorageMeasurementsRecoverWithoutStaleValues() = runBlocking {
        val root = temporary.newFolder()
        val file = File(root, "part").apply { writeBytes(ByteArray(17)) }
        val missing = File(root, "missing")
        var listing: Array<File>? = null
        val dir = object : File(root.path) {
            override fun listFiles(): Array<File>? = listing
        }
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)
        try {
            val journal = TransportJournal(scope, batchMillis = 60_000) { TransportLogStore(dir) }
            suspend fun sample(files: Array<File>?, size: Long?, complete: Boolean, records: Int = 0) {
                listing = files
                journal.flush()
                val v = journal.state.value
                assertTrue(v.ready && v.indexComplete)
                assertEquals(records, v.storedRecords)
                assertEquals(size, v.bytes)
                assertEquals(complete, v.bytesComplete)
                assertEquals(!complete, v.storageError)
            }
            sample(null, null, false)
            sample(emptyArray(), 0L, true)
            sample(arrayOf(file), 17L, true)
            val old = journal.state.value
            sample(arrayOf(file, missing), 17L, false)
            sample(arrayOf(missing), null, false)
            sample(null, null, false)
            sample(arrayOf(file), 17L, true)
            assertTrue(old.bytesComplete && old.bytes == 17L)
            val emptyFile = File(root, "empty").apply { writeBytes(ByteArray(0)) }
            val zeroLengthFiles = arrayOf(emptyFile, missing)
            sample(zeroLengthFiles, 0L, false)
            // Повторяем то же перечисление после восстановления второго элемента.
            missing.writeBytes(ByteArray(0))
            sample(zeroLengthFiles, 0L, true)
            val mixed = TransportJournalView(bytes = 0L, storedRecords = 3,
                bytesComplete = true, indexComplete = true, ready = true)
            assertTrue(mixed.storageText().contains("На диске 0 байт, сохранено записей 3."))

            val first = File(root, "first").apply { writeBytes(ByteArray(10)) }
            val last = File(root, "last").apply { writeBytes(ByteArray(7)) }
            val unavailable = File(root, "unavailable")
            val session = TransportSessionDiagnostics(UUID.randomUUID(), journal).also(journal::useSession)
            repeat(2) { session.record(VpnState.EngineRunning, timeout.copy(result = it), it.toLong()) }
            // LM-17: сумма частичная, индекс по-прежнему полон.
            sample(arrayOf(first, unavailable, last), 17L, false, records = 2)
        } finally {
            scope.cancel()
        }
    }

    @Test
    fun failedIndexOpenKeepsSizeAndRecoversWithWarning() = runBlocking {
        val root = temporary.newFolder()
        val part = File(root, "part").apply { writeBytes(ByteArray(128)) }
        val empty = File(root, "empty").apply { writeBytes(ByteArray(0)) }
        var listing = arrayOf(part)
        val dir = object : File(root.path) {
            override fun listFiles(): Array<File> = listing
        }
        var fail = true
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)
        try {
            val journal = TransportJournal(scope, directoryProvider = { dir }) { path ->
                if (fail) throw IOException()
                TransportLogStore(checkNotNull(path))
            }
            val before = journal.state.value
            assertTrue(before.ready && before.storageError && before.bytesComplete)
            assertTrue(before.bytes == 128L && before.storedRecords == null && !before.indexComplete)
            // LM-19: измерен частичный ноль, индекс недоступен.
            listing = arrayOf(File(root, "missing"), empty)
            journal.flush()
            val partial = journal.state.value
            assertTrue(partial.ready && partial.storageError)
            assertEquals(0L, partial.bytes)
            assertFalse(partial.bytesComplete)
            assertEquals(null, partial.storedRecords)
            assertFalse(partial.indexComplete)

            listing = arrayOf(part)
            fail = false
            journal.flush()
            val after = journal.state.value
            assertTrue(after.storageError && after.bytesComplete && after.indexComplete)
            assertTrue(after.bytes == 128L && after.storedRecords == 0)
            assertTrue(before.storedRecords == null)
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
            assertTrue(empty.bytesComplete && empty.indexComplete && !empty.storageError)

            val session = TransportSessionDiagnostics(UUID.randomUUID(), journal).also(journal::useSession)
            session.record(VpnState.EngineRunning, timeout, 1)
            journal.flush()
            val before = journal.state.value
            assertEquals(1, before.storedRecords)
            assertTrue(before.bytesComplete && before.indexComplete && !before.storageError)
            assertTrue(checkNotNull(before.bytes) > 0)

            java.nio.file.Files.delete(File(directory, "transport-log-0").toPath())
            journal.flush()
            val missing = journal.state.value
            assertEquals(null, missing.bytes)
            assertFalse(missing.bytesComplete)
            assertFalse(missing.indexComplete)
            assertTrue(missing.storageError)
            assertTrue(before.bytesComplete && before.indexComplete)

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
            assertTrue(before.bytesComplete && before.indexComplete)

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
            val (last, first) = original.entries
            assertEquals(2, original.storedRecords)
            assertTrue(original.indexComplete && original.bytesComplete)

            val segment = File(directory, "transport-log-0")
            val data = segment.readBytes()
            assertEquals(3, data.count { it == '\n'.code.toByte() })
            assertEquals('\n'.code.toByte(), data.last())
            val prefixLength = data.copyOf(data.lastIndex).lastIndexOf('\n'.code.toByte()) + 1
            java.io.RandomAccessFile(segment, "rw").use { it.setLength(prefixLength.toLong()) }
            journal.flush()
            val measured = journal.state.value
            assertEquals(prefixLength.toLong(), measured.bytes)
            assertTrue(measured.bytesComplete && measured.indexComplete)
            assertEquals(2, measured.storedRecords)

            val output = StringWriter()
            journal.export(output)
            val lines = output.toString().lines()
            assertEquals(listOf(first.text()), lines.filter { it == first.text() || it == last.text() })
            assertEquals(1, lines.count { it == TRANSPORT_STORAGE_WARNING })

            journal.flush()
            val observed = journal.state.value
            assertFalse(observed.indexComplete)
            assertTrue(observed.storageError && observed.bytesComplete)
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
            assertTrue(before.indexComplete && before.bytesComplete)

            val segment = File(directory, "transport-log-0")
            assertTrue(segment.isFile && segment.length() > 0L)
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
    fun exportWarnsAfterSkippedLineAndRetainsIndexCount() = runBlocking {
        val dir = temporary.newFolder()
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)
        try {
            val journal = TransportJournal(scope, batchMillis = 60_000) { TransportLogStore(dir) }
            val session = TransportSessionDiagnostics(UUID.randomUUID(), journal).also(journal::useSession)
            repeat(3) { session.record(VpnState.EngineRunning, timeout.copy(result = it), it.toLong()) }
            journal.flush()
            val before = journal.state.value
            assertTrue(before.indexComplete && !before.storageError && before.storedRecords == 3)
            val segment = File(dir, "transport-log-0")
            val lines = segment.readLines().toMutableList()
            assertEquals(4, lines.size)
            lines[2] = "bad"
            segment.writeText(lines.joinToString("\n", postfix = "\n"))
            val out = StringWriter()
            journal.export(out)
            val result = out.toString().lines()
            assertEquals(1, result.count { it == TRANSPORT_STORAGE_WARNING })
            assertEquals(listOf(before.entries[2].text(), before.entries[0].text()),
                result.filter { line -> before.entries.any { it.text() == line } })
            assertTrue(result.any { it.contains("учтено записей — 3.") })
            journal.flush()
            assertTrue(journal.state.value.storageError && !journal.state.value.indexComplete)
            assertTrue(before.indexComplete)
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
