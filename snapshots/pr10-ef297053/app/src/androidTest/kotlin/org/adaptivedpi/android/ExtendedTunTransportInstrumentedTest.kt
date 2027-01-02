package org.adaptivedpi.android

import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.VpnService
import android.os.ParcelFileDescriptor
import android.os.SystemClock
import android.system.ErrnoException
import android.system.Os
import android.system.OsConstants
import android.util.Log
import androidx.test.core.app.ActivityScenario
import androidx.test.platform.app.InstrumentationRegistry
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.filterNotNull
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.adaptivedpi.android.vpn.ExperimentalTarget
import org.adaptivedpi.android.vpn.TcpPrepareTrace
import org.adaptivedpi.android.vpn.TransportSnapshot
import org.adaptivedpi.android.vpn.TransportTestHooks
import org.adaptivedpi.android.vpn.VpnController
import org.adaptivedpi.android.vpn.VpnState
import org.adaptivedpi.android.vpn.diagnostics.TransportDiagnostics
import org.adaptivedpi.android.vpn.diagnostics.VpnEventHistory
import org.adaptivedpi.android.vpn.diagnostics.VpnEventType
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.DataInputStream
import java.io.DataOutputStream
import java.io.EOFException
import java.io.File
import java.io.IOException
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetSocketAddress
import java.net.Proxy
import java.net.Socket
import java.net.SocketException
import java.net.SocketTimeoutException
import java.util.UUID
import java.util.concurrent.CompletableFuture
import java.util.concurrent.CountDownLatch
import java.util.concurrent.ExecutionException
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.TimeoutException
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicReference
import java.util.concurrent.atomic.AtomicReferenceArray

private val transportStopSite = Regex(
    """(TUN|HEV|TCP|UDP|DNS|SOCKET|LIFECYCLE) / (INIT|RUN|ACCEPT|AUTHENTICATE|CONNECT|PROTECT|BIND|READ|WRITE|SEND|RECEIVE|RESOLVE|CLOSE|STOP|SCHEDULE|SHUTDOWN_OUTPUT) / (.+)""",
)
private val transportStopCategory = Regex(
    """[^()]+ \((TIMEOUT|REFUSED|RESET|CLOSED|UNREACHABLE|DNS|CANCELLED|BACKPRESSURE|LIMIT|PROTECTION|SOCKET_SETUP|TUN_IO|HEV_INIT|RELAY_PROTOCOL|CLEANUP|INTERNAL|UNKNOWN), (EXPECTED|UNEXPECTED|UNKNOWN)\)""",
)
private val transportStopCode = Regex(
    """(?:errno=(?:[A-Z][A-Z0-9_]*|-?[0-9]+) \(-?[0-9]+\)(?:, ([A-Za-z_][A-Za-z0-9_]*))?(?:, result=-?[0-9]+)?|([A-Za-z_][A-Za-z0-9_]*)(?: \(-?[0-9]+\))?(?:, errno=unknown)?)""",
)

private val transportStopCodeLabels = setOf(
    "unknown", "SocketTimeoutException", "PortUnreachableException", "NoRouteToHostException",
    "UnknownHostException", "EOFException", "RELAY_PROTOCOL", "CANCELLED",
    "NO_PHYSICAL_NETWORK", "SOCKET_LIMIT", "DATAGRAM_LIMIT", "PROTECT_REJECTED",
    "SESSION_LIMIT", "WORKER_REJECTED", "TUN_READ", "TUN_WRITE",
    "TUN_BUFFER", "HEV_RESERVE", "HEV_CONFIG", "HEV_LOGGER",
    "HEV_TASKS", "HEV_TUN_INIT", "HEV_LOOP", "HEV_READY_TIMEOUT",
    "RELAY_STOP", "UNEXPECTED_EXIT", "NETWORK_CHANGED", "NETWORK_LOST",
    "VPN_PERMISSION_REVOKED", "IPV4_DNS_UNAVAILABLE", "FLOW_CANCELLED", "SESSION_CANCELLED",
    "NETWORK_CANCELLED", "PEER_EOF", "SocketException", "IOException",
    "RELAY_DRAINING", "TUN_DRAINING",
)

private fun stopUdpJournalMarker(entries: List<String>, dropped: Boolean, storageError: Boolean): String? {
    var receive = false
    var expected = false
    var cancelOther = false
    var timeout = false
    var other = false
    for (entry in entries) {
        val fields = entry.split(" · ")
        if (fields.size != 8) return null
        val site = transportStopSite.matchEntire(fields[2]) ?: return null
        if (site.groupValues[1] != "UDP" || site.groupValues[2] != "RECEIVE") continue
        val category = transportStopCategory.matchEntire(fields[3]) ?: return null
        val code = transportStopCode.matchEntire(site.groupValues[3]) ?: return null
        val name = category.groupValues[1]
        val disposition = when (name) {
            "TIMEOUT", "REFUSED", "RESET", "CLOSED", "UNREACHABLE", "DNS", "CANCELLED", "BACKPRESSURE" -> "EXPECTED"
            "UNKNOWN" -> "UNKNOWN"
            else -> "UNEXPECTED"
        }
        if (category.groupValues[2] != disposition) return null
        val label = code.groups[1]?.value ?: code.groups[2]?.value
        if (label != null && label !in transportStopCodeLabels) return null
        receive = true
        when (name) {
            "CANCELLED" -> {
                if (label == "SESSION_CANCELLED" || label == "FLOW_CANCELLED") {
                    expected = true
                } else {
                    cancelOther = true
                }
            }
            "TIMEOUT" -> timeout = true
            else -> other = true
        }
    }
    return "udpStop phase=journal receive=$receive expected=$expected cancelOther=$cancelOther " +
        "timeout=$timeout other=$other dropped=$dropped storageError=$storageError"
}

private class PreflightReceiverWaitEvidence(message: String) : Exception(message, null, false, false)

private class LongDialAdmissionEvidence(message: String) : Exception(message, null, false, false)

private class PrepareWaitEvidence(message: String) : Exception(message, null, false, false)
private class PrepareIngressEvidence(message: String) : Exception(message, null, false, false)

private class UdpStopJournalEvidence(projected: Boolean) :
    Exception(if (projected) "projection=projected" else "projection=rejected", null, false, false)

class ExtendedTunTransportInstrumentedTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val target = checkNotNull(InstrumentationRegistry.getArguments().getString("transportTarget"))
    private val ip = checkNotNull(ExperimentalTarget.parse(target))
    private val connectivity = checkNotNull(instrumentation.targetContext.getSystemService(ConnectivityManager::class.java))
    private val fixture = TunTransportInstrumentedTest()

    @Test(timeout = 120_000)
    fun tcpDownloadSurvivesSeventySecondsThroughTun() {
        val progress = TcpDownloadProgress()
        try {
            // A Stop failure must not replace the download failure.
            withSession(cleanupFailurePolicy = CleanupFailurePolicy.SUPPRESS_CLEANUP) {
                progress.observe {
                    val before = snapshot()
                    stage = TcpDownloadStage.connect
                    connect(LONG_TCP, onConnectFailure = { error ->
                        recordTcpDownloadPhase(error, TcpDownloadPhase.connect)
                    }).use { socket ->
                        stage = TcpDownloadStage.commandWrite
                        writeTcpDownloadCommand(socket)
                        val started = SystemClock.elapsedRealtime()
                        stage = TcpDownloadStage.readFrame
                        val input = DataInputStream(socket.getInputStream())
                        repeat(SAMPLES) { sample ->
                            stage = TcpDownloadStage.readFrame
                            val value = readTcpDownloadFrame(input, sample)
                            stage = TcpDownloadStage.checkFrame
                            assertEquals("Порядок данных загрузки", sample, value)
                            verified = sample + 1
                        }
                        stage = TcpDownloadStage.duration
                        val elapsed = SystemClock.elapsedRealtime() - started
                        assertTrue("Данные должны продолжаться после 60 с, получено за $elapsed мс", elapsed >= 65_000)
                        Log.i(TAG, "Загрузка TCP: $elapsed мс, сверены $SAMPLES контрольных чисел")
                        stage = TcpDownloadStage.close
                    }
                    stage = TcpDownloadStage.counters
                    verifyCounters(before, 1, SAMPLES * 4)
                }
            }
        } finally {
            progress.attach()
        }
    }

    @Test(timeout = 120_000)
    fun tcpUploadSurvivesSeventySecondsThroughTun() = withSession {
        val before = snapshot()
        connect(LONG_TCP).use { socket ->
            val output = DataOutputStream(socket.getOutputStream())
            output.write('U'.code)
            val started = SystemClock.elapsedRealtime()
            runBlocking {
                repeat(SAMPLES) { sample ->
                    val scheduled = started + sample * 250L
                    delay((scheduled - SystemClock.elapsedRealtime()).coerceAtLeast(0))
                    try {
                        output.writeInt(sample)
                    } catch (error: IOException) {
                        Log.e(TAG, "tcpUpload phase=writeInt failedOrdinal=${sample + 1} completedWrites=$sample")
                        throw error
                    }
                }
            }
            val elapsed = SystemClock.elapsedRealtime() - started
            assertTrue(elapsed >= 65_000)
            Log.i(TAG, "Отправка TCP: $elapsed мс, переданы $SAMPLES контрольных чисел")
            val response = ByteArray(2).also { DataInputStream(socket.getInputStream()).readFully(it) }
            assertEquals("Сервер сверил все данные отправки", "OK", response.decodeToString())
        }
        verifyCounters(before, 1 + SAMPLES * 4, 2)
    }

    @Test(timeout = 120_000)
    fun fullyIdleTcpClosesThroughTunAndReleasesTheConnection() {
        val qualification = InstrumentationRegistry.getArguments().getString("longDialQualification")
            ?.takeIf { it.matches(Regex("[0-9a-f]{32}")) }
        var finish: (() -> Int)? = null
        var qualificationOutcome: String? = null
        val onConnected: ((() -> Int) -> Unit)? = qualification?.let { { snapshot -> finish = snapshot } }
        val onUnavailable: ((String) -> Unit)? = qualification?.let { { outcome -> qualificationOutcome = outcome } }
        val session = withSession(fullyIdleTcp = true, cleanupFailurePolicy = CleanupFailurePolicy.KEEP_PRIMARY) { session ->
            val before = snapshot()
            observeFullyIdleTcpOperation(FullyIdleTcpOperation.DIAL) {
                connect(
                    LONG_TCP, readTimeout = 80_000, longDialSession = session,
                    onLongDialConnected = onConnected,
                    onLongDialUnavailable = onUnavailable,
                    onConnectFailure = { error -> recordTcpConnectFailure(error, error, "scenario=fullyIdleTcp") },
                )
            }.use { socket ->
                try {
                    observeFullyIdleTcpOperation(FullyIdleTcpOperation.ECHO) {
                        socket.getOutputStream().write('I'.code)
                        assertEquals('I'.code, socket.getInputStream().read())
                    }
                } finally {
                    val snapshot = finish
                    finish = null
                    if (snapshot != null) {
                        qualificationOutcome = when (runCatching(snapshot).getOrNull()) {
                            1 -> "socketCreated"
                            0 -> "admissionUnconfirmed"
                            else -> "unknown"
                        }
                    }
                }
                observeSessionTimeout(null, "idleCounters", fullyIdleTcp = true) { verifyCounters(before, 1, 1) }
                val started = SystemClock.elapsedRealtime()
                observeFullyIdleTcpOperation(FullyIdleTcpOperation.IDLE_READ) {
                    try {
                        assertEquals(-1, socket.getInputStream().read())
                    } catch (_: SocketException) {
                        // Android может вернуть RST. Отдельно подтверждаем закрытие исходящего сокета.
                    }
                }
                val elapsed = SystemClock.elapsedRealtime() - started
                observeFullyIdleTcpOperation(FullyIdleTcpOperation.IDLE_WINDOW) {
                    assertTrue("Простой закрыл TCP через $elapsed мс", elapsed in 55_000..80_000)
                }
                observeSessionTimeout(null, "idleReleased", fullyIdleTcp = true) {
                    awaitSnapshot { it.sessionId == session && it.openedTcp > before.openedTcp && it.connections == 0 }
                }
                Log.i(TAG, "Idle TCP: $elapsed мс, исходящий сокет закрыт")
            }
            session
        }
        val timeouts = observeSessionTimeout(null, "finishedJournal", fullyIdleTcp = true) {
            awaitTransportJournal(session)
        }.filter { it.contains("TIMEOUT") || it.contains("SocketTimeoutException") }
        Log.i(TAG, "Idle TCP: записей о тайм-ауте " + timeouts.size)
        if (qualification != null) qualificationOutcome?.let { outcome ->
            runCatching { Log.e("LongDialQual47", "longDialQualification nonce=$qualification outcome=$outcome") }
        }
    }

    @Test(timeout = 55_000)
    fun stopClosesTcpHeldInPrepareBeforeServerAccepts() {
        val configuredPort = InstrumentationRegistry.getArguments().getString("heldTcpPort")
        val heldPort = if (configuredPort == null) PREPARE_TCP else {
            checkNotNull(configuredPort.toIntOrNull()?.takeIf {
                it in 1024..65_535 && it !in 39_052..39_058 && it.toString() == configuredPort
            }) { "Стенд передал недопустимый порт сценария held TCP." }
        }
        val acceptedBefore = acceptedByFixture()
        val session = withSession { session ->
            val trace = TransportTestHooks.observeTcpPrepare(session, InetSocketAddress(ip, heldPort))
            try {
                raceStopWithTcp(heldPort, holdPreparation = true, trace = trace)
                session
            } finally {
                TransportTestHooks.endTcpPrepareObservation(trace)
            }
        }
        assertEquals("Сервер не должен принять TCP, остановленный в prepare", acceptedBefore, acceptedByFixture())
        assertTrue(awaitTransportJournal(session).any { it.contains("SESSION_CANCELLED") })
    }

    @Test(timeout = 55_000)
    fun stopCancelsAnAlreadyBlockingSystemConnect() {
        val session = withSession { raceStopWithTcp(BLOCKED_TCP, holdPreparation = false); it }
        assertTrue(awaitTransportJournal(session).any { it.contains("SESSION_CANCELLED") })
    }

    @Test(timeout = 60_000)
    fun delayedNativePollWarnsAndStopKeepsResourcesUntilMutexReturns() = withActivity { activity ->
        val session = start(activity)
        val entered = CountDownLatch(1)
        val release = CountDownLatch(1)
        val executor = Executors.newSingleThreadExecutor()
        val hold = executor.submit { TransportTestHooks.holdNativePollLock(entered, release) }
        try {
            assertTrue("Native mutex не захвачен", entered.await(3, TimeUnit.SECONDS))
            runBlocking {
                withTimeout(8_000) {
                    VpnEventHistory.state.first { history ->
                        history.entries.any { it.sessionId == session && it.type == VpnEventType.TransportPollDelayed }
                    }
                }
            }
            assertEquals(VpnState.EngineRunning, VpnController.state.value)
            assertFalse(hold.isDone)
            requestStop()
            awaitState(VpnState.Stopping)
            runBlocking { withTimeout(7_000) { VpnController.cleanupDelay.first { it != null } } }
            assertFalse(VpnController.state.value.canStart)
            assertEquals(session, VpnController.currentSessionId)
            assertFalse(hold.isDone)
            fixture.assertOnlyFixtureRoute(connectivity, ip)
        } finally {
            release.countDown()
            try {
                hold.get(4, TimeUnit.SECONDS)
            } finally {
                executor.shutdownNow()
                assertTrue(executor.awaitTermination(2, TimeUnit.SECONDS))
                stop()
            }
        }
        assertEquals(1, VpnEventHistory.state.value.entries.count { it.sessionId == session && it.type == VpnEventType.TransportPollDelayed })
        assertTrue(session != start(activity))
        stop()
    }

    @Test(timeout = 60_000)
    fun blockedSocketCleanupDoesNotHoldVpnRouteOrAdmitAnotherSession() = withActivity { activity ->
        val session = start(activity)
        val release = CountDownLatch(1)
        val pendingClose = CountDownLatch(1)
        val relayClose = CountDownLatch(1)
        val gateExpired = AtomicBoolean()
        fun hold(entered: CountDownLatch) {
            entered.countDown()
            if (!release.await(25, TimeUnit.SECONDS)) gateExpired.set(true)
        }
        TransportTestHooks.beforePendingTcpClose = { hold(pendingClose) }
        TransportTestHooks.beforeWorkerRelayClose = { hold(relayClose) }
        try {
            requestStop()
            assertTrue("Команда Stop не дошла до очистки сокетов", pendingClose.await(4, TimeUnit.SECONDS))
            assertTrue("HEV должен выйти до освобождения внешних сокетов", relayClose.await(4, TimeUnit.SECONDS))
            runBlocking {
                withTimeout(6_000) {
                    while (connectivity.allNetworks.any {
                            connectivity.getNetworkCapabilities(it)?.hasTransport(NetworkCapabilities.TRANSPORT_VPN) == true
                        }) delay(50)
                }
                withTimeout(7_000) { VpnController.cleanupDelay.first { it != null } }
            }
            assertEquals(VpnState.Stopping, VpnController.state.value)
            assertFalse(VpnController.state.value.canStart)
            acceptedByFixture()
            activity.onActivity { assertNull(VpnController.requestStart(it, target)) }
            assertEquals(session, VpnController.currentSessionId)
            assertFalse("Очистка должна оставаться заблокированной", gateExpired.get())
        } finally {
            TransportTestHooks.beforePendingTcpClose = null
            TransportTestHooks.beforeWorkerRelayClose = null
            release.countDown()
            stop()
        }
        assertTrue(session != start(activity))
        stop()
    }

    internal fun verifyOutboundRetryBlocksStartUntilSocketRelease() = withActivity { activity ->
        val session = start(activity)
        val retryEntered = CountDownLatch(1)
        val allowRetry = CountDownLatch(1)
        val gateExpired = AtomicBoolean()
        val attempts = AtomicInteger()
        val firstCloseState = AtomicReference<VpnState>()

        TransportTestHooks.armS1TerminalReceipt(session).use {
            try {
                withOwnedEcho(session) { outbound ->
                    TransportTestHooks.beforeOutboundTcpClose = close@{ candidate ->
                        if (candidate !== outbound) return@close
                        when (attempts.incrementAndGet()) {
                            1 -> {
                                firstCloseState.set(VpnController.state.value)
                                throw IOException("D01: временный отказ до закрытия исходящего сокета")
                            }
                            2 -> {
                                retryEntered.countDown()
                                if (!allowRetry.await(8, TimeUnit.SECONDS)) gateExpired.set(true)
                            }
                        }
                    }
                    requestStop()
                    try {
                        // Второй вызов достижим только из сохранённого неподтверждённого close.
                        assertTrue(retryEntered.await(5, TimeUnit.SECONDS))
                        assertEquals(VpnState.Stopping, firstCloseState.get())
                        assertFalse(outbound.isClosed)
                        activity.onActivity {
                            assertEquals(VpnState.Stopping, VpnController.state.value)
                            assertEquals(session, VpnController.currentSessionId)
                            assertNull(VpnController.requestStart(it, target))
                            assertEquals(session, VpnController.currentSessionId)
                            assertEquals(VpnState.Stopping, VpnController.state.value)
                        }
                        assertFalse(gateExpired.get())
                        Log.i(TAG, "D01_RETRY_HELD session=$session outboundLocalPort=${outbound.localPort} attempts=2")
                    } finally {
                        allowRetry.countDown()
                    }
                    stop()
                    assertFalse(gateExpired.get())
                    assertEquals(2, attempts.get())
                    assertTrue(outbound.isClosed)
                    assertEquals(VpnState.Idle, VpnController.state.value)
                    assertFalse(VpnController.resourcesBlocked.value)
                    assertEquals(session, snapshot().sessionId)
                    TransportTestHooks.beforeOutboundTcpClose = null

                    val next = start(activity)
                    assertTrue(session != next)
                    withOwnedEcho(next) { nextOutbound ->
                        assertTrue(outbound !== nextOutbound)
                        assertTrue(outbound.isClosed)
                        Log.i(TAG, "D01_NEXT_EXCHANGE previous=$session session=$next")
                    }
                    stop()
                }
            } finally {
                allowRetry.countDown()
                TransportTestHooks.beforeOutboundTcpClose = null
            }
        }
    }

    private fun withOwnedEcho(session: UUID, block: (Socket) -> Unit) {
        val nonce = UUID.randomUUID()
        val capture = TransportTestHooks.armD01OwnedWrite(session, InetSocketAddress(ip, LONG_TCP), nonce)
        capture.use {
            connect(LONG_TCP, readTimeout = D01_ECHO_TIMEOUT_MILLIS).use { client ->
                val deadline = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(D01_ECHO_TIMEOUT_MILLIS.toLong())
                exchange(client, nonce)
                val outbound = checkNotNull(capture.finish(deadline)) {
                    "D01 echo nonce must be written by one outbound socket within the echo budget"
                }
                assertTrue(outbound.isConnected)
                assertFalse(outbound.isClosed)
                assertEquals(session, VpnController.currentSessionId)
                Log.i(TAG, "D01_OWNED_ECHO session=$session nonce=$nonce outboundLocalPort=${outbound.localPort} binding=outboundWrite")
                block(outbound)
            }
        }
    }

    private fun exchange(socket: Socket, nonce: UUID) {
        val packet = java.nio.ByteBuffer.allocate(16)
            .putLong(nonce.mostSignificantBits).putLong(nonce.leastSignificantBits).array()
        socket.getOutputStream().write(byteArrayOf('S'.code.toByte()) + packet)
        val reply = ByteArray(packet.size)
        DataInputStream(socket.getInputStream()).readFully(reply)
        assertTrue(packet.contentEquals(reply))
    }

    @Test(timeout = 180_000)
    fun repeatedSessionsCarryTcpUdpAndDnsWithoutAccumulatingResources() {
        val args = InstrumentationRegistry.getArguments()
        val pairTcpRead = args.getString("pairTcpRead") == "true"
        val traceReset = args.getString("traceTcpReadReset") == "true"
        require(!traceReset || (!pairTcpRead && args.getString("repeatedOrigin") != "true"))
        val capture = if (traceReset) TransportTestHooks.beginTcpBoundaryCapture() else null
        try {
            runRepeatedSessions(pairTcpRead, traceReset)
        } finally {
            if (capture != null) {
                TransportTestHooks.endTcpBoundaryCapture(capture)
                capture.observations().forEach { Log.i(TAG, it) }
            }
        }
    }

    private fun runRepeatedSessions(pairTcpRead: Boolean, traceReset: Boolean) {
        withActivity(timeoutIteration = "activity") { activity ->
            val pool = Executors.newFixedThreadPool(4)
            try {
                stopWhileUdpResponseIsWaiting(activity)
                repeat(TCP_WARMUP_SESSIONS) { iteration ->
                    exerciseSession(
                        activity, pool, exchangesPerWorker = 1, counterCheck = "warmup/${iteration + 1}",
                        firstTcpReadAttempt = (TCP_WORKERS * iteration).takeIf { pairTcpRead },
                        traceReset = traceReset,
                    )
                }
                val baseline = resources()
                assertEquals(0, baseline.transportThreads)
                repeat(10) { iteration ->
                    val counterCheck = "measured/${iteration + 1}"
                    exerciseSession(
                        activity, pool, exchangesPerWorker = 3, counterCheck = counterCheck,
                        firstTcpReadAttempt = (TCP_WORKERS * (TCP_WARMUP_SESSIONS + 3 * iteration))
                            .takeIf { pairTcpRead },
                        traceReset = traceReset,
                    )
                    observeSessionTimeout(counterCheck, "resourceSettle") {
                        awaitCondition(5_000) {
                            val now = resources()
                            now.transportThreads == 0 && now.sockets <= baseline.sockets + 1 &&
                                now.tun <= baseline.tun && now.total <= baseline.total + 4
                        }
                    }
                }
                Log.i(TAG, "10 сеансов, по 120 TCP, UDP и DNS обменов. Ресурсы $baseline → " + resources())
            } finally {
                pool.shutdownNow()
                assertTrue(pool.awaitTermination(10, TimeUnit.SECONDS))
            }
        }
    }

    private fun stopWhileUdpResponseIsWaiting(activity: ActivityScenario<TransportTestActivity>) {
        val iteration = "preflight"
        val session = start(activity, timeoutIteration = iteration)
        val responseWorker = AtomicReference<Thread>()
        val receiveFailure = AtomicReference<TransportTestHooks.UdpReceiveFailure>()
        TransportTestHooks.onUdpReceiveFailure = { id, worker, failure ->
            if (id == session && worker === responseWorker.get()) {
                receiveFailure.compareAndSet(null, failure)
            }
        }
        try {
            verifyUdpStop(session, iteration, responseWorker, receiveFailure)
        } finally {
            TransportTestHooks.onUdpReceiveFailure = null
        }
    }

    private fun verifyUdpStop(
        session: UUID,
        iteration: String,
        responseWorker: AtomicReference<Thread>,
        receiveFailure: AtomicReference<TransportTestHooks.UdpReceiveFailure>,
    ) {
        DatagramSocket().use { socket ->
            socket.soTimeout = 5_000
            // Отправляем вторую датаграмму, пока поток ответа ждёт на том же сокете.
            for ((index, value) in listOf(42.toByte(), 43.toByte()).withIndex()) {
                val payload = byteArrayOf(value)
                socket.send(DatagramPacket(payload, payload.size, ip, UDP_ECHO))
                val reply = DatagramPacket(ByteArray(8), 8)
                socket.receive(reply)
                assertEquals(1, reply.length)
                assertEquals(value, reply.data[reply.offset])

                var sawWorker = false
                var sawReceive = false
                var sawWait = false
                observeSessionTimeout(iteration, "preflightReceiverWait") {
                    try {
                        awaitCondition(5_000) {
                            val waitingWorkers = Thread.getAllStackTraces().entries.filter { (thread, stack) ->
                                if (!thread.name.startsWith("HEV response ")) return@filter false
                                sawWorker = true
                                val waiting = stack.any { it.methodName.startsWith("poll") || it.methodName == "recvfrom" }
                                val receiving = stack.any {
                                    it.className.endsWith("OutboundTransport\$UdpConnection") && it.methodName == "receive"
                                }
                                sawWait = sawWait || waiting
                                sawReceive = sawReceive || receiving
                                waiting && receiving
                            }
                            if (index == 0) {
                                waitingWorkers.isNotEmpty()
                            } else {
                                val worker = waitingWorkers.singleOrNull()?.key
                                if (worker != null) responseWorker.set(worker)
                                worker != null
                            }
                        }
                    } catch (error: TimeoutCancellationException) {
                        runCatching {
                            error.addSuppressed(PreflightReceiverWaitEvidence(
                                "reply=${index + 1} worker=$sawWorker receive=$sawReceive wait=$sawWait",
                            ))
                        }
                        throw error
                    }
                }
            }
            observeSessionTimeout(iteration, "preflightSnapshot") {
                awaitSnapshot { it.sessionId == session && it.openedUdp == 1L }
            }
            stop(timeoutIteration = iteration)
            val stopped = snapshot()
            assertEquals(session, stopped.sessionId)
            assertEquals(1L, stopped.closedUdp)
        }
        val finalView = observeSessionTimeout(iteration, "preflightJournal") {
            awaitFinishedTransportJournal(session)
        }
        val sessionEntries = finalView.entries.filter { it.sessionId == session }
        val journal = sessionEntries.map { it.text() }
        // Нативное завершение HEV может закрыть поток до вызова relay.close().
        val expectedCancellation = journal.any {
            it.contains("UDP / RECEIVE /") && it.contains("(CANCELLED, EXPECTED)") &&
                (it.contains("SESSION_CANCELLED") || it.contains("FLOW_CANCELLED"))
        }
        var projected: Boolean? = null
        if (!expectedCancellation) {
            runCatching {
                val marker = stopUdpJournalMarker(journal, (finalView.session?.dropped ?: 0L) > 0L, finalView.storageError)
                projected = marker != null
                marker?.let { Log.e(TAG, it) }
            }
        }
        try {
            assertTrue("Ожидалась отмена UDP RECEIVE при Stop. Журнал: $journal", expectedCancellation)
        } catch (failure: AssertionError) {
            runCatching { projected?.let { failure.addSuppressed(UdpStopJournalEvidence(it)) } }
            throw failure
        }
        val waitingWorker = checkNotNull(responseWorker.get())
        observeSessionTimeout(iteration, "preflightReceiverReleased") {
            awaitCondition(5_000) { !waitingWorker.isAlive }
        }
        val failure = receiveFailure.get()
        assertTrue(
            "Ожидалась отмена UDP RECEIVE при Stop для ожидавшего потока. Исход: ${failure ?: "нет записи"}",
            failure?.isStopCancellation() == true,
        )
        Log.i(TAG, "UDP: Stop завершил активное ожидание ответа, соединения освобождены")
    }

    private fun exerciseSession(
        activity: ActivityScenario<TransportTestActivity>,
        pool: ExecutorService,
        exchangesPerWorker: Int,
        counterCheck: String,
        firstTcpReadAttempt: Int?,
        traceReset: Boolean,
    ) {
        val originSession = start(activity, timeoutIteration = counterCheck)
        val args = InstrumentationRegistry.getArguments()
        val originSlot = args.getString("repeatedOriginSlot")?.takeIf { it.matches(Regex("[0-9a-f]{32}")) }
        val requestedOrigin = args.getString("repeatedOrigin") == "true" && originSlot != null
        val firstOrdinal = if (counterCheck.startsWith("warmup/")) {
            TCP_WORKERS * (counterCheck.substringAfter('/').toInt() - 1)
        } else {
            TCP_WORKERS * (TCP_WARMUP_SESSIONS + exchangesPerWorker * (counterCheck.substringAfter('/').toInt() - 1))
        }
        var originArmed = false
        var counterTimeout: CounterTimeoutFinalization? = null
        try {
            val before = snapshot()
            originArmed = requestedOrigin && before.sessionId == originSession && runCatching {
                org.adaptivedpi.android.vpn.RepeatedOriginHooks.begin(originSession, firstOrdinal until firstOrdinal + TCP_WORKERS * exchangesPerWorker)
            }.getOrDefault(false)
            val measured = counterCheck.startsWith("measured/")
            val tcpFailures = AtomicReferenceArray<TcpWorkerFailure>(TCP_WORKERS)
            val workerFailures = AtomicReferenceArray<RepeatedWorkerFailure>(TCP_WORKERS)
            val workloads = List(TCP_WORKERS) { worker ->
                pool.submit<Pair<Int, Int>> {
                    var sent = 0
                    var received = 0
                    repeat(exchangesPerWorker) { exchange ->
                        val onTcpFailure: (String, IOException) -> Unit = { phase, error ->
                            if (measured || firstTcpReadAttempt != null || phase == "tcpConnect") {
                                tcpFailures.set(worker, TcpWorkerFailure(phase, exchange + 1, error))
                            }
                        }
                        val tcpReadAttempt = firstTcpReadAttempt?.plus(worker * exchangesPerWorker + exchange)
                        var area: RepeatedWorkerArea? = RepeatedWorkerArea.TCP
                        var udpReceiveReported = false
                        try {
                            val trace = if (traceReset) TunTransportInstrumentedTest.TcpTrace(
                                originSession, firstOrdinal + worker * exchangesPerWorker + exchange,
                            ) else null
                            fixture.exchangeAll(ip, onTcpFailure, tcpReadAttempt = tcpReadAttempt, trace = trace,
                                originOrdinal = (firstOrdinal + worker * exchangesPerWorker + exchange).takeIf { originArmed },
                                onUdpReceiveTimeout = { kind ->
                                udpReceiveReported = true
                                Log.e(
                                    TAG,
                                    "repeatedSessions phase=udpReceive kind=${kind.name} iteration=$counterCheck " +
                                        "worker=${worker + 1} exchange=${exchange + 1}",
                                )
                            }) { verified, up, down ->
                                sent += up
                                received += down
                                area = when (verified) {
                                    "TCP" -> RepeatedWorkerArea.UDP
                                    "UDP" -> RepeatedWorkerArea.DNS
                                    else -> null
                                }
                            }
                        } catch (failure: Throwable) {
                            val failedArea = area
                            if (!udpReceiveReported && failedArea != null) {
                                workerFailures.set(worker, RepeatedWorkerFailure(failedArea, failure))
                            }
                            throw failure
                        }
                    }
                    sent to received
                }
            }
            val totals = workloads.mapIndexed { worker, future ->
                try {
                    future.get(15, TimeUnit.SECONDS)
                } catch (error: ExecutionException) {
                    val failure = tcpFailures.get(worker)
                    if (failure != null && error.cause === failure.error) {
                        val exchange = "iteration=$counterCheck worker=${worker + 1} exchange=${failure.exchange}"
                        if (failure.phase == "tcpConnect") {
                            recordTcpConnectFailure(error, failure.error, "scenario=repeatedSessions $exchange")
                        }
                        runCatching {
                            Log.e(
                                TAG,
                                "repeatedSessions phase=${failure.phase} iteration=$counterCheck " +
                                    "worker=${worker + 1} exchange=${failure.exchange}",
                            )
                        }
                        if (firstTcpReadAttempt != null && failure.phase == "tcpReadFully") {
                            val attempt = firstTcpReadAttempt + worker * exchangesPerWorker + failure.exchange - 1
                            val outcome = when (failure.error) {
                                is EOFException -> "eof"
                                is SocketTimeoutException -> "timeout"
                                is SocketException -> "socket"
                                else -> "io"
                            }
                            runCatching { Log.e(TAG, "TCP_READ_CLIENT attempt=$attempt outcome=$outcome") }
                        }
                    } else {
                        runCatching {
                            repeatedWorkerMarker(workerFailures.get(worker), error.cause)?.let { Log.e(TAG, it) }
                        }
                    }
                    throw error
                }
            }
            verifyCounters(before, totals.sumOf { it.first }, totals.sumOf { it.second }, counterCheck) {
                counterTimeout = it
            }
        } finally {
            if (traceReset) {
                val label = counterCheck.replace("measured/", "load-").replace("warmup/", "warmup-")
                Log.i(TAG, "RESOURCE session=$label id=$originSession status=stopping")
            }
            try {
                stop(timeoutIteration = counterCheck, afterFinalized = { final ->
                    counterTimeout?.attach(final)
                    val complete = originArmed && runCatching {
                        org.adaptivedpi.android.vpn.RepeatedOriginHooks.finish(originSession, final.sessionId == originSession)
                    }.getOrDefault(false)
                    if (requestedOrigin && final.sessionId == originSession &&
                        counterTimeout?.belongsTo(originSession) == true) runCatching {
                        val context = InstrumentationRegistry.getInstrumentation().targetContext
                        val status = java.io.File(context.filesDir, "repeated-origin-$originSlot")
                        if (!status.createNewFile()) return@runCatching
                        status.outputStream().use {
                            it.write(if (complete) "complete\n".toByteArray() else "unknown\n".toByteArray())
                        }
                    }
                })
            } finally {
                if (originArmed) runCatching { org.adaptivedpi.android.vpn.RepeatedOriginHooks.finish(originSession, false) }
            }
        }
    }

    private enum class RepeatedWorkerArea { TCP, UDP, DNS }

    private data class RepeatedWorkerFailure(val area: RepeatedWorkerArea, val error: Throwable)

    private fun repeatedWorkerMarker(failure: RepeatedWorkerFailure?, cause: Throwable?): String? {
        if (failure == null || cause == null || cause !== failure.error) return null
        val code = when (cause.javaClass) {
            java.net.ConnectException::class.java -> "connect"
            SocketTimeoutException::class.java -> "socketTimeout"
            EOFException::class.java -> "eof"
            SocketException::class.java -> "socket"
            IOException::class.java -> "io"
            AssertionError::class.java, org.junit.internal.ArrayComparisonFailure::class.java -> "assertion"
            else -> return null
        }
        return "repeatedWorkerFailure area=${failure.area} cause=$code"
    }

    private data class TcpWorkerFailure(val phase: String, val exchange: Int, val error: IOException)

    private fun raceStopWithTcp(port: Int, holdPreparation: Boolean, trace: TcpPrepareTrace? = null) {
        val before = snapshot()
        val prepared = CompletableFuture<Pair<Socket, Thread>>()
        val resume = CountDownLatch(1)
        TransportTestHooks.afterTcpPrepare = { socket ->
            val delivered = if (trace == null) {
                prepared.complete(socket to Thread.currentThread())
            } else {
                trace.completePrepared(socket, prepared)
            }
            if (delivered && holdPreparation) {
                // Stop прерывает рабочие потоки релея. Удержание переживает interrupt,
                // иначе поток выходит сразу и проверка состояния Stopping становится гонкой.
                val deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(12)
                var interrupted = false
                try {
                    while (true) {
                        try {
                            check(resume.await(deadline - System.nanoTime(), TimeUnit.NANOSECONDS))
                            break
                        } catch (_: InterruptedException) {
                            interrupted = true
                        }
                    }
                } finally {
                    if (interrupted) Thread.currentThread().interrupt()
                }
            }
        }
        val executor = Executors.newSingleThreadExecutor()
        val dial = Socket(Proxy.NO_PROXY)
        val dialState = AtomicReference("notStarted")
        val attempt = executor.submit {
            dialState.set("connecting")
            try {
                dial.connect(InetSocketAddress(ip, port), 10_000)
                dialState.set("connected")
            } catch (_: IOException) {
                // Проверка относится к исходящему сокету релея.
                dialState.set("ioFailure")
            }
        }
        try {
            val (outbound, worker) = try {
                prepared.get(6, TimeUnit.SECONDS)
            } catch (error: TimeoutException) {
                val mode = if (holdPreparation) "held" else "blocking"
                val dialAtTimeout = dialState.get()
                if (trace != null) {
                    runCatching {
                        val (stage, ingress) = trace.snapshot()
                        error.addSuppressed(PrepareWaitEvidence("relayStage=$stage"))
                        if (stage == "UNOBSERVED") {
                            error.addSuppressed(PrepareIngressEvidence("ingress=$ingress dial=$dialAtTimeout"))
                        }
                    }
                }
                runCatching { Log.e(TAG, "raceStop phase=prepareWait mode=$mode dial=$dialAtTimeout") }
                throw error
            }
            if (!holdPreparation) {
                val inode = socketInode(outbound)
                awaitCondition(3_000) {
                    !outbound.isConnected && worker.stackTrace.any {
                        it.className == "java.net.Socket" && it.methodName == "connect"
                    }
                }
                // Кадр Socket.connect появляется раньше системного вызова. SYN_SENT в ядре
                // гарантирует, что SYN ушёл и стенд на хосте его посчитает.
                awaitSynSent(inode)
            }
            assertFalse(outbound.isConnected)
            requestStop()
            awaitCondition(6_000) { outbound.isClosed }
            assertFalse(outbound.isConnected)
            if (holdPreparation) assertEquals(VpnState.Stopping, VpnController.state.value)
        } finally {
            TransportTestHooks.afterTcpPrepare = null
            resume.countDown()
            try {
                stop()
            } finally {
                dial.close()
                executor.shutdown()
                attempt.get(6, TimeUnit.SECONDS)
                assertTrue(executor.awaitTermination(2, TimeUnit.SECONDS))
            }
        }
        assertEquals(before.openedTcp, snapshot().openedTcp)
    }

    private fun <T> withSession(
        fullyIdleTcp: Boolean = false,
        cleanupFailurePolicy: CleanupFailurePolicy = CleanupFailurePolicy.REPLACE_PRIMARY,
        block: (UUID) -> T,
    ): T = withActivity(fullyIdleTcp = fullyIdleTcp, cleanupFailurePolicy = cleanupFailurePolicy) { activity ->
        val session = start(activity, fullyIdleTcp = fullyIdleTcp)
        withTransportCleanup(
            cleanupFailurePolicy,
            cleanup = { stop(fullyIdleTcp = fullyIdleTcp) },
            cleanupOperation = FullyIdleTcpOperation.CLEANUP.takeIf { fullyIdleTcp },
        ) { block(session) }
    }

    private fun <T> withActivity(
        timeoutIteration: String? = null,
        fullyIdleTcp: Boolean = false,
        cleanupFailurePolicy: CleanupFailurePolicy = CleanupFailurePolicy.REPLACE_PRIMARY,
        block: (ActivityScenario<TransportTestActivity>) -> T,
    ): T {
        assertNull("CI должен пройти системное согласие в этом AVD", VpnService.prepare(instrumentation.targetContext))
        val activity = ActivityScenario.launch(TransportTestActivity::class.java)
        val runActivity: (ActivityScenario<TransportTestActivity>) -> T = {
            withTransportCleanup(
                cleanupFailurePolicy,
                cleanup = {
                    if (VpnController.currentSessionId != null && VpnController.state.value != VpnState.Idle) {
                        requestStop()
                        observeSessionTimeout(timeoutIteration, "activityCleanupIdle", fullyIdleTcp) {
                            awaitState(VpnState.Idle)
                        }
                    }
                },
                cleanupOperation = FullyIdleTcpOperation.CLEANUP.takeIf { fullyIdleTcp },
            ) { block(it) }
        }
        if (cleanupFailurePolicy != CleanupFailurePolicy.KEEP_PRIMARY) return activity.use(runActivity)
        return withTransportCleanup(
            cleanupFailurePolicy,
            cleanup = { activity.close() },
            cleanupOperation = FullyIdleTcpOperation.CLEANUP.takeIf { fullyIdleTcp },
        ) {
            runActivity(activity)
        }
    }

    private fun start(
        activity: ActivityScenario<TransportTestActivity>,
        timeoutIteration: String? = null,
        fullyIdleTcp: Boolean = false,
    ): UUID {
        var operation: UUID? = null
        activity.onActivity {
            assertEquals(VpnState.Idle, VpnController.state.value)
            val consent = VpnController.requestStart(it, target)
            if (consent != null) VpnController.abandonConsent(consent.id)
            assertNull(consent)
            operation = VpnController.currentSessionId
        }
        observeAndroidVpnCheck(AndroidVpnCheck.ENGINE_READY, operation) {
            observeSessionTimeout(timeoutIteration, "engineRunning", fullyIdleTcp) {
                awaitState(VpnState.EngineRunning) { observed = it }
            }
        }
        observeSessionTimeout(timeoutIteration, "fixtureRoute", fullyIdleTcp) {
            fixture.assertOnlyFixtureRoute(connectivity, ip)
        }
        return checkNotNull(VpnController.currentSessionId)
    }

    private fun stop(
        timeoutIteration: String? = null,
        fullyIdleTcp: Boolean = false,
        afterFinalized: ((TransportSnapshot) -> Unit)? = null,
    ) {
        if (VpnController.state.value != VpnState.Idle) {
            requestStop()
            observeSessionTimeout(timeoutIteration, "sessionIdle", fullyIdleTcp) { awaitState(VpnState.Idle) }
        }
        val final = snapshot()
        assertTrue(final.finalized)
        assertFalse(final.running)
        assertEquals(0, final.connections)
        assertEquals(final.openedTcp, final.closedTcp)
        assertEquals(final.openedUdp, final.closedUdp)
        afterFinalized?.let { runCatching { it(final) } }
    }

    private inline fun <T> observeSessionTimeout(
        iteration: String?,
        phase: String,
        fullyIdleTcp: Boolean = false,
        wait: () -> T,
    ): T {
        try {
            return wait()
        } catch (error: TimeoutCancellationException) {
            if (fullyIdleTcp) {
                runCatching { error.addSuppressed(FullyIdleTcpTimeoutEvidence("phase=$phase")) }
            } else if (iteration != null) {
                runCatching { Log.e(TAG, "repeatedSessionTimeout phase=$phase iteration=$iteration") }
            }
            throw error
        }
    }

    private fun requestStop() = instrumentation.runOnMainSync { VpnController.stop() }

    private fun awaitState(state: VpnState, onState: (VpnState) -> Unit = {}) = runBlocking {
        withTimeout(20_000) {
            VpnController.state.first {
                onState(it)
                it == state
            }
        }
    }

    private fun awaitSnapshot(predicate: (TransportSnapshot) -> Boolean) = runBlocking {
        withTimeout(8_000) { VpnController.transport.filterNotNull().first(predicate) }
    }

    private fun awaitFinishedTransportJournal(sessionId: UUID) = runBlocking {
        withTimeout(8_000) {
            TransportDiagnostics.state.first { it.session?.sessionId == sessionId && it.session?.finished == true }
        }
    }

    private fun awaitTransportJournal(sessionId: UUID) =
        awaitFinishedTransportJournal(sessionId).entries.filter { it.sessionId == sessionId }.map { it.text() }

    private fun verifyCounters(
        before: TransportSnapshot,
        sent: Int,
        received: Int,
        counterCheck: String? = null,
        onTimeout: ((CounterTimeoutFinalization) -> Unit)? = null,
    ) {
        var lastSnapshot: TransportSnapshot? = null
        try {
            awaitSnapshot {
                if (counterCheck != null) lastSnapshot = it
                it.sessionId == before.sessionId && it.tunSentPackets > before.tunSentPackets &&
                    it.tunReceivedPackets > before.tunReceivedPackets && it.sentBytes == before.sentBytes + sent &&
                    it.receivedBytes == before.receivedBytes + received
            }
        } catch (error: TimeoutCancellationException) {
            if (counterCheck != null) {
                val expectedSent = before.sentBytes + sent
                val expectedReceived = before.receivedBytes + received
                logCounterTimeout(counterCheck, before, lastSnapshot, expectedSent, expectedReceived)
                val session = before.sessionId
                if (onTimeout != null && session != null && lastSnapshot?.sessionId == session) {
                    runCatching { onTimeout(CounterTimeoutFinalization(error, session, expectedSent, expectedReceived)) }
                }
            }
            throw error
        }
    }

    private fun logCounterTimeout(
        counterCheck: String, before: TransportSnapshot, last: TransportSnapshot?,
        expectedSent: Long, expectedReceived: Long,
    ) {
        val evidence = if (last == null) {
            "snapshot=none"
        } else {
            // Report each comparison on the same saved snapshot, even after a short-circuited predicate.
            "snapshot=examined sameSession=${last.sessionId == before.sessionId}" +
                " beforeSessionKnown=${before.sessionId != null} lastSessionKnown=${last.sessionId != null}" +
                " tunSent=${last.tunSentPackets}>${before.tunSentPackets}:${last.tunSentPackets > before.tunSentPackets}" +
                " tunReceived=${last.tunReceivedPackets}>${before.tunReceivedPackets}:${last.tunReceivedPackets > before.tunReceivedPackets}" +
                " payloadSent=${last.sentBytes}==${expectedSent}:${last.sentBytes == expectedSent}" +
                " payloadReceived=${last.receivedBytes}==${expectedReceived}:${last.receivedBytes == expectedReceived}"
        }
        Log.e(TAG, "repeatedSessions phase=verifyCounters iteration=$counterCheck $evidence")
    }

    private fun readTcpDownloadFrame(input: DataInputStream, sample: Int): Int =
        try {
            input.readInt()
        } catch (error: IOException) {
            recordTcpDownloadPhase(error, TcpDownloadPhase.readInt)
            runCatching {
                Log.e(TAG, "tcpDownload phase=readInt outcome=${tcpDownloadIoOutcome(error)} completedReads=$sample")
            }
            throw error
        }

    private fun snapshot() = checkNotNull(VpnController.transport.value)

    private fun acceptedByFixture(): Int {
        val configured = InstrumentationRegistry.getArguments().getString("fixtureCounterPort")
        val port = if (configured == null) COUNTER else checkNotNull(configured.toIntOrNull()?.takeIf {
            it in 1024..65_535 && it !in 39_052..39_058 && it.toString() == configured
        }) { "Некорректный порт счётчика Extended." }
        return connect(port).use { DataInputStream(it.getInputStream()).readInt() }
    }

    private fun connect(
        port: Int,
        readTimeout: Int = 8_000,
        longDialSession: UUID? = null,
        onLongDialConnected: ((() -> Int) -> Unit)? = null,
        onLongDialUnavailable: ((String) -> Unit)? = null,
        onConnectFailure: ((IOException) -> Unit)? = null,
    ): Socket {
        var finish: (() -> Int)? = null
        val scopedSocket = longDialSession?.let { session ->
            runCatching { Socket(Proxy.NO_PROXY) }.getOrNull()?.let { candidate ->
                finish = runCatching { TransportTestHooks.armLongTcpAdmission(session, candidate, ip, onLongDialUnavailable) }.getOrNull()
                if (finish != null) candidate else {
                    runCatching { candidate.close() }
                    null
                }
            }
        }
        val socket = scopedSocket ?: Socket(Proxy.NO_PROXY)
        return socket.apply {
            try {
                soTimeout = readTimeout
                val address = InetSocketAddress(ip, port)
                try {
                    connect(address, 5_000)
                } catch (error: IOException) {
                    onConnectFailure?.invoke(error)
                    if (longDialSession != null) {
                        runCatching {
                            val snapshot = finish
                            finish = null
                            val outcome = when (snapshot?.invoke()) {
                                1 -> "socketCreated"
                                2 -> "socketLimit"
                                3 -> "ambiguous"
                                else -> "unknown"
                            }
                            error.addSuppressed(LongDialAdmissionEvidence("outcome=$outcome"))
                        }
                    }
                    throw error
                }
                finish?.let { snapshot ->
                    if (onLongDialConnected != null) {
                        onLongDialConnected(snapshot)
                        finish = null
                    }
                }
            } catch (error: IOException) {
                runCatching { close() }
                throw error
            } finally {
                finish?.let { runCatching(it) }
            }
        }
    }

    /** Номер inode сокета: по нему строка /proc/net/tcp относится именно к этому сокету, а не к любому с тем же портом. */
    private fun socketInode(socket: Socket): String =
        ParcelFileDescriptor.fromSocket(socket).use { Os.readlink("/proc/self/fd/${it.fd}") }
            .removePrefix("socket:[").removeSuffix("]").also { check(it.isNotEmpty() && it.all(Char::isDigit)) }

    private fun awaitSynSent(inode: String) {
        awaitCondition(3_000) {
            listOf("/proc/net/tcp", "/proc/net/tcp6").any { path ->
                shell("cat $path").lineSequence().drop(1).any { line ->
                    val fields = line.trim().split(WHITESPACE)
                    // Поля: sl, local, rem, st, tx:rx, tr:when, retrnsmt, uid, timeout, inode.
                    fields.size > 9 && fields[9] == inode && fields[3] == TCP_SYN_SENT
                }
            }
        }
    }

    /**
     * /proc/net недоступен приложению, читаем его от имени shell через UiAutomation.
     * Срок у каждого чтения свой: withTimeout не прерывает блокирующее чтение канала.
     */
    private fun shell(command: String, timeoutMillis: Long = 2_000): String {
        val output = ParcelFileDescriptor.AutoCloseInputStream(instrumentation.uiAutomation.executeShellCommand(command))
        val read = CompletableFuture.supplyAsync { output.bufferedReader().use { it.readText() } }
        return try {
            read.get(timeoutMillis, TimeUnit.MILLISECONDS)
        } catch (error: TimeoutException) {
            output.close()
            throw AssertionError("shell не ответил за $timeoutMillis мс: $command", error)
        }
    }

    private fun awaitCondition(timeoutMillis: Long, condition: () -> Boolean) = runBlocking {
        withTimeout(timeoutMillis) { while (!condition()) delay(25) }
    }

    private data class Resources(val total: Int, val sockets: Int, val tun: Int, val transportThreads: Int)

    private fun resources(): Resources {
        val paths = checkNotNull(File("/proc/self/fd").listFiles())
        val descriptors = paths.mapNotNull { path ->
            try { Os.readlink(path.path) } catch (_: ErrnoException) { null }
        }
        val workers = Thread.getAllStackTraces().keys.count { it.name.startsWith("HEV ") }
        return Resources(
            descriptors.size,
            descriptors.count { it.startsWith("socket:[") },
            descriptors.count { it.startsWith("/dev/tun") || it.startsWith("/dev/net/tun") },
            workers,
        )
    }

    private companion object {
        const val TAG = "ExtendedTunTest"
        const val UDP_ECHO = 39_052
        const val LONG_TCP = 39_055
        const val D01_ECHO_TIMEOUT_MILLIS = 8_000
        const val BLOCKED_TCP = 39_056
        const val TCP_SYN_SENT = "02"
        val WHITESPACE = Regex("\\s+")
        const val COUNTER = 39_057
        const val PREPARE_TCP = 39_058
        const val SAMPLES = 281
        const val TCP_WORKERS = 4
        const val TCP_WARMUP_SESSIONS = 2
    }
}

