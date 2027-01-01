package org.adaptivedpi.android.vpn.diagnostics

import org.adaptivedpi.android.engine.TransportCategory
import org.adaptivedpi.android.engine.TransportDisposition
import org.adaptivedpi.android.engine.TransportFailure
import org.adaptivedpi.android.vpn.VpnState
import java.time.Instant
import java.util.UUID

/** Для неотрицательных счётчиков. Верхняя граница означает, что известен минимум. */
internal fun addTransportCounts(total: Long, count: Long): Long =
    total + count.coerceAtMost(Long.MAX_VALUE - total)

internal fun Long.transportCountPrefix(): String = if (this == Long.MAX_VALUE) "≥" else ""

private fun Long.formatTransportCount(): String = "${transportCountPrefix()}$this"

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
        val label = if (errno == null && codeLabel != "unknown") "$codeLabel, errno=unknown" else codeLabel
        "$firstTime — $lastTime · ${category.level} · ${site.subsystem} / ${site.operation} / $label · " +
            "${category.title} (${category.name}, ${category.disposition}) · Повторений ${repeats.formatTransportCount()} · " +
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
    val total get() = byCategory.values.fold(0L, ::addTransportCounts)
    val expected get() = count(TransportDisposition.EXPECTED)
    val unexpected get() = count(TransportDisposition.UNEXPECTED)
    val unknown get() = count(TransportDisposition.UNKNOWN)

    private fun count(disposition: TransportDisposition) = byCategory.entries.fold(0L) { total, (category, count) ->
        if (category.disposition == disposition) addTransportCounts(total, count) else total
    }

    fun text(): String = buildString {
        appendLine("Сеанс $sessionId (${if (finished) "завершён" else "текущий"})")
        appendLine("Всего отказов операций ${total.formatTransportCount()}. Ожидаемые ${expected.formatTransportCount()}, " +
            "неожиданные ${unexpected.formatTransportCount()}, неизвестные ${unknown.formatTransportCount()}.")
        appendLine("Объединено повторов ${merged.formatTransportCount()}. Пропущено событий ${dropped.formatTransportCount()}.")
        if (dropsBySource.isNotEmpty()) {
            val sources = dropsBySource.entries.joinToString { (source, count) -> "${source.label} ${count.formatTransportCount()}" }
            appendLine("Пропуски по источникам: $sources.")
        }
        appendLine("Последний отказ ${lastFailure ?: "—"}")
        for ((category, count) in byCategory) appendLine("${category.title} (${category.name}) ${count.formatTransportCount()}")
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
    val cleared: Boolean = false,
) {
    init {
        require(bytes == null || ready && bytes >= 0L)
        require(storedRecords == null || ready && storedRecords >= 0)
        require(!bytesComplete || bytes != null)
        require(!indexComplete || storedRecords != null)
        require(!ready || storageError || bytesComplete && indexComplete)
    }
}

internal const val TRANSPORT_STORAGE_WARNING =
    "В журнале обнаружена ошибка хранения. Некоторые записи недоступны."
