package org.adaptivedpi.android.engine

import java.io.Closeable
import java.util.concurrent.atomic.AtomicReference

enum class TcpAdmission { SOCKET_CREATED, SOCKET_LIMIT }

interface TcpAdmissionObservation : Closeable {
    fun decided(outcome: TcpAdmission)
}

// Only allocated for a debug-observed Peer. Quota locks are released before a decision is forwarded.
internal class PeerTcpAdmission(private val cancellation: AtomicReference<TransportCancellation?>) {
    private var observation: TcpAdmissionObservation? = null

    @Synchronized
    fun register(observe: () -> TcpAdmissionObservation?): ((TcpAdmission) -> Unit)? {
        if (cancellation.get() != null || observation != null) return null
        observation = runCatching(observe).getOrNull()
        return if (observation != null) ::decide else null
    }

    @Synchronized
    fun cancel(reason: TransportCancellation): Boolean {
        if (!cancellation.compareAndSet(null, reason)) return false
        val current = observation
        observation = null
        if (current != null) runCatching(current::close)
        return true
    }

    @Synchronized
    private fun decide(outcome: TcpAdmission) {
        observation?.decided(outcome)
    }
}
