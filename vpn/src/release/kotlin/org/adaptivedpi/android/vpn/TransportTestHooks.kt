package org.adaptivedpi.android.vpn

import android.net.Network
import android.net.VpnService
import org.adaptivedpi.android.engine.OutboundStatistics
import org.adaptivedpi.android.vpn.diagnostics.VpnCleanupDetails
import java.net.Socket

@Suppress("NOTHING_TO_INLINE", "UNUSED_PARAMETER")
internal object TransportTestHooks {
    inline fun pendingTcpClosing() = Unit
    inline fun workerRelayClosing() = Unit

    inline fun fixtureRouteStarted(service: VpnService, network: Network) = Unit
    inline fun fixtureRouteEnded(service: VpnService) = Unit

    @Suppress("NOTHING_TO_INLINE", "UNUSED_PARAMETER")
    inline fun tcpPrepared(socket: Socket) = Unit
}

@Suppress("NOTHING_TO_INLINE", "UNUSED_PARAMETER")
internal inline fun recordS1TerminalCleanup(owner: String, details: () -> VpnCleanupDetails?) = Unit

@Suppress("NOTHING_TO_INLINE", "UNUSED_PARAMETER")
internal inline fun recordC1RawSample(snapshot: TransportSnapshot, stats: OutboundStatistics) = Unit

@Suppress("NOTHING_TO_INLINE", "UNUSED_PARAMETER")
internal inline fun recordC1PublishOffer(snapshot: TransportSnapshot) = Unit

@Suppress("NOTHING_TO_INLINE", "UNUSED_PARAMETER")
internal inline fun recordC1PublishResult(snapshot: TransportSnapshot, isCurrent: () -> Boolean) = Unit