private fun recordTcpConnectFailure(failure: Throwable, error: IOException, context: String) {
    runCatching {
        val errno = generateSequence<Throwable>(error) { it.cause }
            .take(8)
            .filterIsInstance<ErrnoException>()
            .firstOrNull()
        val category = when (errno?.errno) {
            OsConstants.ECONNREFUSED -> "ECONNREFUSED"
            OsConstants.ECONNRESET -> "ECONNRESET"
            OsConstants.ECONNABORTED -> "ECONNABORTED"
            OsConstants.ETIMEDOUT -> "ETIMEDOUT"
            OsConstants.ENETUNREACH -> "ENETUNREACH"
            OsConstants.EHOSTUNREACH -> "EHOSTUNREACH"
            OsConstants.EADDRNOTAVAIL -> "EADDRNOTAVAIL"
            OsConstants.EACCES -> "EACCES"
            OsConstants.EPERM -> "EPERM"
            null -> if (error is SocketTimeoutException) "java-timeout" else "unknown"
            else -> "other-errno"
        }
        // Keep the evidence with the reported failure, even if live logcat misses the event.
        failure.addSuppressed(TcpConnectEvidence("$context category=$category"))
    }
}

private class CounterTimeoutFinalization(
    private val failure: TimeoutCancellationException,
    private val session: UUID,
    private val expectedSent: Long,
    private val expectedReceived: Long,
) {
    fun belongsTo(owner: UUID): Boolean = session == owner

    fun attach(final: TransportSnapshot) {
        if (final.sessionId != session) return
        val sent = relation(final.sentBytes, expectedSent)
        val received = relation(final.receivedBytes, expectedReceived)
        failure.addSuppressed(FinalCounterPayloadEvidence("sent=$sent received=$received"))
    }

    private fun relation(actual: Long, expected: Long): String = when {
        actual < expected -> "below"
        actual > expected -> "above"
        else -> "equal"
    }
}

