package org.adaptivedpi.android.vpn

import android.net.Network
import android.net.VpnService
import android.util.Log
import org.adaptivedpi.android.engine.TransportCategory
import org.adaptivedpi.android.engine.TransportCode
import org.adaptivedpi.android.engine.TransportDirection
import org.adaptivedpi.android.engine.TransportFailure
import org.adaptivedpi.android.engine.flow.FlowObserver
import org.adaptivedpi.android.engine.flow.FlowRecord
import org.adaptivedpi.android.engine.TransportOperation
import org.adaptivedpi.android.engine.TransportProtocol
import org.adaptivedpi.android.engine.TransportSubsystem
import org.adaptivedpi.android.vpn.analysis.SystemDns
import org.adaptivedpi.android.vpn.diagnostics.PhysicalProbeNetwork
import org.adaptivedpi.android.vpn.diagnostics.ProbeNetwork
import org.adaptivedpi.android.vpn.diagnostics.ProbeResult
import org.adaptivedpi.android.vpn.diagnostics.ProbeStage
import org.adaptivedpi.android.vpn.diagnostics.ProbeStatus
import org.adaptivedpi.android.vpn.diagnostics.ResourceProbe
import java.io.ByteArrayInputStream
import java.net.Inet4Address
import java.net.InetAddress
import java.net.Socket
import java.net.URI
import java.security.KeyStore
import java.security.MessageDigest
import java.security.cert.CertificateFactory
import javax.net.ssl.SSLContext
import javax.net.ssl.TrustManagerFactory
import java.util.UUID
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

/** Синхронизация инструментальных тестов внутри debug-процесса. */
object TransportTestHooks {
    init { System.loadLibrary("adaptive-hev") }

    external fun beginTunScope(address: ByteArray): Long
    external fun finishTunScope(token: Long): LongArray?
    external fun cancelTunScope(token: Long)

    @Volatile var afterTcpPrepare: ((Socket) -> Unit)? = null
    @Volatile var beforePendingTcpClose: (() -> Unit)? = null
    @Volatile var beforeWorkerRelayClose: (() -> Unit)? = null

    data class UdpReceiveFailure(
        val category: String,
        val code: String,
        val errno: Int?,
        val transportState: VpnState,
        val controllerState: VpnState,
    ) {
        fun isStopCancellation() = transportState == VpnState.Stopping && controllerState == VpnState.Stopping &&
            category == TransportCategory.CANCELLED.name &&
            (code == TransportCode.SESSION_CANCELLED.name || code == TransportCode.FLOW_CANCELLED.name)
    }

    @Volatile var onUdpReceiveFailure: ((UUID, Thread, UdpReceiveFailure) -> Unit)? = null

    internal fun failureRecorded(sessionId: UUID, state: VpnState, failure: TransportFailure) {
        val observer = onUdpReceiveFailure ?: return
        val site = failure.site
        if (site.subsystem == TransportSubsystem.UDP && site.operation == TransportOperation.RECEIVE &&
            site.protocol == TransportProtocol.UDP && site.direction == TransportDirection.INBOUND
        ) {
            observer(sessionId, Thread.currentThread(),
                UdpReceiveFailure(failure.category.name, failure.code.name, failure.errno, state, VpnController.state.value))
        }
    }

    // One scoped capture per instrumentation invocation. No Logcat or waits on relay workers.
    @Volatile private var tcpCapture: TcpBoundaryCapture? = null

    class TcpBoundaryCapture internal constructor(internal val scopedApplication: Boolean) {
        private val count = AtomicInteger()
        private val entries = ConcurrentLinkedQueue<String>()

        internal fun add(port: Int, id: UUID, observation: String) {
            if (count.incrementAndGet() <= 384) {
                entries.add("TCP_RELAY session=$id attempt=${port - 39_060} $observation")
            }
        }

        fun observations(): List<String> =
            if (count.get() > 384) listOf("TCP_RELAY_OVERFLOW") else entries.toList()
    }

    fun beginTcpBoundaryCapture(scopedApplication: Boolean = false): TcpBoundaryCapture {
        check(tcpCapture == null)
        return TcpBoundaryCapture(scopedApplication).also { tcpCapture = it }
    }

    fun endTcpBoundaryCapture(capture: TcpBoundaryCapture) {
        check(tcpCapture === capture)
        tcpCapture = null
    }

