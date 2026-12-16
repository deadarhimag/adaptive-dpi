package org.adaptivedpi.android.vpn.diagnostics

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import org.adaptivedpi.android.vpn.VpnState
import java.util.Collections
import java.util.UUID
import java.util.concurrent.atomic.AtomicBoolean

/** Содержимое и достоверность одной публикации журнала ошибок. */
data class DiagnosticHistorySnapshot(
    val entries: List<DiagnosticEvent> = emptyList(),
    val loaded: Boolean = false,
    val unreadableRecords: Long = 0,
    val storageError: Boolean = false,
) {
    val incomplete get() = !loaded || unreadableRecords > 0 || storageError
}

internal class DiagnosticCenter(
    private val journal: DiagnosticJournal,
    private val version: String?,
    private val api: Int,
    private val androidVersion: String?,
    private val current: MutableStateFlow<DiagnosticHistorySnapshot> = MutableStateFlow(DiagnosticHistorySnapshot()),
    private val notify: (DiagnosticEvent) -> Boolean,
) {
    val history = current.asStateFlow()
    private var entries = emptyList<DiagnosticEvent>()
    private var loaded = false
    private val collectingCrash = AtomicBoolean()
    private var historyRead = false
    private var logStorageError = false
    private var recoveryStorageError = false

    val recovered: List<Pair<DiagnosticEvent, UUID?>>

    init {
        entries = readHistory().orEmpty()
        recovered = recover()
        loaded = true
        publishHistory()
    }

    @Synchronized
    fun record(code: DiagnosticCode, vpn: VpnSnapshot, error: Throwable? = null, cleanup: VpnCleanupDetails? = null): DiagnosticEvent {
        val entry = newEvent(code, vpn, error, cleanup = cleanup)
        store(listOf(entry) + entries)
        notifyOnce(entry.id)
        return entry
    }

    /**
     * Причины прошлых завершений процесса. Идентификатор события получается из полей записи Android, поэтому
     * повторное чтение тех же записей ничего не добавляет, а ключ "уже записано" хранится вместе с событием.
     */
    @Synchronized
    fun recordProcessExits(records: List<ProcessExitRecord>) {
        if (!historyRead) readHistory()?.let { entries = journal.bounded(entries + it) }
        val processed = journal.processExitIds
        val known = entries.mapTo(processed.toHashSet()) { it.id }
        val observed = mutableListOf<UUID>()
        val added = records.take(ExitReasonReader.MAX_RECORDS).mapNotNull { record ->
            val code = ExitReasonReader.codeOf(record.reason) ?: return@mapNotNull null
            if (record.timestampMillis < 0) return@mapNotNull null
            val id = ExitReasonReader.idOf(record)
            observed += id
            if (!known.add(id)) return@mapNotNull null
            // Android даёт календарную отметку. Срок хранения отсчитываем с момента наблюдения.
            newEvent(code, VpnSnapshot(VpnState.Idle), id = id, timeMillis = record.timestampMillis)
        }
        if (observed.any { it !in processed }) {
            store(added + entries, observed)
        } else {
            publishHistory()
        }
    }

    @Synchronized
    fun persistCritical(code: DiagnosticCode, vpn: VpnSnapshot, error: Throwable?, activeId: UUID?): UUID {
        val entry = newEvent(code, vpn, error, activeId ?: UUID.randomUUID())
        if (entries.none { it.id == entry.id }) {
            if (store(listOf(entry) + entries) && activeId != null) clearActive(activeId)
        }
        return entry.id
    }

    @Synchronized
    fun prune() {
        val retained = journal.bounded(entries)
        if (retained != entries) store(retained)
    }

    @Synchronized
    fun acknowledge(id: UUID) {
        store(entries.map { if (it.id == id && !it.acknowledged) it.copy(acknowledged = true) else it })
    }

    @Synchronized
    fun notifyOnce(id: UUID) {
        prune()
        val event = entries.firstOrNull { it.id == id } ?: return
        if (!event.requiresNotification || event.notified || event.acknowledged) return
        val duplicate = entries.any {
            it.id != id && it.notified && it.code == event.code && it.exceptionKind == event.exceptionKind &&
                journal.now() - it.timeMillis in 0 until ALERT_INTERVAL_MILLIS
        }
        if (duplicate || runCatching { notify(event) }.getOrDefault(false)) {
            store(entries.map { if (it.id == id) it.copy(notified = true) else it })
        }
    }

    @Synchronized
    fun markActive(vpn: VpnSnapshot, id: UUID = UUID.randomUUID()) {
        runCatching {
            journal.markActive(newEvent(DiagnosticCode.VpnInterrupted, vpn, id = id))
        }
        publishHistory()
    }

    @Synchronized
    fun clearActive(id: UUID? = null) {
        runCatching {
            if (id == null || journal.readActive()?.id == id) journal.clearActive()
        }
        publishHistory()
    }

    fun captureCrash(vpn: VpnSnapshot, error: Throwable, activeId: UUID? = null) {
        // Отдельный слот не берёт монитор обычного журнала, который мог держать упавший поток.
        if (!collectingCrash.compareAndSet(false, true)) return
        runCatching {
            journal.writeCrash(newEvent(DiagnosticCode.AppCrash, vpn, error, activeId ?: UUID.randomUUID()))
        }
    }

    private fun recover(): List<Pair<DiagnosticEvent, UUID?>> {
        val crash = runCatching(journal::readCrash).onFailure { recoveryStorageError = true }.getOrNull()
        val interrupted = runCatching(journal::readActive).onFailure { recoveryStorageError = true }.getOrNull()
        if (crash == null && interrupted == null) return emptyList()
        val recovered = buildList {
            if (crash != null) add(crash)
            if (interrupted != null && crash?.vpn?.mayHaveActiveVpn != true) {
                add(journal.stamp(interrupted.copy(timeMillis = journal.now())))
            }
        }
        // Уже прочитанные события сохраняют свои отметки, если удаление слота не удалось.
        val newEvents = recovered.filter { event ->
            val previous = entries.firstOrNull { it.id == event.id }
            previous == null || event.code == DiagnosticCode.AppCrash && previous.code != DiagnosticCode.AppCrash
        }
        val merged = newEvents + entries
        if (store(merged)) {
            if (crash != null && entries.any { it.id == crash.id && it.code == DiagnosticCode.AppCrash }) {
                runCatching(journal::clearCrash)
            }
            if (interrupted != null && entries.any { it.id == interrupted.id || it.id == crash?.id }) {
                runCatching(journal::clearActive)
            }
        }
        return newEvents.map { event ->
            val sessionId = interrupted?.id?.takeIf { it == event.id }
            event to sessionId
        }
    }

    private fun store(candidates: List<DiagnosticEvent>, observedExits: List<UUID> = emptyList()): Boolean {
        val unread = if (historyRead) emptyList() else readHistory()
        val previous = journal.processExitIds
        val ids = if (observedExits.isEmpty()) previous else
            (observedExits + previous).distinct().take(ExitReasonReader.MAX_RECORDS)
        val bounded = journal.bounded(candidates + unread.orEmpty(), ids)
        val saved = historyRead && runCatching { journal.write(bounded, ids) }.isSuccess
        entries = bounded
        logStorageError = !saved
        if (loaded) publishHistory()
        return saved
    }

    private fun publishHistory() {
        current.value = DiagnosticHistorySnapshot(
            entries = Collections.unmodifiableList(entries),
            loaded = loaded,
            unreadableRecords = journal.unreadableRecords,
            storageError = logStorageError || recoveryStorageError,
        )
    }

    private fun readHistory() = runCatching(journal::read)
        .onSuccess { historyRead = true }
        .onFailure { logStorageError = true }
        .getOrNull()

    private fun newEvent(
        code: DiagnosticCode,
        vpn: VpnSnapshot,
        error: Throwable? = null,
        id: UUID = UUID.randomUUID(),
        cleanup: VpnCleanupDetails? = null,
        timeMillis: Long = journal.now(),
    ) = journal.stamp(DiagnosticEvent.create(code, version, api, vpn, error, id, timeMillis, androidVersion, cleanup))

    private companion object {
        const val ALERT_INTERVAL_MILLIS = 60_000L
    }
}
