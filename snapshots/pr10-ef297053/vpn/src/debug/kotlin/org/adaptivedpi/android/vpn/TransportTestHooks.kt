package org.adaptivedpi.android.vpn

import org.adaptivedpi.android.engine.TransportCategory
import org.adaptivedpi.android.engine.TransportCode
import org.adaptivedpi.android.engine.TransportSocketException
import org.adaptivedpi.android.engine.TransportDirection
import org.adaptivedpi.android.engine.TransportFailure
import org.adaptivedpi.android.engine.TransportOperation
import org.adaptivedpi.android.engine.TransportProtocol
import org.adaptivedpi.android.engine.TransportSubsystem
import org.adaptivedpi.android.engine.flow.FlowObserver
import org.adaptivedpi.android.engine.flow.FlowRecord
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.atomic.AtomicInteger
import android.net.Network
import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import org.adaptivedpi.android.engine.TcpAdmissionObservation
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

    external fun beginTunScope(address: ByteArray): Long
    external fun beginBasicTcpScope(address: ByteArray): Long
    external fun finishTunScope(token: Long): LongArray?
    external fun cancelTunScope(token: Long)

    private class FixtureTunWorker(val operation: UUID, val token: Long)
    class FixtureTunIdentity internal constructor(val interfaceName: String, val generation: Any)
    private val fixtureTunWorker = AtomicReference<FixtureTunWorker>()
    private external fun readFixtureTunInterface(token: Long): String?

    internal fun fixtureTunWorkerStarted(operation: UUID, token: Long) {
        fixtureTunWorker.set(FixtureTunWorker(operation, token))
    }

    internal fun fixtureTunWorkerEnded(operation: UUID, token: Long) {
        val worker = fixtureTunWorker.get() ?: return
        if (worker.operation == operation && worker.token == token) fixtureTunWorker.compareAndSet(worker, null)
    }

    fun fixtureTunIdentity(operation: UUID): FixtureTunIdentity? {
        val worker = fixtureTunWorker.get()?.takeIf { it.operation == operation } ?: return null
        val name = readFixtureTunInterface(worker.token)
        return name?.takeIf { fixtureTunWorker.get() === worker }?.let { FixtureTunIdentity(it, worker) }
    }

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
                record(outcome)
            }

            override fun onOutcome(outcome: FlowRecord, epoch: Long) {
                flows.onOutcome(outcome, epoch)
                record(outcome)
            }

            private fun record(outcome: FlowRecord) {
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

        StartupLifecycleProbe.terminal(
            session, !cleanup.incomplete && cleanup.tunClosed == true && cleanup.nativeReleased == true &&
                cleanup.relay?.terminated == true && cleanup.sockets?.confirmed == true &&
                cleanup.activeConnections == 0 && cleanup.pendingConnections == 0,
        )
        runCatching {
            Log.i("RelayWaitDiag", "S1_TERMINAL_V1 owner=$owner session=$session terminal=true " +
                "cleanupFailed=${cleanup.incomplete} pendingMask=${cleanup.relay?.pendingMask ?: "unknown"} " +
                "socketConfirmed=${cleanup.sockets?.confirmed ?: "unknown"} " +
                "nativeReleased=${cleanup.nativeReleased ?: "unknown"} tunClosed=${cleanup.tunClosed ?: "unknown"} " +
                "active=${cleanup.activeConnections ?: "unknown"} pending=${cleanup.pendingConnections ?: "unknown"}")
        }
    }

    internal fun beforeStartupRecheck(session: UUID?) {
        if (StartupLifecycleProbe.consume(session, StartupLifecycleProbe.Fault.RECHECK)) {
            val error = TransportSocketException(TransportCode.NO_PHYSICAL_NETWORK, TransportCategory.UNREACHABLE)
            StartupLifecycleProbe.injected(session, error)
            throw error
        }
    }

    internal fun beforeStartupThread(session: UUID) {
        if (StartupLifecycleProbe.consume(session, StartupLifecycleProbe.Fault.THREAD_LAUNCH)) {
            val error = IllegalStateException("Injected synchronous HEV thread launch failure")
            StartupLifecycleProbe.injected(session, error)
            throw error
        }
    }

    internal fun startupPrimaryFailure(session: UUID, error: Throwable) = StartupLifecycleProbe.primary(session, error)
    internal fun startupThreadStarted(session: UUID) = StartupLifecycleProbe.stage(session, StartupLifecycleProbe.Stage.WORKER)
    internal fun startupAbort(session: UUID) = StartupLifecycleProbe.stage(session, StartupLifecycleProbe.Stage.ABORT)
    internal fun startupFinish(session: UUID) = StartupLifecycleProbe.stage(session, StartupLifecycleProbe.Stage.FINISH)

    internal fun pendingTcpClosing() { beforePendingTcpClose?.invoke() }
    internal fun workerRelayClosing() { beforeWorkerRelayClose?.invoke() }

    @Volatile private var fixtureRoute: Pair<VpnService, Network>? = null
    // Both sides use the main thread in the same process, before starting the startup IO task.
    private var fixtureStartupDefault: Pair<String, Network>? = null

    internal fun recordFixtureStartupDefault(context: Context, owner: String) {
        fixtureStartupDefault = runCatching {
            val connectivity = context.getSystemService(ConnectivityManager::class.java) ?: return@runCatching null
            val candidate = connectivity.activeNetwork ?: return@runCatching null
            val capabilities = connectivity.getNetworkCapabilities(candidate) ?: return@runCatching null
            if (capabilities.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN) &&
                !capabilities.hasTransport(NetworkCapabilities.TRANSPORT_VPN) && connectivity.activeNetwork == candidate
            ) owner to candidate else null
        }.getOrNull()
    }

    internal fun takeFixtureStartupDefault(owner: String): Network? {
        val recorded = fixtureStartupDefault ?: return null
        if (recorded.first != owner) return null
        fixtureStartupDefault = null
        return recorded.second
    }

    internal fun fixtureRouteStarted(service: VpnService, network: Network) {
        fixtureRoute = service to network
    }

    internal fun fixtureRouteEnded(service: VpnService) {
        if (fixtureRoute?.first === service) fixtureRoute = null
    }

    /** Положительный контроль отличается от пробы ровно отсутствием protect и bind. */
    suspend fun checkFixtureResource(target: InetAddress, certificateDer: ByteArray, protected: Boolean): Boolean =
        fixtureResourceFailure(target, certificateDer, protected) == null

    suspend fun fixtureControlFailure(target: InetAddress, certificateDer: ByteArray): String? =
        fixtureResourceFailure(target, certificateDer, protected = false)

    suspend fun fixtureResourceFailure(target: InetAddress, certificateDer: ByteArray, protected: Boolean): String? =
        fixtureProbeFailure(probeFixtureResource(target, certificateDer, protected))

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

    fun armLongTcpAdmission(
        session: UUID, socket: Socket, target: InetAddress, unavailable: ((String) -> Unit)?,
    ): (() -> Int)? = LongDialProbe.arm(session, socket, target, unavailable)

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