    internal fun observeTcpOutcomes(target: InetAddress?, id: UUID, flows: FlowObserver): FlowObserver {
        val capture = tcpCapture?.takeIf { target != null || it.scopedApplication } ?: return flows
        return object : FlowObserver by flows {
            override fun onOutcome(outcome: FlowRecord) {
                flows.onOutcome(outcome)
                if (outcome.port !in 39_060..39_187) return
                val failure = outcome.failure
                capture.add(outcome.port, id, "phase=outcome stage=${outcome.stage.name} " +
                    "sent=${outcome.bytesToServer} read=${outcome.bytesFromServer} connectMs=${outcome.connectMillis} " +
                    "category=${failure?.category?.name} code=${failure?.code?.name} errno=${failure?.errno} " +
                    "operation=${failure?.operation?.name}")
            }
        }
    }

    internal fun tcpFirstRead(target: InetAddress?, id: UUID): ((Int, Int) -> Unit)? {
        val capture = tcpCapture?.takeIf { target != null || it.scopedApplication } ?: return null
        return { port, bytes ->
            if (port in 39_060..39_187) capture.add(port, id, "phase=first-read bytes=$bytes")
        }
    }

    internal fun pendingTcpClosing() { beforePendingTcpClose?.invoke() }
    internal fun workerRelayClosing() { beforeWorkerRelayClose?.invoke() }

    @Volatile private var fixtureRoute: Pair<VpnService, Network>? = null

    internal fun fixtureRouteStarted(service: VpnService, network: Network) {
        fixtureRoute = service to network
    }

    internal fun fixtureRouteEnded(service: VpnService) {
        if (fixtureRoute?.first === service) fixtureRoute = null
    }

    /** Положительный контроль отличается от пробы ровно отсутствием protect и bind. */
    suspend fun fixtureResourceFailure(target: InetAddress, certificateDer: ByteArray, protected: Boolean): String? {
        require(target is Inet4Address && target.isSiteLocalAddress)
        val (service, network) = checkNotNull(fixtureRoute)
        val policy = VpnOutboundSocketPolicy(service, network)
        val physical = PhysicalProbeNetwork(SystemDns(network), policy)
        val route = if (protected) physical else object : ProbeNetwork by physical {
            override fun prepare(socket: Socket) = Unit
        }
        val certificate = CertificateFactory.getInstance("X.509").generateCertificate(ByteArrayInputStream(certificateDer))
        val keys = KeyStore.getInstance(KeyStore.getDefaultType()).apply {
            load(null, null)
            setCertificateEntry("fixture", certificate)
        }
        val trust = TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm()).apply { init(keys) }
        val tls = SSLContext.getInstance("TLS").apply { init(null, trust.trustManagers, null) }
        val body = "adaptive-tun-https\n".toByteArray()
        val hash = MessageDigest.getInstance("SHA-256").digest(body).joinToString("") { "%02x".format(it.toInt() and 255) }
        val uri = URI("https", null, target.hostAddress, 39054, "/probe", null, null)
        val result = ResourceProbe(route, tls.socketFactory, addressAllowed = { it == target })
            .check(uri, hash, onlyAddress = target)
        val failure = fixtureProbeFailure(result)
        if (failure != null) {
            val mode = if (protected) "protected" else "control"
            Log.i("TunTransportTest", "HTTPS_FIXTURE_PROBE mode=$mode $failure")
        }
        return failure
    }

    internal fun tcpPrepared(socket: Socket) {
        afterTcpPrepare?.invoke(socket)
    }

    fun holdNativePollLock(entered: CountDownLatch, release: CountDownLatch) =
        withNativePollLock(Runnable {
            entered.countDown()
            check(release.await(15, TimeUnit.SECONDS)) { "Тест не освободил native mutex за 15 секунд" }
        })

    private external fun withNativePollLock(action: Runnable)
}

internal fun fixtureProbeFailure(results: List<ProbeResult>): String? {
    val terminal = results.lastOrNull() ?: return "stage=NONE status=NO_RESULT"
    if (terminal.stage == ProbeStage.CONTENT && terminal.status == ProbeStatus.OK) return null
    return buildString {
        append("stage=${terminal.stage.name} status=${terminal.status.name}")
        terminal.httpStatus?.let { append(" httpStatus=$it") }
        terminal.errno?.let { append(" errno=$it") }
    }
}
