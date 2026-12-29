package org.adaptivedpi.android.vpn.diagnostics

import android.content.Context
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.adaptivedpi.android.engine.TransportCategory
import org.adaptivedpi.android.engine.TransportDisposition
import org.adaptivedpi.android.engine.TransportFailure
import org.adaptivedpi.android.engine.TransportCode
import org.adaptivedpi.android.engine.flow.EpochUdpObserver
import org.adaptivedpi.android.engine.flow.FlowObservationGeneration
import org.adaptivedpi.android.engine.flow.FlowOutcomeRecorder
import org.adaptivedpi.android.engine.flow.FlowRecord
import org.adaptivedpi.android.engine.flow.UdpRecord
import org.adaptivedpi.android.vpn.HevBridge
import org.adaptivedpi.android.vpn.VpnState
import java.io.File
import org.adaptivedpi.android.vpn.VpnDiagnosticCoverage
import org.adaptivedpi.android.vpn.VpnBaselineFailureAccounting
import org.adaptivedpi.android.vpn.VpnBaselineFailures
import java.io.Writer
import java.time.Instant
import java.util.UUID
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.atomic.AtomicLongArray
import java.util.concurrent.atomic.AtomicReference
import java.util.concurrent.locks.ReentrantLock
import kotlin.concurrent.withLock as withThreadLock

object TransportDiagnostics {
    private val current = MutableStateFlow(TransportJournalView())
    val state = current.asStateFlow()
    @Volatile private var journal: TransportJournal? = null

    @Synchronized
    fun install(context: Context) {
        if (journal != null) return
        val application = context.applicationContext
        journal = TransportJournal(
            CoroutineScope(SupervisorJob() + Dispatchers.IO), current = current,
            exportFile = { File(application.cacheDir, "transport-journal-export.tmp") },
            deleteExportFile = { deleteDiagnosticFile(File(application.cacheDir, "transport-journal-export.tmp")) },
            directoryProvider = { File(checkNotNull(application.noBackupFilesDir), "transport-diagnostics") },
            resetNative = { HevBridge.clearFaults() },
        ) { directory -> TransportLogStore(checkNotNull(directory)) }
    }

    internal fun newSession(id: UUID): TransportSessionDiagnostics =
        TransportSessionDiagnostics(id, journal).also { journal?.useSession(it) }

    suspend fun export(writer: Writer) = withContext(Dispatchers.IO) {
        checkNotNull(journal) { "Хранилище журнала транспорта недоступно" }.export(writer)
    }

    suspend fun clearLogs(): Boolean = withContext(Dispatchers.IO) { journal?.clear() ?: false }
}

internal class TransportSessionDiagnostics(val id: UUID, private val journal: TransportJournal?) {
    private val countsLock = Any()
    private val counts = AtomicLongArray(TransportCategory.entries.size)
    private val operations = AtomicLong()
    // Неожиданные и неизвестные отказы: штатные тайм-ауты и отмены в предупреждение о проблеме не идут.
    private val problemOperations = AtomicLong()
    private val merged = AtomicLong()
    private val dropped = AtomicLongArray(TransportDropSource.entries.size)
    private val last = AtomicLong(Long.MIN_VALUE)
    private val finished = AtomicBoolean()
    private val flowText = AtomicReference<String?>()
    private var flowRecorder = FlowOutcomeRecorder()
    private var version = 0L
    private val initialCoverageVersion = journal?.version
    private val baseline = VpnBaselineFailureAccounting(id, initialCoverageVersion)

    fun baselineFailures(): VpnBaselineFailures = synchronized(countsLock) {
        baseline.snapshot(operations.get(), journal?.version ?: version)
    }

    fun invalidateBaseline(version: Long) = synchronized(countsLock) {
        baseline.invalidate(version)
    }

    fun coverage(): VpnDiagnosticCoverage? = synchronized(countsLock) {
        val initial = initialCoverageVersion ?: return@synchronized null
        refresh()
        VpnDiagnosticCoverage(
            sinceSessionStart = initial == version,
            native = dropped.get(TransportDropSource.NATIVE.ordinal),
            busy = dropped.get(TransportDropSource.BUSY.ordinal),
            limit = dropped.get(TransportDropSource.LIMIT.ordinal),
            storage = dropped.get(TransportDropSource.STORAGE.ordinal),
        )
    }
    private val vpnState = AtomicReference(VpnState.Starting)
    val total get() = operations.get()
    val problems get() = synchronized(countsLock) {
        refresh()
        problemOperations.get()
    }
    val state get() = vpnState.get()

