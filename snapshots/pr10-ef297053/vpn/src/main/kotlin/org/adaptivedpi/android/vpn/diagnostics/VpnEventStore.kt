package org.adaptivedpi.android.vpn.diagnostics

import org.adaptivedpi.android.vpn.VpnState
import java.io.File
import java.time.OffsetDateTime
import java.util.UUID

internal data class StoredVpnEvents(val entries: List<VpnJournalEvent>, val unreadable: Int)

internal class VpnEventStore(
    private val file: File,
    private val maxEntries: Int = 128,
    private val maxBytes: Int = 64 * 1024,
) {
    init {
        require(maxEntries > 0 && maxBytes > 0)
    }

    fun read(): List<VpnJournalEvent> = readStored().entries

    /** Подтверждаем штатный Stop только по сохранённой цепочке того же сеанса. */
    fun hasCompletedStop(marker: DiagnosticEvent): Boolean {
        val stored = readStored()
        if (stored.unreadable != 0) return false
        val events = stored.entries.filter { it.sessionId == marker.id }
        if (events.any {
                it.type.level == VpnEventLevel.ERROR || it.type == VpnEventType.SystemRevoked ||
                    it.type == VpnEventType.InterruptedSession || it.type == VpnEventType.TransportNetworkLost ||
                    it.type == VpnEventType.TransportNetworkChanged || it.type == VpnEventType.TransportNetworkFallbackStopped
            }) return false
        val terminal = events.singleOrNull { it.type == VpnEventType.Stopped } ?: return false
        val request = events.singleOrNull {
            it.type == VpnEventType.StopFromApp || it.type == VpnEventType.StopFromNotification
        } ?: return false
        // Порядок сохраняет журнал. Метки времени служат дополнительным отказом при неоднозначности.
        return terminal.state == VpnState.Idle && terminal.code == null &&
            request.state == VpnState.Stopping && request.code == null &&
            events.indexOf(terminal) < events.indexOf(request) &&
            terminal.time.toInstant() >= request.time.toInstant() && request.time.toInstant() >= marker.time
    }

    /** Пригодные записи и число строк, которые не удалось разобрать: частичная потеря не должна выглядеть полной историей. */
    fun readStored(): StoredVpnEvents {
        if (!file.exists()) return StoredVpnEvents(emptyList(), 0)
        check(file.isFile && file.length() <= maxBytes)
        val (entries, unreadable) = readDiagnosticLines(file, ::decode)
        return StoredVpnEvents(entries.distinctBy(VpnJournalEvent::id).take(maxEntries), unreadable.coerceAtMost(Int.MAX_VALUE.toLong()).toInt())
    }

    fun bounded(events: List<VpnJournalEvent>, unreadable: Long = 0): List<VpnJournalEvent> {
        val distinct = events.distinctBy(VpnJournalEvent::id)
        val selected = mutableSetOf<UUID>()
        var size = diagnosticLossHeader(unreadable).length
        fun keep(event: VpnJournalEvent) {
            if (selected.size >= maxEntries || event.id in selected) return
            val bytes = encode(event).toByteArray(Charsets.UTF_8).size + 1
            if (size + bytes <= maxBytes) {
                selected.add(event.id)
                size += bytes
            }
        }
        distinct.asSequence().filter { it.critical }.take(minOf(maxEntries / 4, 16)).forEach(::keep)
        distinct.forEach(::keep)
        return distinct.filter { it.id in selected }
    }

    fun write(events: List<VpnJournalEvent>, unreadable: Long = 0) {
        val bytes = buildString {
            append(diagnosticLossHeader(unreadable))
            bounded(events, unreadable).forEach { appendLine(encode(it)) }
        }.toByteArray(Charsets.UTF_8)
        check(bytes.size <= maxBytes)
        writeDiagnosticFile(file, bytes)
    }

    private fun encode(event: VpnJournalEvent) = with(event) {
        listOf("1", id, time, type.name, sessionId ?: "-", code?.name ?: "-", state?.name ?: "-").joinToString("\t")
    }

    private fun decode(line: String): VpnJournalEvent {
        val parts = line.split('\t')
        require(parts.size == 7 && parts[0] == "1")
        return VpnJournalEvent(
            UUID.fromString(parts[1]),
            OffsetDateTime.parse(parts[2]),
            VpnEventType.valueOf(parts[3]),
            parts[4].takeUnless { it == "-" }?.let(UUID::fromString),
            parts[5].takeUnless { it == "-" }?.let(DiagnosticCode::valueOf),
            parts[6].takeUnless { it == "-" }?.let(VpnState::valueOf),
        )
    }

    companion object {
        fun inAppDirectory(directory: File) = VpnEventStore(File(directory, "vpn-events/journal"))
    }
}
