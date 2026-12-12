package org.adaptivedpi.android

import android.app.Instrumentation
import android.net.ConnectivityManager
import android.os.Process
import org.adaptivedpi.android.vpn.TransportSnapshot
import org.adaptivedpi.android.vpn.TransportTestHooks
import org.adaptivedpi.android.vpn.VpnController
import org.adaptivedpi.android.vpn.VpnState
import java.net.Inet4Address
import java.net.Socket
import java.util.UUID
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.atomic.AtomicInteger

/** Наблюдает только штатное тестовое соединение. В квитанцию попадают HMAC концов. */
internal class C1AccountingWitness(
    private val instrumentation: Instrumentation,
    private val connectivity: ConnectivityManager,
    address: Inet4Address,
    private val key: ByteArray,
) : AutoCloseable {
    private val events = AccountingEvents(instrumentation)
    private val network = AccountingSocketNetwork(connectivity, events, address)
    private var first: UUID? = null
    private var generation: UUID? = null
    private var owner: AccountingOwner? = null
    private val prepared = ConcurrentLinkedQueue<Socket>()
    private val prepares = AtomicInteger()
    private var capture: TransportTestHooks.TcpBoundaryCapture? = null
    private var tcpOnly = true
    private var session = 0

    fun start() {
        check(Process.myUid() == instrumentation.targetContext.applicationInfo.uid)
        network.register()
    }

    fun baseline(number: Int) {
        session = number
        generation = checkNotNull(VpnController.currentSessionId)
        if (number == 1) first = generation
        tcpOnly = true
        instrumentation.runOnMainSync { owner = runCatching { AccountingOwner.capture() }.getOrNull() }
        if (number == 2) {
            check(first != null && first != generation && capture != null)
            secondGeneration = generation
        }
        sample("baseline")
    }

    fun beforeSecondStart() {
        check(first != null && TransportTestHooks.afterTcpPrepare == null)
        capture = TransportTestHooks.beginTcpBoundaryCapture()
        TransportTestHooks.afterTcpPrepare = { socket -> if (prepares.incrementAndGet() <= 2) prepared.add(socket) }
    }

    fun networkAt(stage: String) {
        network.observe(1, stage, AccountingSocketMode.ORDINARY) {
            VpnController.currentSessionId == generation && VpnController.state.value == VpnState.EngineRunning
        }
    }

    fun echo(socket: Socket) {
        val candidates = prepared.filter { it.inetAddress == socket.inetAddress && it.port == socket.port }
        events.emit("echo", "session" to session, "matched" to true, "client" to endpointFingerprint(socket, key),
            "relay" to candidates.singleOrNull()?.let { endpointFingerprint(it, key) }, "candidateCount" to candidates.size)
    }

    private fun rows() = capture?.let { accountingRelayRows(it.observations()) }

    fun sample(phase: String, atDeadline: Boolean = false, matched: TransportSnapshot? = null) {
        if (generation == null) return
        val io = rows()?.singleOrNull { it.attempt == 1 && it.generation == generation && it.phase == "outcome" }?.ioCompleted
        instrumentation.runOnMainSync {
            val binding = owner
            val published = VpnController.transport.value
            val active = binding?.let { runCatching { it.stillActive() }.getOrNull() }
            val raw = runCatching { binding?.stats() }.getOrNull()
            val relayRaw = if (binding?.relayMatches == false) runCatching { binding.relayStats() }.getOrNull() else null
            val physicalPresent = binding?.let { connectivity.getNetworkCapabilities(it.network)?.hasTransport(android.net.NetworkCapabilities.TRANSPORT_WIFI) }
            val final = if (phase == "after_stop") runCatching { binding?.finalStats() }.getOrNull() else null
            val drain = phase == "after_stop" && VpnController.state.value == VpnState.Idle &&
                published?.finalized == true && published.connections == 0 && raw?.optInt("pending", -1) == 0 &&
                raw.optInt("activeTcp", -1) == 0 && raw.optInt("activeUdp", -1) == 0 && final != null
            events.emit("sample", "session" to session, "phase" to phase, "tcpOnly" to tcpOnly,
                "sameGeneration" to (binding?.generation == generation && published?.sessionId == generation),
                "distinctFromFirst" to (first != null && first != generation), "ownerActive" to active,
                "publisherGuarded" to (binding != null && binding.generation == generation &&
                    published?.sessionId == generation && VpnController.transport.value === published &&
                    (active == true || drain)), "sameRelayOwner" to binding?.relayMatches, "afterIo" to (io == true), "atDeadline" to atDeadline,
                "liveMatchedInTime" to (matched != null && published === matched), "drainVerified" to drain, "raw" to raw,
                "relayRaw" to relayRaw, "physicalNetworkStillPresent" to physicalPresent,
                "finalRaw" to final, "published" to accountingSnapshot(published, generation))
        }
    }

    fun otherTraffic() {
        endCapture()
        tcpOnly = false
    }

    fun closed() {
        try {
            sample("after_stop")
        } finally {
            generation = null
            owner = null
        }
    }

    private fun endCapture() {
        capture?.let { window ->
            TransportTestHooks.afterTcpPrepare = null
            TransportTestHooks.endTcpBoundaryCapture(window)
            capture = null
            val records = accountingRelayRows(window.observations())
            val outcome = records?.singleOrNull { it.phase == "outcome" && it.attempt == 1 }
            events.emit("relay_capture", "session" to 2, "complete" to (records != null),
                "prepares" to prepares.get(), "foreignRows" to records?.count { it.attempt != 1 },
                "sameGeneration" to records?.all { it.generation == secondGeneration },
                "firstReads" to records?.count { it.phase == "first-read" }, "outcomes" to records?.count { it.phase == "outcome" },
                "sent" to outcome?.sent, "received" to outcome?.received, "ioCompleted" to outcome?.ioCompleted)
        }
    }

    override fun close() {
        try {
            endCapture()
        } finally {
            prepared.clear()
            key.fill(0)
            network.close()
        }
    }

    private var secondGeneration: UUID? = null
}