    fun stateChanged(state: VpnState) { vpnState.set(state) }

    fun record(state: VpnState, failure: TransportFailure, millis: Long = System.currentTimeMillis()) {
        recordBatch(state, failure, millis, millis, 1)
    }

    fun recordBatch(state: VpnState, failure: TransportFailure, first: Long, end: Long, count: Long, nativeEpoch: Long? = null) {
        synchronized(countsLock) {
            if (nativeEpoch != null && journal != null && nativeEpoch != journal.nativeEpoch) return
            refresh()
            incrementCounts(failure.category, end, count)
            baseline.record(failure, count, version)
            journal?.let {
                merge(count - 1)
                it.offer(this, state, failure, first, end, count, version)
            }
        }
    }

    fun recordDropped(category: TransportCategory, end: Long, count: Long, nativeEpoch: Long? = null) = synchronized(countsLock) {
        if (nativeEpoch != null && journal != null && nativeEpoch != journal.nativeEpoch) return@synchronized
        refresh()
        incrementCounts(category, end, count)
        baseline.recordNativeLoss(category, count, version)
        drop(TransportDropSource.NATIVE, count)
        journal?.requestFlush()
    }

    fun acceptNative(block: () -> Unit) {
        if (journal == null) block() else synchronized(journal.nativeLock, block)
    }

    private fun incrementCounts(category: TransportCategory, end: Long, count: Long) {
        counts.addAndGet(category.ordinal, count)
        operations.addAndGet(count)
        if (category.disposition != TransportDisposition.EXPECTED) problemOperations.addAndGet(count)
        last.accumulateAndGet(end, ::maxOf)
    }

    // Сброс касается агрегатов журнала. Транспорт сохраняет счётчик операций за весь сеанс.
    private fun refresh() {
        val current = journal?.version ?: return
        if (version == current) return
        version = current
        for (i in TransportCategory.entries.indices) counts.set(i, 0)
        for (i in TransportDropSource.entries.indices) dropped.set(i, 0)
        merged.set(0)
        problemOperations.set(0)
        last.set(Long.MIN_VALUE)
        flowText.set(null)
        flowRecorder = FlowOutcomeRecorder()
    }

    val flowObserver: EpochUdpObserver = object : EpochUdpObserver {
        override val generation get() = journal?.flowGeneration
        override fun onOutcome(outcome: FlowRecord) = onOutcome(outcome, epoch)
        override fun onUdp(association: UdpRecord) = onUdp(association, epoch)
        override fun onOutcome(outcome: FlowRecord, epoch: Long) = observe(epoch) { onOutcome(outcome) }
        override fun onUdp(association: UdpRecord, epoch: Long) = observe(epoch) { onUdp(association) }
        override fun onInternalRefusal(code: TransportCode) = observe { onInternalRefusal(code) }
        override fun onActive(active: Int) = onActive(active, epoch)
        override fun onActive(active: Int, epoch: Long) = observe(epoch) { onActive(active) }
    }

    private inline fun observe(epoch: Long? = null, block: FlowOutcomeRecorder.() -> Unit) = synchronized(countsLock) {
        refresh()
        if (epoch == null || epoch == version) flowRecorder.block()
    }

    fun finishFlowSummary(limit: Int?) = observe { recordFlowSummary(snapshot().text(limit)) }

    /** Агрегаты телеметрии сеанса: попадают в итоговую сводку, которую записывает [finish]. Табуляция разделяет поля файла. */
    fun recordFlowSummary(text: String) {
        flowText.set(text.replace('\t', ' ').takeUtf8(MAX_FLOW_BYTES))
    }

    fun merge(count: Long) { if (count > 0) merged.addAndGet(count) }
    fun drop(source: TransportDropSource, count: Long) { dropped.addAndGet(source.ordinal, count) }

    fun finish() {
        if (finished.compareAndSet(false, true)) {
            synchronized(countsLock) { baseline.finish() }
            journal?.completed(this)
        }
    }

