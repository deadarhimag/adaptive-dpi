package org.adaptivedpi.android.vpn

import android.net.Network
import android.net.VpnService
import org.adaptivedpi.android.vpn.diagnostics.VpnCleanupDetails
import java.io.Closeable
import java.net.InetSocketAddress
import java.net.Socket
import java.util.UUID

@Suppress("NOTHING_TO_INLINE", "UNUSED_PARAMETER")
internal object TransportTestHooks {
    internal fun repeatedRelayObserver(session: java.util.UUID): org.adaptivedpi.android.engine.RepeatedRelayObserver? = null
    internal fun repeatedRelayReady(session: java.util.UUID, fixture: java.net.InetAddress, port: Int) = Unit

    inline fun tcpPrepareObserver(session: UUID): ((InetSocketAddress) -> ((Socket) -> Unit)?)? = null
    inline fun tcpRequestObserver(session: UUID): ((InetSocketAddress) -> Unit)? = null
    inline fun tcpPrepareStage(socket: Socket, stage: TcpPrepareStage) = Unit

    inline fun outboundSocketClose(): (Closeable) -> Unit = Closeable::close
    inline fun outboundTcpWriteObserver(session: UUID): ((InetSocketAddress, Socket) -> ((ByteArray, Int, Int) -> Unit)?)? = null
    inline fun recordS1TerminalCleanup(owner: String, cleanup: VpnCleanupDetails) = Unit

    inline fun pendingTcpClosing() = Unit
    inline fun workerRelayClosing() = Unit

    inline fun fixtureRouteStarted(service: VpnService, network: Network) = Unit
    inline fun fixtureRouteEnded(service: VpnService) = Unit

    @Suppress("NOTHING_TO_INLINE", "UNUSED_PARAMETER")
    inline fun tcpPrepared(socket: Socket) = Unit
}