private class FinalCounterPayloadEvidence(message: String) : Exception(message, null, false, false)

private class TcpConnectEvidence(message: String) : Exception(message, null, false, false)

private class FullyIdleTcpTimeoutEvidence(message: String) : Exception(message, null, false, false)

private enum class TcpDownloadPhase { connect, commandWrite, readInt }

private fun recordTcpDownloadPhase(error: IOException, phase: TcpDownloadPhase) {
    runCatching { error.addSuppressed(TcpDownloadPhaseEvidence("phase=${phase.name}")) }
}

private class TcpDownloadPhaseEvidence(message: String) : Exception(message, null, false, false)

private enum class CleanupFailurePolicy {
    REPLACE_PRIMARY,
    SUPPRESS_CLEANUP,
    KEEP_PRIMARY,
}

private enum class FullyIdleTcpOperation { DIAL, ECHO, IDLE_READ, IDLE_WINDOW, CLEANUP }

private class FullyIdleTcpOperationEvidence(message: String) : Exception(message, null, false, false)

private inline fun <T> observeFullyIdleTcpOperation(operation: FullyIdleTcpOperation?, block: () -> T): T {
    if (operation == null) return block()
    try {
        return block()
    } catch (failure: Throwable) {
        runCatching { failure.addSuppressed(FullyIdleTcpOperationEvidence("operation=${operation.name}")) }
        throw failure
    }
}

