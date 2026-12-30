package org.adaptivedpi.android.vpn

import android.net.Network
import org.adaptivedpi.android.engine.TcpAdmissionObservation
import android.net.VpnService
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
import java.net.InetSocketAddress
import java.net.Socket
import java.net.URI
import java.security.KeyStore
import java.security.MessageDigest
import java.security.cert.CertificateFactory
import javax.net.ssl.SSLContext
import javax.net.ssl.TrustManagerFactory
import java.util.concurrent.CountDownLatch
import java.util.UUID
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference

/** Синхронизация инструментальных тестов внутри debug-процесса. */
object TransportTestHooks {
    init { System.loadLibrary("adaptive-hev") }

    @Volatile var afterTcpPrepare: ((Socket) -> Unit)? = null
    @Volatile var beforePendingTcpClose: (() -> Unit)? = null
    @Volatile var beforeWorkerRelayClose: (() -> Unit)? = null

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
    suspend fun checkFixtureResource(target: InetAddress, certificateDer: ByteArray, protected: Boolean): Boolean =
        fixtureProbeFailure(probeFixtureResource(target, certificateDer, protected)) == null

    suspend fun fixtureControlFailure(target: InetAddress, certificateDer: ByteArray): String? =
        fixtureProbeFailure(probeFixtureResource(target, certificateDer, protected = false))

    private suspend fun probeFixtureResource(
        target: InetAddress,
        certificateDer: ByteArray,
        protected: Boolean,
    ): List<ProbeResult> {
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
        return ResourceProbe(route, tls.socketFactory, addressAllowed = { it == target })
            .check(uri, hash, onlyAddress = target)
    }

    fun armLongTcpAdmission(session: UUID, socket: Socket, target: InetAddress): (() -> Int)? =
        LongDialProbe.arm(session, socket, target)

    internal fun longTcpAdmissionObserver(session: UUID): (Socket, InetSocketAddress) -> TcpAdmissionObservation? =
        { socket, target -> LongDialProbe.claim(session, socket, target) }

    private val tcpPrepareTrace = AtomicReference<TcpPrepareTrace?>()

    fun observeTcpPrepare(session: UUID, endpoint: InetSocketAddress): TcpPrepareTrace {
        val trace = TcpPrepareTrace(session, endpoint)
        if (!tcpPrepareTrace.compareAndSet(null, trace)) trace.registrationBusy()
        return trace
    }


    fun endTcpPrepareObservation(trace: TcpPrepareTrace) {
        tcpPrepareTrace.compareAndSet(trace, null)
    }

    internal fun tcpPrepareObserver(session: UUID): (InetSocketAddress) -> ((Socket) -> Unit)? =
        { endpoint -> tcpPrepareTrace.get()?.begin(session, endpoint) }

    internal fun tcpRequestObserver(session: UUID): (InetSocketAddress) -> Unit =
        { endpoint -> tcpPrepareTrace.get()?.noteRequest(session, endpoint) }

    internal fun tcpPrepareStage(socket: Socket, stage: TcpPrepareStage) {
        val trace = tcpPrepareTrace.get() ?: return
        runCatching { trace.advance(socket, stage) }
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
    return "stage=${terminal.stage.name} status=${terminal.status.name}"
}
