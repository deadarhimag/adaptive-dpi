package org.adaptivedpi.android.vpn

import java.net.DatagramSocket
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.Socket
import java.net.SocketAddress
import java.util.IdentityHashMap
import java.util.UUID
import org.adaptivedpi.android.engine.RepeatedExchangeCapture
import org.adaptivedpi.android.engine.RepeatedExchangeCapture.Coverage
import org.adaptivedpi.android.engine.RepeatedExchangeCapture.Direction
import org.adaptivedpi.android.engine.RepeatedExchangeCapture.Protocol

internal interface OriginBackend {
    fun arm(epoch: Long, expected: Int, fixture: Int, relay: Int): Boolean
    fun armBasic(epoch: Long, fixture: Int, relay: Int): Boolean = arm(epoch, 1, fixture, relay)
    fun client(epoch: Long, id: Long, protocol: Int, src: Int, sport: Int, dst: Int, dport: Int): Boolean
    fun peer(epoch: Long, peer: Long, command: Int, src: Int, sport: Int, dst: Int, dport: Int): Boolean
    fun bindPeer(epoch: Long, peer: Long): Long
    fun closed(epoch: Long, client: Long)
    fun seal(epoch: Long, clean: Boolean): Boolean
    fun sealBasic(epoch: Long, clean: Boolean): Int = 0
}