    fun summary(): TransportSessionSummary = synchronized(countsLock) {
        refresh()
        val dropsBySource = buildMap {
            for (source in TransportDropSource.entries) {
                val count = dropped.get(source.ordinal)
                if (count > 0) put(source, count)
            }
        }
        TransportSessionSummary(
            id,
            buildMap {
                for (category in TransportCategory.entries) {
                    val count = counts.get(category.ordinal)
                    if (count > 0) put(category, count)
                }
            },
            merged.get(), dropsBySource.values.sum(), last.get().takeUnless { it == Long.MIN_VALUE }?.let(Instant::ofEpochMilli),
            finished.get(), dropsBySource, flowText.get(),
        )
    }

    // Целые символы: обрезка не разрывает многобайтную последовательность UTF-8.
    private fun String.takeUtf8(limit: Int): String {
        var bytes = 0
        var end = 0
        while (end < length) {
            val codePoint = codePointAt(end)
            val size = when {
                codePoint < 0x80 -> 1
                codePoint < 0x800 -> 2
                codePoint < 0x10000 -> 3
                else -> 4
            }
            if (bytes + size > limit) break
            bytes += size
            end += Character.charCount(codePoint)
        }
        return substring(0, end)
    }

    private companion object {
        // Файл сводки не больше MAX_LINE_BYTES (4096): остальные поля с категориями и источниками занимают меньше 1 КБ.
        const val MAX_FLOW_BYTES = 3_000
    }
}

