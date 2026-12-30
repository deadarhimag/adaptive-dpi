package org.adaptivedpi.android.vpn.diagnostics

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestCoroutineScheduler
import kotlinx.coroutines.withTimeout
import org.adaptivedpi.android.engine.TransportCategory
import org.adaptivedpi.android.engine.TransportCode
import org.adaptivedpi.android.engine.TransportFailure
import org.adaptivedpi.android.engine.TransportOperation
import org.adaptivedpi.android.engine.TransportSite
import org.adaptivedpi.android.engine.TransportSubsystem
import org.adaptivedpi.android.vpn.VpnState
import java.io.File
import java.time.Instant
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.TimeoutException

private const val BATCH_MS = 1_000L
private const val WATCHDOG_SECONDS = 5L
private val failure = TransportFailure(
    TransportSite(TransportSubsystem.TUN, TransportOperation.READ),
    TransportCategory.TUN_IO,
    TransportCode.TUN_READ,
)

private class ScheduledJournal(directory: File) {
    val clock = TestCoroutineScheduler()
    val owner = SupervisorJob()
    val journal = TransportJournal(CoroutineScope(owner + StandardTestDispatcher(clock)), BATCH_MS) {
        TransportLogStore(directory)
    }

    @OptIn(ExperimentalCoroutinesApi::class)
    fun advance(millis: Long) {
        clock.advanceTimeBy(millis)
        clock.runCurrent()
    }

    fun stop() {
        owner.cancel()
        clock.runCurrent()
        check(owner.isCompleted) { "WRITER_NOT_JOINED" }
    }
}

private fun row(session: TransportSessionDiagnostics, first: Long, last: Long, count: Long) =
    TransportLogEntry(session.id, Instant.ofEpochMilli(first), Instant.ofEpochMilli(last),
        VpnState.EngineRunning, failure, count)

private fun read(directory: File): Pair<List<TransportLogEntry>, TransportSessionSummary?> {
    val disk = TransportLogStore(directory)
    val rows = buildList { disk.forEachEntry { add(it) } }
    val summary = disk.readSummary()
    check(!disk.storageError) { "REOPEN_STORAGE_ERROR" }
    return rows to summary
}

@OptIn(ExperimentalCoroutinesApi::class)
private fun automatic(directory: File) {
    val fixture = ScheduledJournal(directory)
    try {
        val journal = fixture.journal
        val old = TransportSessionDiagnostics(UUID(0, 1), journal)
        val selected = TransportSessionDiagnostics(UUID(0, 2), journal)
        // До первого чтения канала все сигналы первой партии занимают один слот.
        journal.useSession(old)
        old.recordBatch(VpnState.EngineRunning, failure, 100, 101, 2)
        old.finish()
        journal.useSession(selected)

        fixture.clock.runCurrent()
        check(journal.state.value.ready && !journal.state.value.storageError)
        fixture.advance(BATCH_MS - 1)
        check(read(directory) == (emptyList<TransportLogEntry>() to null)) { "FIRST_BATCH_EARLY" }
        check(journal.state.value.storedRecords == 0)
        fixture.advance(1)
        val firstRows = listOf(row(old, 100, 101, 2))
        check(read(directory) == (firstRows to old.summary())) { "FIRST_BATCH_MISSING" }
        check(journal.state.value.session == selected.summary()) { "FIRST_SELECTED_REPLACED" }
        println("batch=1 t=${fixture.clock.currentTime} rows=1 summary=old:2 selected=current:0")

        // Теперь писатель снова ждёт wake. Вторую партию будят только сами записи.
        old.record(VpnState.EngineRunning, failure, 300)
        selected.recordBatch(VpnState.EngineRunning, failure, 400, 401, 3)
        selected.record(VpnState.EngineRunning, failure, 402)
        fixture.clock.runCurrent()
        fixture.advance(BATCH_MS - 1)
        val (rowsBeforeSecond, firstSummary) = read(directory)
        check(rowsBeforeSecond == firstRows && firstSummary?.total == 2L) { "SECOND_BATCH_EARLY" }
        check(journal.state.value.storedRecords == 1)
        fixture.advance(1)

        val allRows = firstRows + listOf(row(old, 300, 300, 1), row(selected, 400, 402, 4))
        val view = journal.state.value
        check(view.storedRecords == 3) { "SECOND_BATCH_MISSING" }
        check(read(directory) == (allRows to old.summary())) { "SECOND_DISK_OR_SESSION_MISMATCH" }
        check(view.entries == allRows.asReversed() && !view.storageError)
        val publishedSession = checkNotNull(view.session)
        check(publishedSession == selected.summary() && publishedSession.total == 4L && !publishedSession.finished)
        check(old.summary().finished && old.summary().total == 3L)
        check(old.summary().dropped == 0L && selected.summary().dropped == 0L)
        println("batch=2 t=${fixture.clock.currentTime} rows=3 summary=old:3 selected=current:4")
    } finally {
        fixture.stop()
    }
}

