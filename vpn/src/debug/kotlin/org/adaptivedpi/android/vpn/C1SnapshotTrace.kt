package org.adaptivedpi.android.vpn

import org.adaptivedpi.android.engine.OutboundStatistics
import java.util.IdentityHashMap
import java.util.UUID
import java.util.concurrent.atomic.AtomicReference

internal val c1SnapshotTrace = AtomicReference<C1SnapshotTrace>()

internal fun recordC1RawSample(snapshot: TransportSnapshot, stats: OutboundStatistics) {
    c1SnapshotTrace.get()?.raw(snapshot, stats)
}

internal fun recordC1PublishOffer(snapshot: TransportSnapshot) {
    c1SnapshotTrace.get()?.offer(snapshot)
}

internal inline fun recordC1PublishResult(snapshot: TransportSnapshot, isCurrent: () -> Boolean) {
    val trace = c1SnapshotTrace.get()
    if (trace != null && trace.owns(snapshot)) trace.publication(snapshot, isCurrent())
}

/** Только данные отдельного инструментального прогона. Пишет в память без сетевых операций. */
class C1SnapshotTrace internal constructor(
    private val run: UUID,
    private val session: UUID,
    private val nowNanos: () -> Long = System::nanoTime,
) {
    private class Sample(val id: Int, var offered: Boolean = false)

    private val lock = Any()
    private val startedAt = nowNanos()
    private val samples = IdentityHashMap<TransportSnapshot, Sample>()
    private val records = ArrayList<String>()
    private var stopped = false
    private var truncated = false

    internal fun owns(snapshot: TransportSnapshot): Boolean = snapshot.sessionId == session

    internal fun raw(snapshot: TransportSnapshot, stats: OutboundStatistics) = synchronized(lock) {
        if (snapshot.sessionId != session || !canRecord()) return@synchronized
        val sample = sampleFor(snapshot)
        add("stage=raw sample=${sample.id} sent=${stats.sentBytes} received=${stats.receivedBytes} " +
            "openedTcp=${stats.openedTcp} closedTcp=${stats.closedTcp} pending=${stats.pending}")
    }

    internal fun offer(snapshot: TransportSnapshot) = synchronized(lock) {
        if (snapshot.sessionId != session || !canRecord()) return@synchronized
        val sample = sampleFor(snapshot)
        sample.offered = true
        add("stage=offer sample=${sample.id} sent=${snapshot.sentBytes} received=${snapshot.receivedBytes} " +
            "tunSent=${snapshot.tunSentPackets} tunReceived=${snapshot.tunReceivedPackets} " +
            "openedTcp=${snapshot.openedTcp} closedTcp=${snapshot.closedTcp} " +
            "running=${snapshot.running} finalized=${snapshot.finalized}")
    }

    internal fun publication(snapshot: TransportSnapshot, isCurrent: Boolean) = synchronized(lock) {
        if (snapshot.sessionId != session || !canRecord()) return@synchronized
        val sample = samples[snapshot]?.takeIf { it.offered } ?: return@synchronized
        add("stage=publication sample=${sample.id} currentAtPostCheck=$isCurrent")
    }

    fun baseline(snapshot: TransportSnapshot?) = read("baseline", snapshot)
    fun evaluated(snapshot: TransportSnapshot?) = read("predicate", snapshot)
    fun timeout(snapshot: TransportSnapshot?) = read("timeout-current", snapshot)
    fun afterStop(snapshot: TransportSnapshot?) = read("after-stop", snapshot)

    private fun read(point: String, snapshot: TransportSnapshot?) = synchronized(lock) {
        if (!canRecord()) return@synchronized
        val own = snapshot?.takeIf { it.sessionId == session }
        val sample = own?.let(samples::get)
        add("stage=read point=$point sample=${sample?.id ?: "UNKNOWN"} own=${own != null}")
    }

    internal fun finish(): List<String> = synchronized(lock) {
        canRecord()
        stopped = true
        samples.clear()
        records.toList() + "run=$run stage=end truncated=$truncated count=${records.size}"
    }

    private fun sampleFor(snapshot: TransportSnapshot): Sample =
        samples[snapshot] ?: Sample(samples.size + 1).also { samples[snapshot] = it }

    private fun canRecord(): Boolean {
        if (stopped || truncated) return false
        if (records.size >= MAX_RECORDS || nowNanos() - startedAt >= MAX_AGE_NANOS) {
            truncated = true
            return false
        }
        return true
    }

    private fun add(value: String) {
        records.add("run=$run event=${records.size + 1} $value")
    }

    private companion object {
        const val MAX_RECORDS = 96
        const val MAX_AGE_NANOS = 45_000_000_000L
    }
}
