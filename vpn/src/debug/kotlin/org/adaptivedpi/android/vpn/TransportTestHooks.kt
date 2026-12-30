package org.adaptivedpi.android.vpn

import android.net.Network
import android.net.VpnService
import android.util.Log
import org.adaptivedpi.android.vpn.analysis.SystemDns
import org.adaptivedpi.android.vpn.diagnostics.PhysicalProbeNetwork
import org.adaptivedpi.android.vpn.diagnostics.ProbeNetwork
import org.adaptivedpi.android.vpn.diagnostics.ProbeResult
import org.adaptivedpi.android.vpn.diagnostics.ProbeStage
import org.adaptivedpi.android.vpn.diagnostics.ProbeStatus
import org.adaptivedpi.android.vpn.diagnostics.ResourceProbe
import org.adaptivedpi.android.vpn.diagnostics.VpnCleanupDetails
import java.io.ByteArrayInputStream
import java.io.Closeable
import java.net.Inet4Address
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.Socket
import java.net.URI
import java.nio.ByteBuffer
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
    internal fun repeatedRelayObserver(session: UUID) = RepeatedOriginHooks.observer(session)
    internal fun repeatedRelayReady(session: UUID, fixture: InetAddress, port: Int) =
        RepeatedOriginHooks.ready(session, fixture, port)

    init { System.loadLibrary("adaptive-hev") }

    @Volatile var afterTcpPrepare: ((Socket) -> Unit)? = null
    @Volatile var beforePendingTcpClose: (() -> Unit)? = null
    @Volatile var beforeWorkerRelayClose: (() -> Unit)? = null

    @Volatile var beforeOutboundTcpClose: ((Socket) -> Unit)? = null

    internal fun outboundSocketClose(): (Closeable) -> Unit = { socket ->
        if (socket is Socket) beforeOutboundTcpClose?.invoke(socket)
        socket.close()
    }

    private val d01OwnedWrite = AtomicReference<D01OwnedWriteCapture?>()

    fun armD01OwnedWrite(session: UUID, endpoint: InetSocketAddress, nonce: UUID): D01OwnedWriteCapture {
        val capture = D01OwnedWriteCapture(session, endpoint, nonce) { d01OwnedWrite.compareAndSet(it, null) }
        check(d01OwnedWrite.compareAndSet(null, capture))
        return capture
    }

    internal fun outboundTcpWriteObserver(session: UUID): (InetSocketAddress, Socket) -> ((ByteArray, Int, Int) -> Unit)? =
        { endpoint, socket -> d01OwnedWrite.get()?.observer(session, endpoint, socket) }

    private val s1TerminalReceiptOwner = AtomicReference<String?>()

    fun armS1TerminalReceipt(session: UUID): AutoCloseable {
        val owner = "${VpnController.processIdentity}:$session"
        s1TerminalReceiptOwner.set(owner)
        return AutoCloseable { s1TerminalReceiptOwner.compareAndSet(owner, null) }
    }

    internal fun recordS1TerminalCleanup(owner: String, cleanup: VpnCleanupDetails) {
        val armedOwner = s1TerminalReceiptOwner.get() ?: return
        val session = cleanup.session ?: return
        if (owner != armedOwner || owner != "${VpnController.processIdentity}:$session" ||
            !s1TerminalReceiptOwner.compareAndSet(armedOwner, null)
        ) return

        runCatching {
            Log.i("RelayWaitDiag", "S1_TERMINAL_V1 owner=$owner session=$session terminal=true " +
                "cleanupFailed=${cleanup.incomplete} pendingMask=${cleanup.relay?.pendingMask ?: "unknown"} " +
                "socketConfirmed=${cleanup.sockets?.confirmed ?: "unknown"} " +
                "nativeReleased=${cleanup.nativeReleased ?: "unknown"} tunClosed=${cleanup.tunClosed ?: "unknown"} " +
                "active=${cleanup.activeConnections ?: "unknown"} pending=${cleanup.pendingConnections ?: "unknown"}")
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

/** Debug-only proof of the first S + nonce delivered to a successful write on a single socket. */
class D01OwnedWriteCapture internal constructor(
    private val session: UUID,
    private val endpoint: InetSocketAddress,
    nonce: UUID,
    private val disarm: (D01OwnedWriteCapture) -> Unit,
) : AutoCloseable {
    private val prefix = ByteBuffer.allocate(17).put('S'.code.toByte())
        .putLong(nonce.mostSignificantBits).putLong(nonce.leastSignificantBits).array()
    private val lock = Any()
    private val matchingWrite = CountDownLatch(1)
    private var armed = true
    private var matchingSocket: Socket? = null
    private var matchingWriteAtNanos = 0L
    private var ambiguous = false

    internal fun observer(
        candidateSession: UUID,
        candidateEndpoint: InetSocketAddress,
        socket: Socket,
    ): ((ByteArray, Int, Int) -> Unit)? {
        if (candidateSession != session || candidateEndpoint != endpoint) return null
        var position = 0
        var eligible = true
        return observed@{ bytes, offset, length ->
            synchronized(lock) {
                if (!armed || !eligible) return@observed
                val count = minOf(length, prefix.size - position)
                for (index in 0 until count) {
                    if (bytes[offset + index] != prefix[position + index]) {
                        eligible = false
                        return@observed
                    }
                }
                position += count
                if (position == prefix.size) {
                    eligible = false
                    val previous = matchingSocket
                    if (previous == null) {
                        matchingSocket = socket
                        matchingWriteAtNanos = System.nanoTime()
                        matchingWrite.countDown()
                    } else if (previous !== socket) {
                        ambiguous = true
                    }
                }
            }
        }
    }

    fun finish(deadlineNanos: Long): Socket? {
        val remaining = deadlineNanos - System.nanoTime()
        if (remaining > 0) matchingWrite.await(remaining, TimeUnit.NANOSECONDS)
        return synchronized(lock) {
            if (!armed) return@synchronized null
            disarmCapture()
            matchingSocket.takeIf { !ambiguous && deadlineNanos - matchingWriteAtNanos >= 0 }
        }
    }

    override fun close() = synchronized(lock) {
        if (armed) disarmCapture()
    }

    private fun disarmCapture() {
        armed = false
        disarm(this)
    }
}
