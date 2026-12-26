package org.adaptivedpi.android.vpn

import android.net.Network
import android.net.VpnService
import android.util.Log
import org.adaptivedpi.android.vpn.analysis.SystemDns
import org.adaptivedpi.android.vpn.diagnostics.PhysicalProbeNetwork
import org.adaptivedpi.android.vpn.diagnostics.ProbeNetwork
import org.adaptivedpi.android.vpn.diagnostics.ProbeStage
import org.adaptivedpi.android.vpn.diagnostics.ProbeStatus
import org.adaptivedpi.android.vpn.diagnostics.ResourceProbe
import org.adaptivedpi.android.vpn.diagnostics.VpnCleanupDetails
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
import java.util.concurrent.CountDownLatch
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

    fun armS1TerminalReceipt(session: UUID): AutoCloseable {
        val owner = "${VpnController.processIdentity}:$session"
        s1TerminalReceiptOwner.set(owner)
        return AutoCloseable { s1TerminalReceiptOwner.compareAndSet(owner, null) }
    }

    fun armC1SnapshotTrace(run: UUID, session: UUID): C1SnapshotTrace? {
        val trace = C1SnapshotTrace(run, session)
        return trace.takeIf { c1SnapshotTrace.compareAndSet(null, trace) }
    }

    fun finishC1SnapshotTrace(trace: C1SnapshotTrace): List<String> {
        c1SnapshotTrace.compareAndSet(trace, null)
        return trace.finish()
    }

    @Volatile private var fixtureRoute: Pair<VpnService, Network>? = null

    internal fun fixtureRouteStarted(service: VpnService, network: Network) {
        fixtureRoute = service to network
    }

    internal fun fixtureRouteEnded(service: VpnService) {
        if (fixtureRoute?.first === service) fixtureRoute = null
    }

    /** Положительный контроль отличается от пробы ровно отсутствием protect и bind. */
    suspend fun checkFixtureResource(target: InetAddress, certificateDer: ByteArray, protected: Boolean): Boolean {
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
        return result.lastOrNull()?.let { it.stage == ProbeStage.CONTENT && it.status == ProbeStatus.OK } == true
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

private val s1TerminalReceiptOwner = AtomicReference<String>()

internal fun recordS1TerminalCleanup(owner: String, details: () -> VpnCleanupDetails?) {
    val armedOwner = s1TerminalReceiptOwner.get() ?: return
    if (owner != armedOwner) return
    runCatching {
        val cleanup = details() ?: return
        val session = cleanup.session ?: return
        if (owner != "${VpnController.processIdentity}:$session" ||
            !s1TerminalReceiptOwner.compareAndSet(armedOwner, null)
        ) return

        Log.i("RelayWaitDiag", "S1_TERMINAL_V1 owner=$owner session=$session terminal=true " +
            "cleanupFailed=${cleanup.incomplete} pendingMask=${cleanup.relay?.pendingMask ?: "unknown"} " +
            "socketConfirmed=${cleanup.sockets?.confirmed ?: "unknown"} " +
            "nativeReleased=${cleanup.nativeReleased ?: "unknown"} tunClosed=${cleanup.tunClosed ?: "unknown"} " +
            "active=${cleanup.activeConnections ?: "unknown"} pending=${cleanup.pendingConnections ?: "unknown"}")
    }
}
