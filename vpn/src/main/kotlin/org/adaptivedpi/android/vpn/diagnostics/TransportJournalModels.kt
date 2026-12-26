package org.adaptivedpi.android.vpn.diagnostics

import org.adaptivedpi.android.engine.TransportCategory
import org.adaptivedpi.android.engine.TransportDisposition
import org.adaptivedpi.android.engine.TransportFailure
import org.adaptivedpi.android.vpn.VpnState
import java.time.Instant
import java.util.UUID

internal val TransportFailure.journalCodeLabel: String
    get() = if (errno == null && codeLabel != "unknown") "$codeLabel, errno=unknown" else codeLabel

internal enum class TransportDropSource(val label: String) {
    NATIVE("буфер HEV"), BUSY("занята очередь Kotlin"), LIMIT("лимит ключей Kotlin"), STORAGE("хранилище"),
}

@ConsistentCopyVisibility
data class TransportLogEntry internal constructor(
    val sessionId: UUID,
    val firstTime: Instant,
    val lastTime: Instant,
    val vpnState: VpnState,
    val failure: TransportFailure,
    val repeats: Long,
) {
    fun text(): String = with(failure) {
        "$firstTime — $lastTime · ${category.level} · ${site.subsystem} / ${site.operation} / $journalCodeLabel · " +
            "${category.title} (${category.name}, ${category.disposition}) · Повторений $repeats · " +
            "${site.protocol}/${site.direction} · VPN ${vpnState.name} · Сеанс $sessionId"
    }
}

@ConsistentCopyVisibility
data class TransportSessionSummary internal constructor(
    val sessionId: UUID,
    val byCategory: Map<TransportCategory, Long>,
    val merged: Long,
    val dropped: Long,
    val lastFailure: Instant?,
    val finished: Boolean,
    internal val dropsBySource: Map<TransportDropSource, Long> = emptyMap(),
    /** Агрегаты пассивной телеметрии сеанса (только числа), если сеанс их сохранил. */
    internal val flowText: String? = null,
) {
    val total get() = byCategory.values.sum()
    val expected get() = count(TransportDisposition.EXPECTED)
    val unexpected get() = count(TransportDisposition.UNEXPECTED)
    val unknown get() = count(TransportDisposition.UNKNOWN)

    private fun count(disposition: TransportDisposition) = byCategory.entries.sumOf { (category, count) ->
        if (category.disposition == disposition) count else 0
    }

    fun text(): String = text(includeSessionState = true)

    internal fun text(includeSessionState: Boolean): String = buildString {
        val state = if (!includeSessionState) "" else if (finished) " (завершён)" else " (текущий)"
        appendLine("Сеанс $sessionId$state")
        appendLine("Всего отказов операций $total. Ожидаемые $expected, неожиданные $unexpected, неизвестные $unknown.")
        appendLine("Объединено повторов $merged. Пропущено событий $dropped.")
        if (dropsBySource.isNotEmpty()) {
            appendLine("Пропуски по источникам: ${dropsBySource.entries.joinToString { "${it.key.label} ${it.value}" }}.")
        }
        appendLine("Последний отказ ${lastFailure ?: "—"}")
        for ((category, count) in byCategory) appendLine("${category.title} (${category.name}) $count")
        flowText?.let {
            appendLine()
            appendLine(it)
        }
    }.trimEnd()
}

@ConsistentCopyVisibility
data class TransportJournalView internal constructor(
    val entries: List<TransportLogEntry> = emptyList(),
    val session: TransportSessionSummary? = null,
    val bytes: Long? = null,
    val storedRecords: Int? = null,
    val bytesComplete: Boolean = false,
    val indexComplete: Boolean = false,
    val ready: Boolean = false,
    val storageError: Boolean = false,
    internal val restoredSummary: Boolean = false,
    val cleared: Boolean = false,
) {
    init {
        require(bytes == null || ready && bytes >= 0L)
        require(storedRecords == null || ready && storedRecords >= 0)
        require(!bytesComplete || bytes != null)
        require(!indexComplete || storedRecords != null)
        require(!ready || storageError || bytesComplete && indexComplete)
    }

    internal fun reportSummary(): String? = session?.let {
        val label = if (restoredSummary) "Сохранённая сводка транспорта. Полнота неизвестна."
            else "Текущая сводка транспорта."
        "$label\n${it.text(includeSessionState = !restoredSummary)}"
    }
}

internal const val TRANSPORT_STORAGE_WARNING =
    "В журнале обнаружена ошибка хранения. Некоторые записи недоступны."