private fun blockedWriter(directory: File) = runBlocking {
    val owner = SupervisorJob()
    val entered = CountDownLatch(1)
    val release = CountDownLatch(1)
    val producer = Executors.newSingleThreadExecutor()
    try {
        val journal = TransportJournal(CoroutineScope(owner + Dispatchers.IO), batchMillis = 1) {
            // Инициализация вызывается из scope.launch под настоящим io Mutex.
            entered.countDown()
            release.await()
            TransportLogStore(directory)
        }
        check(entered.await(WATCHDOG_SECONDS, TimeUnit.SECONDS)) { "WRITER_GATE_NOT_ENTERED" }
        val session = TransportSessionDiagnostics(UUID(0, 3), journal)
        val result = producer.submit {
            session.recordBatch(VpnState.EngineRunning, failure, 500, 501, 2)
        }
        try {
            result.get(WATCHDOG_SECONDS, TimeUnit.SECONDS)
        } catch (_: TimeoutException) {
            error("PRODUCER_WAITED_FOR_WRITER")
        }
        check(release.count == 1L && !directory.exists() && !journal.state.value.ready)
        check(session.total == 2L && session.summary().dropped == 0L)
        println("producer=returned while writer=held and disk=absent")

        release.countDown()
        withTimeout(WATCHDOG_SECONDS * 1_000) { journal.state.first { it.storedRecords == 1 } }
        check(read(directory) == (listOf(row(session, 500, 501, 2)) to null))
        println("released writer: exact offered batch reopened from disk")
    } finally {
        release.countDown()
        withTimeout(WATCHDOG_SECONDS * 1_000) { owner.cancelAndJoin() }
        producer.shutdown()
        check(producer.awaitTermination(WATCHDOG_SECONDS, TimeUnit.SECONDS)) { "PRODUCER_NOT_JOINED" }
    }
}

private fun pendingSize(journal: TransportJournal): Int {
    // Только чтение в остановленной точке виртуального планировщика.
    val field = TransportJournal::class.java.getDeclaredField("pending")
    field.isAccessible = true
    return (field.get(journal) as Map<*, *>).size
}

private fun cancellation(directory: File) {
    val fixture = ScheduledJournal(directory)
    try {
        val journal = fixture.journal
        val old = TransportSessionDiagnostics(UUID(0, 4), journal)
        val selected = TransportSessionDiagnostics(UUID(0, 5), journal)
        old.record(VpnState.EngineRunning, failure, 600)
        old.finish()
        journal.useSession(selected)
        fixture.clock.runCurrent()
        fixture.advance(BATCH_MS)
        val committed = listOf(row(old, 600, 600, 1)) to old.summary()
        check(read(directory) == committed && pendingSize(journal) == 0)
        val published = journal.state.value
        check(published.session == selected.summary() && published.storedRecords == 1)

        selected.record(VpnState.EngineRunning, failure, 700)
        selected.finish()
        fixture.clock.runCurrent()
        fixture.advance(BATCH_MS - 1)
        check(pendingSize(journal) == 1 && read(directory) == committed) { "CANCEL_FIXTURE_PENDING" }
        check(selected.summary().finished && selected.total == 1L && selected.summary().dropped == 0L)

        fixture.stop()
        fixture.advance(BATCH_MS * 2)
        check(read(directory) == committed) { "CANCEL_WROTE_FINAL_BATCH" }
        check(journal.state.value == published && pendingSize(journal) == 1) { "CANCEL_CHANGED_PENDING_OR_VIEW" }
        check(selected.summary().dropped == 0L)
        println("scope=cancelled+joined pending=1 finished(memory)=true dropped=0 disk=old:1")
    } finally {
        fixture.stop()
    }
}

fun main(args: Array<String>) {
    require(args.size == 2)
    val (name, path) = args
    val directory = File(path)
    check(!directory.exists()) { "STORE_NOT_FRESH" }
    when (name) {
        "automatic" -> automatic(directory)
        "blocked-writer" -> blockedWriter(directory)
        "cancel-pending" -> cancellation(directory)
        else -> error("Unknown selector: $name")
    }
    println("PASS $name")
}