internal class RepeatedOriginSession(
    private val session: UUID,
    private val epoch: Long,
    fixture: InetAddress,
    private val ordinals: IntRange,
    relayPort: Int,
    private val backend: OriginBackend = RepeatedOriginNative,
    private val basicTcpPayload: ByteArray? = null,
) {
    private val epochIdentity = Any()
    private val captures = RepeatedExchangeCapture(session, epochIdentity, fixture, ordinals, basicTcpPayload)
    private val expected = if (basicTcpPayload == null) ordinals.count() * Protocol.entries.size else 1
    private val clients = IdentityHashMap<Any, Client>()
    private val peers = IdentityHashMap<Socket, Peer>()
    private var invalid = false
    private var sealed = false
    private val armed = ipv4(fixture)?.let { ip ->
        safe(false) {
            if (basicTcpPayload == null) backend.arm(epoch, expected, ip, relayPort)
            else backend.armBasic(epoch, ip, relayPort)
        }
    } ?: false

    private class Client(
        val id: Long, val socket: Any, val ordinal: Int, val protocol: Protocol, val endpoint: InetSocketAddress,
    ) {
        var closed = false
    }
    private class Peer(val id: Long, val command: Int) {
        var binding: Binding? = null
    }
    private class Binding(val outbound: Any, val client: Client)

    val isArmed: Boolean get() = armed

    private inline fun <T> safe(default: T, block: () -> T): T = runCatching(block).getOrElse { default }

    private fun ipv4(address: InetAddress?): Int? = address?.address
        ?.takeIf { it.size == 4 && !address.isAnyLocalAddress }
        ?.fold(0) { result, byte -> (result shl 8) or (byte.toInt() and 255) }

    @Synchronized
    fun connected(socket: Any, protocol: Protocol, ordinal: Int) {
        if (!armed || invalid || sealed) return
        val endpoints: Pair<SocketAddress?, SocketAddress?> = when (socket) {
            is Socket -> socket.localSocketAddress to socket.remoteSocketAddress
            is DatagramSocket -> socket.localSocketAddress to socket.remoteSocketAddress
            else -> null to null
        }
        val from = endpoints.first as? InetSocketAddress
        val to = endpoints.second as? InetSocketAddress
        val src = ipv4(from?.address)
        val dst = ipv4(to?.address)
        if (from == null || to == null || src == null || dst == null || ordinal !in ordinals ||
            to.port != protocol.port || clients.containsKey(socket) || clients.size == expected ||
            (socket is Socket) != (protocol == Protocol.TCP)) {
            invalid = true
            return
        }
        val id = clients.size.toLong() + 1
        if (!safe(false) {
                backend.client(epoch, id, if (protocol == Protocol.TCP) 1 else 2, src, from.port, dst, to.port)
            }) {
            invalid = true
            return
        }
        clients[socket] = Client(id, socket, ordinal, protocol, to)
    }

    /** The caller invokes this only after successful relay authentication and command parsing. */
    @Synchronized
    fun authenticated(socket: Socket, command: Int) {
        if (!armed || invalid || sealed) return
        val local = socket.localSocketAddress as? InetSocketAddress
        val remote = socket.remoteSocketAddress as? InetSocketAddress
        val src = ipv4(local?.address)
        val dst = ipv4(remote?.address)
        if (local == null || remote == null || src == null || dst == null ||
            command !in setOf(1, 5) || peers.containsKey(socket) || peers.size == expected) {
            invalid = true
            return
        }
        val id = peers.size.toLong() + 1
        if (!safe(false) { backend.peer(epoch, id, command, src, local.port, dst, remote.port) }) {
            invalid = true
            return
        }
        peers[socket] = Peer(id, command)
    }

    @Synchronized
    fun observeAuthenticated(
        peer: Socket, outbound: Any, endpoint: InetSocketAddress, protocol: Protocol,
        direction: Direction, bytes: ByteArray, offset: Int, count: Int,
    ) {
        if (!armed || invalid || sealed) return
        if (!peers.containsKey(peer)) authenticated(peer, if (protocol == Protocol.TCP) 1 else 5)
        postIo(peer, outbound, endpoint, protocol, direction, bytes, offset, count)
    }

    @Synchronized
    fun postIo(
        relayPeer: Socket, outbound: Any, endpoint: InetSocketAddress, protocol: Protocol,
        direction: Direction, bytes: ByteArray, offset: Int, count: Int,
    ) {
        if (!armed || invalid || sealed) return
        val peer = peers[relayPeer]
        if (peer == null || peer.command != (if (protocol == Protocol.TCP) 1 else 5)) {
            invalid = true
            return
        }
        val binding = peer.binding ?: run {
            val id = safe(0L) { backend.bindPeer(epoch, peer.id) }
            val client = clients.values.singleOrNull { it.id == id }
            if (client == null || client.closed) {
                invalid = true
                return
            }
            Binding(outbound, client).also { peer.binding = it }
        }
        if (binding.outbound !== outbound || binding.client.endpoint != endpoint || binding.client.protocol != protocol) {
            invalid = true
            return
        }
        captures.observed(session, epochIdentity, outbound, binding.client.socket, endpoint, protocol,
            direction, bytes, offset, count)
    }

    @Synchronized
    fun verified(socket: Any) {
        if (!armed || invalid || sealed) return
        val client = clients[socket]
        if (client == null) invalid = true
        else captures.verified(client.protocol, client.ordinal, socket)
    }

    @Synchronized
    fun closed(socket: Any) {
        if (!armed || invalid || sealed) return
        val client = clients[socket]
        if (client == null || client.closed) {
            invalid = true
            return
        }
        client.closed = true
        if (!safe(false) {
                backend.closed(epoch, client.id)
                true
            }) invalid = true
    }

    @Synchronized
    fun seal(finalOwner: UUID, cleanStop: Boolean): Coverage {
        if (!armed || sealed) return Coverage.UNKNOWN
        sealed = true
        val clean = !invalid && cleanStop && finalOwner == session
        val owned = safe(false) { backend.seal(epoch, clean) }
        clients.clear()
        peers.clear()
        return captures.seal(finalOwner, epochIdentity, clean && owned)
    }

    @Synchronized
    fun sealBasic(finalOwner: UUID, verifiedEcho: Boolean): BasicTcpRelay {
        if (!armed || sealed || basicTcpPayload == null) return BasicTcpRelay.UNKNOWN
        sealed = true
        val clean = !invalid && verifiedEcho && finalOwner == session
        val native = safe(0) { backend.sealBasic(epoch, clean) }
        val evidence = captures.seal(finalOwner, epochIdentity, clean && native == 1)
        clients.clear()
        peers.clear()
        return when {
            native == 1 && evidence == Coverage.COMPLETE -> BasicTcpRelay.MATCHED
            native == 2 && clean -> BasicTcpRelay.NO_JOIN
            else -> BasicTcpRelay.UNKNOWN
        }
    }
}