private inline fun <T> withTransportCleanup(
    failurePolicy: CleanupFailurePolicy,
    cleanup: () -> Unit,
    cleanupOperation: FullyIdleTcpOperation? = null,
    block: () -> T,
): T {
    var primary: Throwable? = null
    try {
        return block()
    } catch (failure: Throwable) {
        if (failurePolicy != CleanupFailurePolicy.REPLACE_PRIMARY) primary = failure
        throw failure
    } finally {
        if (primary == null) {
            observeFullyIdleTcpOperation(cleanupOperation, cleanup)
        } else {
            val cleanupFailure = runCatching(cleanup).exceptionOrNull()
            if (failurePolicy == CleanupFailurePolicy.SUPPRESS_CLEANUP &&
                cleanupFailure != null && cleanupFailure !== primary
            ) primary.addSuppressed(cleanupFailure)
        }
    }
}

private enum class TcpDownloadStage { snapshot, connect, commandWrite, readFrame, checkFrame, duration, close, counters }

private class TcpDownloadProgress {
    var stage = TcpDownloadStage.snapshot
    var verified = 0

    private var failure: Throwable? = null
    private var elapsedMs = 0L

    fun observe(block: TcpDownloadProgress.() -> Unit) {
        val started = SystemClock.elapsedRealtime()
        try {
            block()
        } catch (error: Throwable) {
            failure = error
            elapsedMs = SystemClock.elapsedRealtime() - started
            throw error
        }
    }

    fun attach() {
        val error = failure ?: return
        runCatching {
            val outcome = when (error) {
                is IOException -> tcpDownloadIoOutcome(error)
                is AssertionError -> "assertion"
                else -> "other"
            }
            error.addSuppressed(TcpDownloadProgressEvidence(
                "stage=${stage.name} outcome=$outcome verified=$verified elapsedMs=$elapsedMs",
            ))
        }
    }
}

private class TcpDownloadProgressEvidence(message: String) : Exception(message, null, false, false)

private fun writeTcpDownloadCommand(socket: Socket) {
    try {
        socket.getOutputStream().write('D'.code)
    } catch (error: IOException) {
        recordTcpDownloadPhase(error, TcpDownloadPhase.commandWrite)
        throw error
    }
}

private fun tcpDownloadIoOutcome(error: IOException): String = when (error) {
    is EOFException -> "eof"
    is SocketTimeoutException -> "timeout"
    is SocketException -> "socket"
    else -> "io"
}