/** Один писатель. Производители только агрегируют в ограниченных слотах и будят писателя. */
internal class TransportJournal(
    scope: CoroutineScope,
    private val batchMillis: Long = 1_000,
    private val current: MutableStateFlow<TransportJournalView> = MutableStateFlow(TransportJournalView()),
    private val exportFile: () -> File = { File.createTempFile("transport-journal-", ".tmp") },
    private val deleteExportFile: () -> Unit = {},
    private val directoryProvider: () -> File? = { null },
    private val resetNative: () -> Long = { 0 },
    private val storeFactory: (File?) -> TransportLogStore,
) {
    private data class Key(val session: UUID, val state: VpnState, val failure: TransportFailure)
    private data class Bucket(val session: TransportSessionDiagnostics, var first: Long, var last: Long, var repeats: Long)
    private val pendingLock = ReentrantLock()
    val nativeLock = Any()
    private val pending = LinkedHashMap<Key, Bucket>()
    private val wake = Channel<Unit>(Channel.CONFLATED)
    private val io = Mutex()
    private val exportIo = Mutex()
    private val selected = AtomicReference<TransportSessionDiagnostics?>()
    private val completed = AtomicReference<TransportSessionDiagnostics?>()
    private var store: TransportLogStore? = null
    private var lastCompletedSummary: TransportSessionSummary? = null
    private var persistedSummary: TransportSessionSummary? = null
    private var lastCompletedSession: TransportSessionDiagnostics? = null
    private var storageError = false
    val flowGeneration = FlowObservationGeneration()
    val version get() = flowGeneration.current
    @Volatile var nativeEpoch = 0L
        private set
    val state = current.asStateFlow()

    init {
        scope.launch {
            io.withLock { publish(ensureStore()) }
            for (signal in wake) {
                delay(batchMillis)
                flush()
            }
        }
    }

    fun useSession(session: TransportSessionDiagnostics) {
        synchronized(nativeLock) { selected.set(session) }
        requestFlush()
    }

    fun completed(session: TransportSessionDiagnostics) {
        completed.set(session)
        requestFlush()
    }

    fun requestFlush() { wake.trySend(Unit) }

    fun offer(session: TransportSessionDiagnostics, state: VpnState, failure: TransportFailure, first: Long, last: Long, count: Long, version: Long) {
        if (!pendingLock.tryLock()) {
            session.drop(TransportDropSource.BUSY, count)
        } else {
            try {
                if (version != this.version) return
                val key = Key(session.id, state, failure)
                val bucket = pending[key]
                when {
                    bucket != null -> {
                        bucket.repeats += count
                        bucket.first = minOf(bucket.first, first)
                        bucket.last = maxOf(bucket.last, last)
                        session.merge(1)
                    }
                    pending.size < PENDING_LIMIT -> pending[key] = Bucket(session, first, last, count)
                    else -> session.drop(TransportDropSource.LIMIT, count)
                }
            } finally {
                pendingLock.unlock()
            }
        }
        requestFlush()
    }

    suspend fun flush() = io.withLock { flushLocked() }

    suspend fun clear(): Boolean = exportIo.withLock {
        io.withLock {
            val directory = ensureStore()
            var clearedSession: TransportSessionDiagnostics? = null
            val native = synchronized(nativeLock) {
                pendingLock.withThreadLock {
                    val reset = if (selected.get() == null) true else runCatching(resetNative).onSuccess { nativeEpoch = it }.isSuccess
                    flowGeneration.advance()
                    clearedSession = selected.get()
                    pending.clear()
                    completed.set(null)
                    reset
                }
            }
            clearedSession?.invalidateBaseline(version)
            lastCompletedSession = null
            lastCompletedSummary = null
            val disk = store?.clear() == true
            persistedSummary = if (disk) null else store?.readSummary()
            val temporary = runCatching { deleteExportFile() }.isSuccess
            storageError = !disk || !temporary || !native
            publish(directory)
            !storageError
        }
    }

    suspend fun export(writer: Writer) {
        exportIo.withLock {
            val file = exportFile()
            try {
                io.withLock { file.bufferedWriter(Charsets.UTF_8).use(::writeExportLocked) }
                file.bufferedReader(Charsets.UTF_8).use { it.copyTo(writer) }
            } finally {
                file.delete()
            }
        }
    }

    private fun writeExportLocked(writer: Writer) {
        flushLocked()
        val snapshot = current.value
        writer.appendLine("Журнал транспорта adaptive-dpi-android")
        snapshot.reportSummary()?.let { writer.appendLine(it) }
        writer.appendLine()
        val disk = store
        disk?.forEachEntry { writer.appendLine(it.text()) }
        val readError = disk?.storageError == true
        writer.appendLine()
        writer.appendLine(snapshot.storageText(readError = readError))
        if (snapshot.storageError || readError) writer.appendLine(TRANSPORT_STORAGE_WARNING)
    }

    private fun flushLocked() {
        val directory = ensureStore()
        val disk = store
        completed.getAndSet(null)?.let { lastCompletedSession = it }
        val batch = pendingLock.withThreadLock {
            ArrayDeque(pending.entries.map { it.key to it.value }).also { pending.clear() }
        }
        while (batch.isNotEmpty()) {
            val (key, bucket) = batch.removeFirst()
            if (disk == null) {
                bucket.session.drop(TransportDropSource.STORAGE, bucket.repeats)
                continue
            }
            val entry = TransportLogEntry(key.session, Instant.ofEpochMilli(bucket.first), Instant.ofEpochMilli(bucket.last),
                key.state, key.failure, bucket.repeats)
            runCatching { disk.append(entry) }.onFailure {
                storageError = true
                bucket.session.drop(TransportDropSource.STORAGE, bucket.repeats)
            }
        }
        lastCompletedSession?.let { session ->
            val snapshot = session.summary()
            lastCompletedSummary = snapshot
            if (disk != null && snapshot != persistedSummary) {
                runCatching { disk.saveSummary(snapshot) }
                    .onSuccess { persistedSummary = snapshot }
                    .onFailure { storageError = true }
            }
        }
        publish(directory)
    }

    private fun ensureStore(): File? {
        store?.let { return it.directory }
        val directory = runCatching(directoryProvider).getOrElse {
            storageError = true
            return null
        }
        runCatching { storeFactory(directory) }.onSuccess {
            store = it
            persistedSummary = it.readSummary()
        }.onFailure { storageError = true }
        return store?.directory ?: directory
    }

    private fun publish(directory: File?) {
        val disk = store
        val size = directory?.let(::measureJournalBytes)
        val complete = size?.complete == true
        val indexed = disk?.indexComplete == true
        val currentSummary = selected.get()?.summary()?.takeUnless {
            version > 0 && it.finished && it.total == 0L && it.flowText == null
        } ?: lastCompletedSummary
        current.value = TransportJournalView(
            entries = disk?.entries.orEmpty(),
            session = currentSummary ?: persistedSummary,
            bytes = size?.value,
            storedRecords = disk?.storedRecords,
            bytesComplete = complete,
            indexComplete = indexed,
            ready = true,
            storageError = storageError || disk?.storageError == true || !complete || !indexed,
            restoredSummary = currentSummary == null && persistedSummary != null,
            cleared = version > 0,
        )
    }

    companion object {
        const val MAX_RAM_RECORDS = 500
        const val PENDING_LIMIT = 64
        const val NATIVE_LIMIT = 16
        // Каждый слой может принимать новые записи, пока его предыдущий пакет обрабатывается.
        const val VISIBLE_LIMIT = MAX_RAM_RECORDS - 2 * PENDING_LIMIT - 2 * NATIVE_LIMIT
    }
}
