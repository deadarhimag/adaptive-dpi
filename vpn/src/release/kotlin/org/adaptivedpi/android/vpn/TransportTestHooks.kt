package org.adaptivedpi.android.vpn

import android.net.Network
import org.adaptivedpi.android.engine.TcpAdmissionObservation
import android.net.VpnService
import java.net.InetSocketAddress
import java.net.Socket
import java.util.UUID

@Suppress("NOTHING_TO_INLINE", "UNUSED_PARAMETER")
internal object TransportTestHooks {
    inline fun tcpPrepareObserver(session: UUID): ((InetSocketAddress) -> ((Socket) -> Unit)?)? = null
    inline fun tcpRequestObserver(session: UUID): ((InetSocketAddress) -> Unit)? = null
    inline fun tcpPrepareStage(socket: Socket, stage: TcpPrepareStage) = Unit

    inline fun longTcpAdmissionObserver(session: UUID): ((Socket, InetSocketAddress) -> TcpAdmissionObservation?)? = null

    inline fun pendingTcpClosing() = Unit
    inline fun workerRelayClosing() = Unit

    inline fun fixtureRouteStarted(service: VpnService, network: Network) = Unit
    inline fun fixtureRouteEnded(service: VpnService) = Unit

    @Suppress("NOTHING_TO_INLINE", "UNUSED_PARAMETER")
    inline fun tcpPrepared(socket: Socket) = Unit
}
