package org.adaptivedpi.android.vpn.diagnostics

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import org.adaptivedpi.android.vpn.VpnState
import java.util.UUID

data class DiagnosticErrorReportSnapshot(
    val entries: List<DiagnosticEvent> = emptyList(),
    val unreadableRecords: Long = 0,
    val historyRead: Boolean? = null,
    val recoveryReadFailed: Boolean = false,
)

internal class DiagnosticCenter(
    private val journal: DiagnosticJournal,
    private val version: String?,
    private val api: Int,
    private val androidVersion: String?,
    private val current: MutableStateFlow<List<DiagnosticEvent>> = MutableStateFlow(emptyList()),
    private val completedStop: (DiagnosticEvent) -> Boolean = { false },
    private val onErrorHistoryChanged: ((DiagnosticErrorReportSnapshot) -> Unit)? = null,
    private val notify: (DiagnosticEvent) -> Boolean,
) {
    val events = current.asStateFlow()
    val unreadableRecords get() = journal.unreadableRecords
    private val crashLock = Any()
    private var collectingCrash = false
    private var historyRead = false
    private val pendingRecoveryCleanup = mutableListOf<(List<DiagnosticEvent>) -> Unit>()
    @Volatile private var publishedErrorHistory = DiagnosticErrorReportSnapshot()
    val errorReport: DiagnosticErrorReportSnapshot
        get() {
            val history = publishedErrorHistory
            // Потери слотов могут обновиться при записи сбоя без публикации основного журнала.
            return history.copy(
                unreadableRecords = journal.unreadableRecordsWithHistory(history.unreadableRecords),
                recoveryReadFailed = journal.recoveryReadFailed,
            )
        }


    init {
        current.value = readHistory().orEmpty()
    }

    val recovered = recover()

    init {
        publishErrorReport()
    }

    private fun publishErrorReport() {
        publishedErrorHistory = DiagnosticErrorReportSnapshot(current.value, journal.unreadableHistoryRecords, historyRead)
        publishErrorHistoryStatus()
    }

    private fun publishErrorHistoryStatus() {
        onErrorHistoryChanged?.invoke(errorReport)
    }


    @Synchronized
    fun record(code: DiagnosticCode, vpn: VpnSnapshot, error: Throwable? = null, cleanup: VpnCleanupDetails? = null): DiagnosticEvent {
        val entry = newEvent(code, vpn, error, cleanup = cleanup)
        store(listOf(entry) + current.value)
        notifyOnce(entry.id)
        return entry
    }

    /**
     * Причины прошлых завершений процесса. Идентификатор события получается из полей записи Android, поэтому
     * повторное чтение тех же записей ничего не добавляет, а ключ "уже записано" хранится вместе с событием.
     */
    @Synchronized
    fun recordProcessExits(records: List<ProcessExitRecord>) {
        if (!historyRead) readHistory()?.let {
            current.value = journal.bounded(mergeHistory(current.value, it))
            publishErrorReport()
        }
        if (!historyRead) return
        val processed = journal.processExitIds
        val known = current.value.mapTo(processed.toHashSet()) { it.id }
        val observed = mutableListOf<UUID>()
        val candidates = records.asSequence().mapNotNull { record ->
            val code = ExitReasonReader.codeOf(record.reason) ?: return@mapNotNull null
            if (record.timestampMillis < 0) return@mapNotNull null
            val id = ExitReasonReader.idOf(record)
            if (id in journal.clearedProcessExits) return@mapNotNull null
            Triple(record, code, id)
        }.take(ExitReasonReader.MAX_RECORDS)
        val added = candidates.mapNotNull { (record, code, id) ->
            observed += id
            if (!known.add(id)) return@mapNotNull null
            // Android даёт календарную отметку. Срок хранения отсчитываем с момента наблюдения.
            newEvent(code, VpnSnapshot(VpnState.Idle), id = id, timeMillis = record.timestampMillis)
        }.toList()
        if (observed.any { it !in processed }) store(added + current.value, observed)
    }

    @Synchronized
    fun clearLogs(active: Pair<UUID, VpnSnapshot>?, readExits: () -> List<ProcessExitRecord>): Boolean {
        val exits = runCatching {
            readExits().asSequence().filter { ExitReasonReader.codeOf(it.reason) != null }.map(ExitReasonReader::idOf).toSet()
        }
        val history = runCatching {
            journal.clearHistory(exits.getOrDefault(journal.clearedProcessExits + journal.processExitIds))
            historyRead = true
            current.value = emptyList()
            pendingRecoveryCleanup.clear()
        }.isSuccess
        val crash = synchronized(crashLock) {
            runCatching {
                journal.eraseCrash()
                collectingCrash = false
            }.isSuccess
        }
        val marker = runCatching {
            journal.resetActive(active?.let { (id, vpn) -> newEvent(DiagnosticCode.VpnInterrupted, vpn, id = id) })
        }.isSuccess
        if (history) publishErrorReport() else publishErrorHistoryStatus()
        return history && crash && marker && exits.isSuccess
    }

    @Synchronized
    fun persistCritical(code: DiagnosticCode, vpn: VpnSnapshot, error: Throwable?, activeId: UUID?): UUID {
        val entry = newEvent(code, vpn, error, activeId ?: UUID.randomUUID())
        if (current.value.none { it.id == entry.id }) {
            if (store(listOf(entry) + current.value) && activeId != null) clearActive(activeId)
        }
        return entry.id
    }

    @Synchronized
    fun prune() {
        val retained = journal.bounded(current.value)
        if (retained != current.value) store(retained)
    }

    @Synchronized
    fun acknowledge(id: UUID) {
        store(current.value.map { if (it.id == id && !it.acknowledged) it.copy(acknowledged = true) else it })
    }

    @Synchronized
    fun notifyOnce(id: UUID) {
        prune()
        val event = current.value.firstOrNull { it.id == id } ?: return
        if (!event.requiresNotification || event.notified || event.acknowledged) return
        val duplicate = current.value.any {
            it.id != id && it.notified && it.code == event.code && it.exceptionKind == event.exceptionKind &&
                journal.now() - it.timeMillis in 0 until ALERT_INTERVAL_MILLIS
        }
        if (duplicate || runCatching { notify(event) }.getOrDefault(false)) {
            store(current.value.map { if (it.id == id) it.copy(notified = true) else it })
        }
    }

    @Synchronized
    fun markActive(vpn: VpnSnapshot, id: UUID = UUID.randomUUID()) {
        runCatching {
            journal.markActive(newEvent(DiagnosticCode.VpnInterrupted, vpn, id = id))
        }
        publishErrorHistoryStatus()
    }

    @Synchronized
    fun clearActive(id: UUID? = null) {
        runCatching {
            if (id == null || journal.readActive()?.id == id) journal.clearActive()
        }
        publishErrorHistoryStatus()
    }

    fun captureCrash(vpn: VpnSnapshot, error: Throwable, activeId: UUID? = null) {
        // Отдельный слот не берёт монитор обычного журнала, который мог держать упавший поток.
        synchronized(crashLock) {
            if (collectingCrash) return
            collectingCrash = true
            runCatching {
                journal.writeCrash(newEvent(DiagnosticCode.AppCrash, vpn, error, activeId ?: UUID.randomUUID()))
            }
        }
        publishErrorHistoryStatus()
    }

    private fun recover(): List<Pair<DiagnosticEvent, UUID?>> {
        val crash = runCatching(journal::readCrash).getOrNull()
        val active = runCatching(journal::readActive).getOrNull()
        val interrupted = active?.takeUnless { marker ->
            val stopped = marker.code == DiagnosticCode.VpnInterrupted && historyRead &&
                runCatching { completedStop(marker) }.getOrDefault(false)
            if (stopped) runCatching { journal.clearActiveIfUnchanged(marker) }
            stopped
        }
        if (crash == null && interrupted == null) return emptyList()
        val crashCoversInterruption = crash?.vpn?.mayHaveActiveVpn == true
        val recovered = buildList {
            if (crash != null) add(crash)
            if (interrupted != null && !crashCoversInterruption) {
                add(journal.stamp(interrupted.copy(timeMillis = journal.now())))
            }
        }
        // Уже прочитанные события сохраняют свои отметки, если удаление слота не удалось.
        val newEvents = recovered.filter { event ->
            val previous = current.value.firstOrNull { it.id == event.id }
            previous == null || event.code == DiagnosticCode.AppCrash && previous.code != DiagnosticCode.AppCrash
        }
        // Первой успешной записью после отказа может стать сохранение отметки оповещения или подтверждения.
        fun crashSaved(persisted: List<DiagnosticEvent>) =
            crash != null && persisted.any { it.id == crash.id && it.code == DiagnosticCode.AppCrash }
        if (crash != null) pendingRecoveryCleanup += { persisted ->
            if (crashSaved(persisted)) journal.clearCrashIfUnchanged(crash)
        }
        if (interrupted != null) pendingRecoveryCleanup += { persisted ->
            val transferred = if (crashCoversInterruption) crashSaved(persisted) else persisted.any { it.id == interrupted.id }
            if (transferred) journal.clearActiveIfUnchanged(interrupted)
        }
        store(newEvents + current.value)
        return newEvents.map { event ->
            val sessionId = active?.id?.takeIf { it == event.id }
            event to sessionId
        }
    }

    private fun store(entries: List<DiagnosticEvent>, observedExits: List<UUID> = emptyList()): Boolean {
        val unread = if (historyRead) emptyList() else readHistory()
        val previous = journal.processExitIds
        val ids = if (observedExits.isEmpty()) previous else
            (observedExits + previous).distinct().take(ExitReasonReader.MAX_RECORDS)
        val bounded = journal.bounded(mergeHistory(entries, unread.orEmpty()), ids)
        current.value = bounded
        publishErrorReport()
        if (!historyRead) return false
        val persisted = runCatching { journal.write(bounded, ids) }.getOrNull() ?: return false
        // Отказавшие слоты повторяем после следующей успешной записи.
        pendingRecoveryCleanup.removeAll { cleanup -> runCatching { cleanup(persisted) }.isSuccess }
        return true
    }

    private fun mergeHistory(entries: List<DiagnosticEvent>, history: List<DiagnosticEvent>): List<DiagnosticEvent> {
        if (history.isEmpty()) return entries
        val restored = history.toMutableList()
        val pending = entries.mapNotNull { event ->
            val index = restored.indexOfFirst { it.id == event.id }
            if (index < 0) return@mapNotNull event
            val saved = restored[index]
            // Причина сохраняет своё место в истории, а обе отметки относятся к UUID события.
            val preferSaved = event.code == DiagnosticCode.VpnInterrupted && saved.code != DiagnosticCode.VpnInterrupted
            val merged = (if (preferSaved) saved else event).copy(
                acknowledged = event.acknowledged || saved.acknowledged,
                notified = event.notified || saved.notified,
            )
            if (!preferSaved) return@mapNotNull merged
            restored[index] = merged
            null
        }
        return pending + restored
    }

    private fun readHistory() = runCatching(journal::read).onSuccess { historyRead = true }.getOrNull()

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
