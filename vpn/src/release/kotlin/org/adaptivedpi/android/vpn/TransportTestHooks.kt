package org.adaptivedpi.android.vpn

import android.net.Network
import android.net.VpnService
import org.adaptivedpi.android.engine.TransportFailure
import org.adaptivedpi.android.engine.flow.FlowObserver
import java.net.InetAddress
import java.util.UUID
import java.net.Socket

@Suppress("NOTHING_TO_INLINE", "UNUSED_PARAMETER")
internal object TransportTestHooks {
    inline fun failureRecorded(sessionId: UUID, state: VpnState, failure: TransportFailure) = Unit
    inline fun observeTcpOutcomes(target: InetAddress?, id: UUID, flows: FlowObserver): FlowObserver = flows
    inline fun tcpFirstRead(target: InetAddress?, id: UUID): ((Int, Int) -> Unit)? = null
    inline fun pendingTcpClosing() = Unit
    inline fun workerRelayClosing() = Unit

    inline fun fixtureRouteStarted(service: VpnService, network: Network) = Unit
    inline fun fixtureRouteEnded(service: VpnService) = Unit

    @Suppress("NOTHING_TO_INLINE", "UNUSED_PARAMETER")
    inline fun tcpPrepared(socket: Socket) = Unit
}
