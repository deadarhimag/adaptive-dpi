package org.adaptivedpi.android.engine

import java.net.InetSocketAddress
import java.util.IdentityHashMap
import java.util.UUID

/** Debug repeatedSessions only. Socket identity and payload prefixes stay inside this capture. */
internal class RepeatedExchangeCapture(
    private val session: UUID,
    private val generation: Any,
    private val fixture: java.net.InetAddress,
    private val ordinals: IntRange,
    basicTcpPayload: ByteArray? = null,
) {
    enum class Protocol(val port: Int, val requestSize: Int, val replySize: Int) {
        TCP(39052, 5, 5), UDP(39052, 5, 5), DNS(39053, 30, 46)
    }
    enum class Direction { REQUEST, REPLY }
    enum class Coverage { COMPLETE, UNKNOWN }

    private data class Exchange(val protocol: Protocol, val ordinal: Int)

    private class Lease(val protocol: Protocol, val provedOrigin: Any) {
        val request = ByteArray(protocol.requestSize)
        val reply = ByteArray(protocol.replySize)
        var requests = 0
        var replies = 0

        fun append(direction: Direction, bytes: ByteArray, offset: Int, count: Int): Boolean {
            val buffer = if (direction == Direction.REQUEST) request else reply
            val used = if (direction == Direction.REQUEST) requests else replies
            if (count <= 0 || offset < 0 || offset > bytes.size - count || count > buffer.size - used) return false
            if (protocol != Protocol.TCP && (used != 0 || count != buffer.size)) return false
            bytes.copyInto(buffer, used, offset, offset + count)
            if (direction == Direction.REQUEST) requests += count else replies += count
            return true
        }
    }

    private val leases = IdentityHashMap<Any, Lease>()
    private val verified = mutableMapOf<Exchange, Any>()
    private var invalid = false
    private var sealed = false
    private val basicPayload = basicTcpPayload?.copyOf()
    private val capacity = if (basicPayload != null) 1 else ordinals.count() * Protocol.entries.size

    init {
        require(!ordinals.isEmpty() && ordinals.first >= 0 && ordinals.last < 128 && ordinals.count() <= 12)
        require(basicPayload == null || ordinals.count() == 1 && basicPayload.size == Protocol.TCP.requestSize)
    }

    @Synchronized
    fun verified(protocol: Protocol, ordinal: Int, originatingSocket: Any) {
        if (sealed || invalid) return
        if (ordinal !in ordinals || basicPayload != null && protocol != Protocol.TCP ||
            verified.putIfAbsent(Exchange(protocol, ordinal), originatingSocket) != null) invalid = true
    }

    /** provedOrigin must come from an independent route/socket binding, never from payload matching. */
    @Synchronized
    fun observed(
        owner: UUID, epoch: Any, socket: Any, provedOrigin: Any?, endpoint: InetSocketAddress, protocol: Protocol,
        direction: Direction, bytes: ByteArray, offset: Int, count: Int,
    ) {
        if (sealed || invalid) return
        if (provedOrigin == null || owner != session || epoch !== generation || endpoint.address != fixture ||
            endpoint.port != protocol.port || basicPayload != null && protocol != Protocol.TCP) {
            invalid = true
            return
        }
        val lease = leases[socket] ?: run {
            if (leases.size == capacity) {
                invalid = true
                return
            }
            Lease(protocol, provedOrigin).also { leases[socket] = it }
        }
        if (lease.protocol != protocol || lease.provedOrigin !== provedOrigin || !lease.append(direction, bytes, offset, count)) invalid = true
    }

    @Synchronized
    fun seal(finalOwner: UUID, epoch: Any, cleanStop: Boolean): Coverage {
        if (sealed) return Coverage.UNKNOWN
        sealed = true
        val observed = mutableSetOf<Exchange>()
        val complete = cleanStop && finalOwner == session && epoch === generation && !invalid &&
            verified.size == capacity && leases.size == capacity && leases.values.all { lease ->
                val ordinal = when {
                    basicPayload != null -> ordinals.first
                    lease.protocol == Protocol.DNS -> lease.request[1].toInt()
                    else -> lease.request.last().toInt()
                }
                ordinal in ordinals && lease.requests == lease.request.size && lease.replies == lease.reply.size &&
                    lease.request.contentEquals(basicPayload ?: payload(lease.protocol, Direction.REQUEST, ordinal)) &&
                    lease.reply.contentEquals(basicPayload ?: payload(lease.protocol, Direction.REPLY, ordinal)) &&
                    verified[Exchange(lease.protocol, ordinal)] === lease.provedOrigin &&
                    observed.add(Exchange(lease.protocol, ordinal))
            } && observed == verified.keys
        leases.clear()
        verified.clear()
        return if (complete) Coverage.COMPLETE else Coverage.UNKNOWN
    }

    companion object {
        internal fun payload(protocol: Protocol, direction: Direction, ordinal: Int): ByteArray {
            require(ordinal in 0..127)
            val index = ordinal.toByte()
            return when (protocol) {
                Protocol.TCP -> byteArrayOf(0x54, 0x43, 0x52, 0x31, index)
                Protocol.UDP -> byteArrayOf(5, 4, 3, 2, index)
                Protocol.DNS -> {
                    val query = byteArrayOf(
                        0, index, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0,
                        7, 101, 120, 97, 109, 112, 108, 101, 4, 116, 101, 115, 116, 0, 0, 1, 0, 1,
                    )
                    if (direction == Direction.REQUEST) query else query.apply {
                        this[2] = 0x81.toByte()
                        this[3] = 0x80.toByte()
                        this[7] = 1
                    } + byteArrayOf(0xc0.toByte(), 12, 0, 1, 0, 1, 0, 0, 0, 60, 0, 4, 192.toByte(), 0, 2, 45)
                }
            }
        }
    }
}
