package org.adaptivedpi.android.vpn

import java.net.InetAddress
import java.net.Socket
import java.util.UUID
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.atomic.AtomicReference
import org.adaptivedpi.android.engine.RepeatedExchangeCapture
import org.adaptivedpi.android.engine.RepeatedExchangeCapture.Direction
import org.adaptivedpi.android.engine.RepeatedExchangeCapture.Protocol
import org.adaptivedpi.android.engine.RepeatedRelayObserver

/** Private Debug instrumentation; only repeatedSessions explicitly arms a scope. */
object RepeatedOriginHooks {
    private data class Relay(val session: UUID, val target: InetAddress, val port: Int)
    private data class Active(val relay: Relay, val capture: RepeatedOriginSession, val basicTcp: Boolean)
    private val last = AtomicReference<Relay?>()
    private val active = AtomicReference<Active?>()
    private val epochs = AtomicLong()

    internal fun ready(session: UUID, target: InetAddress, port: Int) {
        last.set(Relay(session, target, port))
    }

    fun begin(session: UUID, ordinals: IntRange): Boolean = beginCapture(session, ordinals, null)

    fun beginBasicTcp(session: UUID, payload: ByteArray): Boolean = beginCapture(session, 0..0, payload)

    private fun beginCapture(session: UUID, ordinals: IntRange, basicTcpPayload: ByteArray?): Boolean = synchronized(this) {
        val relay = last.get() ?: return false
        if (relay.session != session || active.get() != null) return false
        val capture = RepeatedOriginSession(session, epochs.incrementAndGet(), relay.target, ordinals, relay.port,
            basicTcpPayload = basicTcpPayload)
        if (!capture.isArmed) return false
        active.set(Active(relay, capture, basicTcpPayload != null))
        true
    }

    internal fun observer(session: UUID): RepeatedRelayObserver =
        RepeatedRelayObserver { peer, lease, endpoint, udp, received, bytes, offset, count ->
            val owner = active.get() ?: return@RepeatedRelayObserver
            if (owner.relay.session != session || endpoint.address != owner.relay.target) return@RepeatedRelayObserver
            val protocol = when {
                !udp && endpoint.port == 39052 -> Protocol.TCP
                udp && endpoint.port == 39052 -> Protocol.UDP
                udp && endpoint.port == 39053 -> Protocol.DNS
                else -> return@RepeatedRelayObserver
            }
            if (owner.basicTcp && protocol != Protocol.TCP) return@RepeatedRelayObserver
            owner.capture.observeAuthenticated(peer, lease, endpoint, protocol,
                if (received) Direction.REPLY else Direction.REQUEST, bytes, offset, count)
        }

    fun bytes(protocol: String, reply: Boolean, ordinal: Int): ByteArray =
        RepeatedExchangeCapture.payload(Protocol.valueOf(protocol), if (reply) Direction.REPLY else Direction.REQUEST, ordinal)

    fun connected(socket: Any, protocol: String, ordinal: Int) {
        active.get()?.capture?.connected(socket, Protocol.valueOf(protocol), ordinal)
    }

    fun verified(socket: Any) { active.get()?.capture?.verified(socket) }

    fun closed(socket: Any) { active.get()?.capture?.closed(socket) }

    fun finish(session: UUID, clean: Boolean): Boolean = synchronized(this) {
        val owner = active.get() ?: return false
        if (owner.relay.session != session || owner.basicTcp) return false
        active.set(null)
        owner.capture.seal(session, clean) == RepeatedExchangeCapture.Coverage.COMPLETE
    }

    fun finishBasicTcp(session: UUID, verifiedEcho: Boolean): BasicTcpRelay = synchronized(this) {
        val owner = active.get() ?: return BasicTcpRelay.UNKNOWN
        if (owner.relay.session != session || !owner.basicTcp) return BasicTcpRelay.UNKNOWN
        active.set(null)
        owner.capture.sealBasic(session, verifiedEcho)
    }
}

enum class BasicTcpRelay { MATCHED, NO_JOIN, UNKNOWN }
