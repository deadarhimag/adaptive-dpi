
package org.adaptivedpi.android.vpn

import org.adaptivedpi.android.engine.TcpAdmissionObservation
import org.adaptivedpi.android.engine.TcpAdmission
import java.net.Inet4Address
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.Socket
import java.util.UUID
import java.util.concurrent.atomic.AtomicReference

internal object LongDialProbe {
    private class Scope(val session: UUID, val generation: Long)
    private val active = AtomicReference<Scope?>()

    private fun address(ip: InetAddress?): Int? = (ip as? Inet4Address)?.address?.fold(0) { result, byte ->
        (result shl 8) or (byte.toInt() and 255)
    }

    fun arm(session: UUID, socket: Socket, target: InetAddress, unavailable: ((String) -> Unit)?): (() -> Int)? {
        val source = InetAddress.getByAddress(byteArrayOf(192.toByte(), 0, 2, 1))
        val targetAddress = address(target)
        if (targetAddress == null) {
            unavailable?.invoke("armUnavailable")
            return null
        }
        val bound = runCatching {
            socket.bind(InetSocketAddress(source, 0))
            socket.isBound && socket.localAddress == source && socket.localPort in 1..65535
        }.getOrDefault(false)
        if (!bound) {
            unavailable?.invoke("bindUnavailable")
            return null
        }
        val generation = runCatching {
            nativeArm(checkNotNull(address(source)), socket.localPort, targetAddress)
        }.getOrDefault(0L)
        if (generation == 0L) {
            unavailable?.invoke("armUnavailable")
            return null
        }
        val scope = Scope(session, generation)
        if (!active.compareAndSet(null, scope)) {
            nativeFinish(generation)
            unavailable?.invoke("armUnavailable")
            return null
        }
        return {
            if (active.compareAndSet(scope, null)) nativeFinish(generation) else 0
        }
    }

    fun claim(session: UUID, socket: Socket, target: InetSocketAddress): TcpAdmissionObservation? {
        val scope = active.get() ?: return null
        if (scope.session != session || socket.isClosed || target.port != 39055) return null
        val local = address(socket.localAddress) ?: return null
        val remote = address(socket.inetAddress) ?: return null
        val destination = address(target.address) ?: return null
        val peer = nativeClaim(scope.generation, local, socket.localPort, remote, socket.port, destination, target.port)
        if (peer == 0L) return null
        return object : TcpAdmissionObservation {
            override fun decided(outcome: TcpAdmission) {
                val result = when (outcome) {
                    TcpAdmission.SOCKET_CREATED -> 1
                    TcpAdmission.SOCKET_LIMIT -> 2
                }
                nativeDecision(scope.generation, peer, result)
            }
            override fun close() = nativeRetire(scope.generation, peer)
        }
    }

    private external fun nativeArm(source: Int, port: Int, target: Int): Long
    private external fun nativeClaim(generation: Long, local: Int, localPort: Int, remote: Int, remotePort: Int,
                                     destination: Int, port: Int): Long
    private external fun nativeDecision(generation: Long, peer: Long, outcome: Int)
    private external fun nativeRetire(generation: Long, peer: Long)
    private external fun nativeFinish(generation: Long): Int
}
