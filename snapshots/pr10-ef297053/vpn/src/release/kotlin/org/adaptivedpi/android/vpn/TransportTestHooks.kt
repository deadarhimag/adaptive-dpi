package org.adaptivedpi.android.vpn

import android.content.Context
import org.adaptivedpi.android.engine.TransportFailure
import org.adaptivedpi.android.engine.flow.FlowObserver
import java.net.InetAddress
import android.net.Network
import org.adaptivedpi.android.engine.TcpAdmissionObservation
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
    inline fun longTcpAdmissionObserver(session: UUID): ((Socket, InetSocketAddress) -> TcpAdmissionObservation?)? = null

    inline fun failureRecorded(sessionId: UUID, state: VpnState, failure: TransportFailure) = Unit

    inline fun observeTcpOutcomes(target: InetAddress?, id: UUID, flows: FlowObserver): FlowObserver = flows
    inline fun tcpFirstRead(target: InetAddress?, id: UUID): ((Int, Int) -> Unit)? = null

    inline fun beforeStartupRecheck(session: UUID?) = Unit
    inline fun beforeStartupThread(session: UUID) = Unit
    inline fun startupPrimaryFailure(session: UUID, error: Throwable) = Unit
    inline fun startupThreadStarted(session: UUID) = Unit
    inline fun startupAbort(session: UUID) = Unit
    inline fun startupFinish(session: UUID) = Unit

    inline fun pendingTcpClosing() = Unit
    inline fun workerRelayClosing() = Unit

    inline fun fixtureRouteStarted(service: VpnService, network: Network) = Unit
    inline fun fixtureRouteEnded(service: VpnService) = Unit
    inline fun fixtureTunWorkerStarted(operation: UUID, token: Long) = Unit
    inline fun fixtureTunWorkerEnded(operation: UUID, token: Long) = Unit
    inline fun recordFixtureStartupDefault(context: Context, owner: String) = Unit
    inline fun takeFixtureStartupDefault(owner: String): Network? = null

    @Suppress("NOTHING_TO_INLINE", "UNUSED_PARAMETER")
    inline fun tcpPrepared(socket: Socket) = Unit
}
