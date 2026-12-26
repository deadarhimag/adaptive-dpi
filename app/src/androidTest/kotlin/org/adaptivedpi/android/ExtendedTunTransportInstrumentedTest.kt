package org.adaptivedpi.android

import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.VpnService
import android.os.ParcelFileDescriptor
import android.os.SystemClock
import android.system.ErrnoException
import android.system.Os
import android.util.Log
import androidx.test.core.app.ActivityScenario
import androidx.test.platform.app.InstrumentationRegistry
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.filterNotNull
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.withTimeoutOrNull
import org.adaptivedpi.android.vpn.ExperimentalTarget
import org.adaptivedpi.android.vpn.TransportSnapshot
import org.adaptivedpi.android.vpn.TransportTestHooks
import org.adaptivedpi.android.vpn.VpnController
import org.adaptivedpi.android.vpn.VpnState
import org.adaptivedpi.android.vpn.diagnostics.TransportDiagnostics
import org.adaptivedpi.android.vpn.diagnostics.VpnEventHistory
import org.adaptivedpi.android.vpn.diagnostics.VpnEventType
import org.adaptivedpi.android.vpn.diagnostics.VpnJournalEvent
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.DataInputStream
import java.io.DataOutputStream
import java.io.File
import java.io.IOException
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetSocketAddress
import java.net.Proxy
import java.net.Socket
import java.net.SocketException
import java.net.SocketTimeoutException
import java.time.OffsetDateTime
import java.time.temporal.ChronoUnit
import java.util.UUID
import java.util.concurrent.CompletableFuture
import java.util.concurrent.CountDownLatch
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.TimeoutException
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicReference

class ExtendedTunTransportInstrumentedTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val target = checkNotNull(InstrumentationRegistry.getArguments().getString("transportTarget"))
    private val ip = checkNotNull(ExperimentalTarget.parse(target))
    private val connectivity = checkNotNull(instrumentation.targetContext.getSystemService(ConnectivityManager::class.java))
    private val fixture = TunTransportInstrumentedTest()

    @Test(timeout = 120_000)
    fun tcpDownloadSurvivesSeventySecondsThroughTun() {
        var report: (() -> Unit)? = null
        try {
            withSession(preservePrimary = true) { session ->
                var stage = "snapshot"
                var next = 0
                try {
                    val before = snapshot()
                    stage = "connect"
                    connect(LONG_TCP, preservePrimary = true).use { socket ->
                        stage = "write-command"
                        socket.getOutputStream().write('D'.code)
                        val started = SystemClock.elapsedRealtime()
                        val input = DataInputStream(socket.getInputStream())
                        repeat(SAMPLES) { sample ->
                            stage = "read-frame"
                            val value = input.readInt()
                            stage = "check-frame"
                            assertEquals("Порядок данных загрузки", sample, value)
                            next = sample + 1
                        }
                        stage = "duration"
                        val elapsed = SystemClock.elapsedRealtime() - started
                        assertTrue("Данные должны продолжаться после 60 с, получено за $elapsed мс", elapsed >= 65_000)
                        Log.i(TAG, "Загрузка TCP: $elapsed мс, сверены $SAMPLES контрольных чисел")
                        stage = "close"
                    }
                    stage = "counters"
                    verifyCounters(before, 1, SAMPLES * 4)
                } catch (error: Throwable) {
                    val observedAtMs = SystemClock.elapsedRealtime()
                    report = {
                        val errno = ((error as? ErrnoException) ?: (error.cause as? ErrnoException))?.errno
                        val expected = if (stage == "read-frame" || stage == "check-frame") next.toString() else "none"
                        Log.i(TAG, "Long TCP download client: session=$session stage=$stage " +
                            "lastVerified=${next - 1} expected=$expected error=${error.javaClass.simpleName} " +
                            "errno=${errno ?: "unavailable"} elapsedRealtimeMs=$observedAtMs")
                    }
                    throw error
                }
            }
        } finally {
            runCatching { report?.invoke() }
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
                    output.writeInt(sample)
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
        val session = idleTcpPhase("session") {
            withSession { session ->
                Log.i(TAG, "Idle TCP: phase=start outcome=ok")
                val before = snapshot()
                Log.i(TAG, "Idle TCP: phase=connect outcome=enter session=$session " +
                    "elapsedRealtimeMs=${SystemClock.elapsedRealtime()} port=$LONG_TCP " +
                    "snapshotSession=${before.sessionId} running=${before.running}")
                val idleSocket = try {
                    connect(LONG_TCP, readTimeout = 80_000)
                } catch (error: Throwable) {
                    runCatching {
                        val errno = ((error as? ErrnoException) ?: (error.cause as? ErrnoException))?.errno
                        Log.i(TAG, "Idle TCP: phase=connect outcome=error session=$session " +
                            "elapsedRealtimeMs=${SystemClock.elapsedRealtime()} error=${error.javaClass.simpleName} " +
                            "errno=${errno ?: "unavailable"}")
                    }
                    throw error
                }
                idleSocket.use { socket ->
                    Log.i(TAG, "Idle TCP: phase=connect outcome=ok session=$session " +
                        "elapsedRealtimeMs=${SystemClock.elapsedRealtime()}")
                    idleTcpPhase("echo") {
                        socket.getOutputStream().write('I'.code)
                        assertEquals('I'.code, socket.getInputStream().read())
                    }
                    idleTcpPhase("counters") { verifyCounters(before, 1, 1) }
                    val elapsed = idleTcpPhase("idle-read") {
                        val started = SystemClock.elapsedRealtime()
                        val outcome = try {
                            assertEquals(-1, socket.getInputStream().read())
                            "eof"
                        } catch (_: SocketException) {
                            // Android может вернуть RST. Отдельно подтверждаем закрытие исходящего сокета.
                            "socket-exception"
                        }
                        val elapsed = SystemClock.elapsedRealtime() - started
                        Log.i(TAG, "Idle TCP: phase=idle-read read=$outcome elapsedMs=$elapsed")
                        assertTrue("Простой закрыл TCP через $elapsed мс", elapsed in 55_000..80_000)
                        elapsed
                    }
                    idleTcpPhase("connection-release") {
                        awaitSnapshot { it.sessionId == session && it.openedTcp > before.openedTcp && it.connections == 0 }
                    }
                    Log.i(TAG, "Idle TCP: $elapsed мс, исходящий сокет закрыт")
                }
                session
            }
        }
        val timeouts = idleTcpPhase("journal") { awaitTransportJournal(session) }
            .filter { it.contains("TIMEOUT") || it.contains("SocketTimeoutException") }
        Log.i(TAG, "Idle TCP: записей о тайм-ауте " + timeouts.size)
    }

    @Test(timeout = 55_000)
    fun stopClosesTcpHeldInPrepareBeforeServerAccepts() {
        val acceptedBefore = acceptedByFixture()
        val session = withSession { raceStopWithTcp(LONG_TCP, holdPreparation = true); it }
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
        val arguments = InstrumentationRegistry.getArguments()
        val s1 = arguments.getString("s1OwnedEcho") == "true"
        fun exchange(socket: Socket, nonce: UUID) {
            val packet = java.nio.ByteBuffer.allocate(16)
                .putLong(nonce.mostSignificantBits).putLong(nonce.leastSignificantBits).array()
            socket.getOutputStream().write(byteArrayOf('S'.code.toByte()) + packet)
            val reply = ByteArray(packet.size)
            DataInputStream(socket.getInputStream()).readFully(reply)
            assertTrue(packet.contentEquals(reply))
        }
        if (s1) {
            assertEquals(VpnState.Idle, VpnController.state.value)
            assertFalse(connectivity.allNetworks.any {
                connectivity.getNetworkCapabilities(it)?.hasTransport(NetworkCapabilities.TRANSPORT_VPN) == true
            })
            val nonce = UUID.randomUUID()
            connect(LONG_TCP).use { client ->
                exchange(client, nonce)
                Log.i(TAG, "S1_FLOW role=direct nonce=$nonce clientPort=${client.localPort} sent=16 received=16")
            }
        }
        val session = start(activity)
        val relaySocket = AtomicReference<Socket>()
        val preparedSocketCount = AtomicInteger()
        var s1Client: Socket? = null
        val release = CountDownLatch(1)
        val pendingClose = CountDownLatch(1)
        val relayClose = CountDownLatch(1)
        val gateExpired = AtomicBoolean()
        fun hold(entered: CountDownLatch) {
            entered.countDown()
            if (!release.await(25, TimeUnit.SECONDS)) gateExpired.set(true)
        }
        fun report(sequence: Int, phase: String, routePresent: Boolean, transport: TransportSnapshot?) {
            Log.i(TAG, "Blocked Stop: session=$session phase=$phase sequence=$sequence elapsedRealtimeMs=${SystemClock.elapsedRealtime()} " +
                "state=${VpnController.state.value} canStart=${VpnController.state.value.canStart} " +
                "vpnRoute=$routePresent pendingCloseEntered=${pendingClose.count == 0L} " +
                "relayCloseEntered=${relayClose.count == 0L} gateReleased=${release.count == 0L} " +
                "gateExpired=${gateExpired.get()} cleanupDelay=${VpnController.cleanupDelay.value ?: "unknown"} " +
                "controllerOwner=${VpnController.currentSessionId ?: "none"} " +
                "snapshotOwner=${transport?.sessionId ?: "unknown"} " +
                "snapshot=${transport?.takeIf { it.sessionId == session } ?: "unknown"}")
        }
        fun vpnRoutePresent() = connectivity.allNetworks.any {
            connectivity.getNetworkCapabilities(it)?.hasTransport(NetworkCapabilities.TRANSPORT_VPN) == true
        }
        val baseline = runBlocking {
            withTimeoutOrNull(3_000) { VpnEventHistory.state.first { it.loaded } }
        }
        val baselineIds = baseline?.entries?.mapTo(mutableSetOf()) { it.id }
        val storageError = AtomicBoolean(baseline?.storageError == true)
        val historyLoss = AtomicBoolean((baseline?.unreadableRecords ?: 0L) != 0L)
        val monitor = CoroutineScope(Dispatchers.Unconfined).launch(start = CoroutineStart.UNDISPATCHED) {
            VpnEventHistory.state.collect { history ->
                if (history.storageError) storageError.set(true)
                if (baseline != null && (history.droppedInformational != baseline.droppedInformational ||
                        history.droppedCritical != baseline.droppedCritical ||
                        history.unreadableRecords != baseline.unreadableRecords)
                ) historyLoss.set(true)
            }
        }
        fun trustedEventIds(): Set<UUID>? = baselineIds?.takeUnless { storageError.get() || historyLoss.get() }
        val terminalReceipt = if (s1 && arguments.getString("s1TerminalReceipt") == "true") {
            TransportTestHooks.armS1TerminalReceipt(session)
        } else null
        try {
            val stopFrom: OffsetDateTime
            try {
                TransportTestHooks.beforePendingTcpClose = { hold(pendingClose) }
                TransportTestHooks.beforeWorkerRelayClose = { hold(relayClose) }
                if (s1) {
                    val nonce = UUID.randomUUID()
                    TransportTestHooks.afterTcpPrepare = { socket ->
                        preparedSocketCount.incrementAndGet()
                        relaySocket.compareAndSet(null, socket)
                    }
                    try {
                        val client = connect(LONG_TCP)
                        s1Client = client
                        exchange(client, nonce)
                        assertEquals(1, preparedSocketCount.get())
                        val relay = checkNotNull(relaySocket.get())
                        check(relay.isConnected && relay.port == LONG_TCP && relay.inetAddress == ip)
                        assertEquals(session, VpnController.currentSessionId)
                        Log.i(TAG, "S1_FLOW role=tun nonce=$nonce session=$session " +
                            "clientPort=${client.localPort} relayPort=${relay.localPort} sent=16 received=16")
                    } finally {
                        TransportTestHooks.afterTcpPrepare = null
                    }
                }
                report(1, "before", vpnRoutePresent(), VpnController.transport.value)
                stopFrom = OffsetDateTime.now().truncatedTo(ChronoUnit.MILLIS)
                requestStop()
                assertTrue("Команда Stop не дошла до очистки сокетов", pendingClose.await(4, TimeUnit.SECONDS))
                assertTrue("HEV должен выйти до освобождения внешних сокетов", relayClose.await(4, TimeUnit.SECONDS))
                runBlocking {
                    withTimeout(6_000) {
                        while (vpnRoutePresent()) delay(50)
                    }
                    withTimeout(7_000) { VpnController.cleanupDelay.first { it != null } }
                }
                assertEquals(VpnState.Stopping, VpnController.state.value)
                assertFalse(VpnController.state.value.canStart)
                acceptedByFixture()
                activity.onActivity { assertNull(VpnController.requestStart(it, target)) }
                assertEquals(session, VpnController.currentSessionId)
                assertFalse("Очистка должна оставаться заблокированной", gateExpired.get())
                report(2, "held", vpnRoutePresent(), VpnController.transport.value)
            } finally {
                TransportTestHooks.beforePendingTcpClose = null
                TransportTestHooks.beforeWorkerRelayClose = null
                release.countDown()
                stop()
            }
            val final = VpnController.transport.value
            report(3, "after", vpnRoutePresent(), final)
            if (s1) {
                val clientEnd = s1Client?.let { client ->
                    try {
                        client.soTimeout = 1_000
                        if (client.getInputStream().read() == -1) "eof" else "extra-data"
                    } catch (_: SocketTimeoutException) {
                        "timeout"
                    } catch (_: SocketException) {
                        "socket-exception"
                    } catch (_: IOException) {
                        "unknown"
                    }
                } ?: "unknown"
                Log.i(TAG, "S1_RELEASE session=$session clientEnd=$clientEnd " +
                    "relaySocketClosed=${relaySocket.get()?.isClosed} " +
                    "snapshotOwner=${final?.sessionId} finalized=${final?.finalized} connections=${final?.connections}")
            }
            val events = runBlocking {
                withTimeoutOrNull(3_000) {
                    VpnEventHistory.state.first { history ->
                        blockedStopEvents(history.entries, session, trustedEventIds(), stopFrom, OffsetDateTime.now())
                            .values.all { it != null }
                    }.entries
                } ?: VpnEventHistory.state.value.entries
            }
            val journalThrough = OffsetDateTime.now()
            val matched = blockedStopEvents(events, session, trustedEventIds(), stopFrom, journalThrough)
            val missing = matched.filterValues { it == null }.keys
            val journalEvidence = if (missing.isEmpty()) "complete" else "incomplete"
            Log.i(TAG, "Blocked Stop: session=$session phase=journal s1Evidence=incomplete " +
                "journalEvidence=$journalEvidence baselineLoaded=${baseline?.loaded == true} " +
                "storageErrorObserved=${storageError.get()} historyLossObserved=${historyLoss.get()} " +
                "snapshotMatches=${final?.sessionId == session} missingEvents=$missing " +
                "journalFrom=$stopFrom journalThrough=$journalThrough " +
                matched.entries.joinToString(" ") { (type, event) ->
                    "${type.name}=${event?.let { "${it.id}@${it.time}" } ?: "unknown"}"
                } + " nativeRelease=unknown relayListener=unknown relayRequestPool=unknown " +
                "relayResponsePool=unknown relaySockets=unknown pendingTcpReleased=unknown tcpIdleTimer=unknown udpIdleTimer=unknown")
        } finally {
            terminalReceipt?.close()
            monitor.cancel()
            s1Client?.close()
        }
        assertTrue(session != start(activity))
        stop()
    }

    @Test(timeout = 180_000)
    fun repeatedSessionsCarryTcpUdpAndDnsWithoutAccumulatingResources() {
        withActivity { activity ->
            val pool = Executors.newFixedThreadPool(4)
            try {
                stopWhileUdpResponseIsWaiting(activity)
                repeat(2) { index ->
                    exerciseSession(activity, pool, exchangesPerWorker = 1, phase = "warmup-${index + 1}", phaseSlot = index + 1)
                }
                val baseline = resources()
                assertEquals(0, baseline.transportThreads)
                repeat(10) { index ->
                    exerciseSession(activity, pool, exchangesPerWorker = 3, phase = "load-${index + 1}", phaseSlot = index + 3)
                    awaitCondition(5_000) {
                        val now = resources()
                        now.transportThreads == 0 && now.sockets <= baseline.sockets + 1 &&
                            now.tun <= baseline.tun && now.total <= baseline.total + 4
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
        val session = start(activity)
        DatagramSocket().use { socket ->
            socket.soTimeout = 5_000
            // Отправляем вторую датаграмму, пока поток ответа ждёт на том же сокете.
            for (value in listOf(42.toByte(), 43.toByte())) {
                val payload = byteArrayOf(value)
                socket.send(DatagramPacket(payload, payload.size, ip, UDP_ECHO))
                val reply = DatagramPacket(ByteArray(8), 8)
                socket.receive(reply)
                assertEquals(1, reply.length)
                assertEquals(value, reply.data[reply.offset])

                awaitCondition(5_000) {
                    Thread.getAllStackTraces().any { (thread, stack) ->
                        thread.name.startsWith("HEV response ") &&
                            stack.any { it.methodName.startsWith("poll") || it.methodName == "recvfrom" } &&
                            stack.any { it.className.endsWith("OutboundTransport\$UdpConnection") && it.methodName == "receive" }
                    }
                }
            }
            awaitSnapshot { it.sessionId == session && it.openedUdp == 1L }
            stop()
            assertEquals(1L, snapshot().closedUdp)
        }
        val journal = awaitTransportJournal(session)
        // Нативное завершение HEV может закрыть поток до вызова relay.close().
        assertTrue("Ожидалась отмена UDP RECEIVE при Stop. Журнал: $journal", journal.any {
            it.contains("UDP / RECEIVE /") && it.contains("(CANCELLED, EXPECTED)") &&
                (it.contains("SESSION_CANCELLED") || it.contains("FLOW_CANCELLED"))
        })
        Log.i(TAG, "UDP: Stop завершил активное ожидание ответа, соединения освобождены")
    }

    private fun exerciseSession(
        activity: ActivityScenario<TransportTestActivity>, pool: ExecutorService, exchangesPerWorker: Int,
        phase: String, phaseSlot: Int,
    ) {
        val session = start(activity)
        var baseline: Result<CounterObservation>? = null
        var afterFutures: Result<CounterObservation>? = null
        var completed: List<CounterWorkload>? = null
        var primary: Throwable? = null
        try {
            val before = snapshot()
            baseline = observeCounters { before }
            val workloads = List(4) { worker ->
                pool.submit<CounterWorkload> {
                    var sent = 0
                    var received = 0
                    val echoes = mutableListOf<String>()
                    repeat(exchangesPerWorker) { exchange ->
                        val attemptSlot = ((worker + 1) shl 4) or (exchange + 1)
                        val tcpPayload = byteArrayOf(0xa7.toByte(), 0x21, 0x01, phaseSlot.toByte(), attemptSlot.toByte())
                        reportCounterEvidence {
                            Log.i(TAG, "Repeated fixture TCP begin: phase=$phase session=$session " +
                                "worker=${worker + 1} exchange=${exchange + 1} phaseSlot=$phaseSlot attemptSlot=$attemptSlot")
                        }
                        fixture.exchangeAll(
                            ip,
                            observeClientSource = { protocol, source ->
                                reportCounterEvidence {
                                    echoes += "exchange=${exchange + 1} protocol=$protocol source=$source " +
                                        "path=UNKNOWN echo=verified observedAtMs=${SystemClock.elapsedRealtime()}"
                                }
                            },
                            observeTcpFailure = { stage, error ->
                                val observedAtMs = SystemClock.elapsedRealtime()
                                reportCounterEvidence(error) {
                                    Log.i(TAG, "Repeated fixture TCP: phase=$phase session=$session " +
                                        "worker=${worker + 1} exchange=${exchange + 1} stage=${stage.name} " +
                                        "phaseSlot=$phaseSlot attemptSlot=$attemptSlot " +
                                        "error=${error.javaClass.simpleName} observedAtMs=$observedAtMs")
                                }
                            },
                            tcpPayload = tcpPayload,
                        ) { _, up, down -> sent += up; received += down }
                    }
                    CounterWorkload(sent, received, echoes)
                }
            }
            val totals = workloads.map { it.get(15, TimeUnit.SECONDS) }
            completed = totals
            afterFutures = observeCounters { VpnController.transport.value }
            verifyCounters(before, totals.sumOf { it.sent }, totals.sumOf { it.received }, phase, session)
        } catch (error: Throwable) {
            primary = error
            throw error
        } finally {
            var stopError: Throwable? = null
            val stopInvokedAtMs = SystemClock.elapsedRealtime()
            try {
                stop()
            } catch (error: Throwable) {
                stopError = error
                val first = primary
                if (first == null) {
                    primary = error
                    throw error
                }
                if (first !== error) first.addSuppressed(error)
            } finally {
                if (primary != null) {
                    val final = observeCounters { VpnController.transport.value }
                    reportCounterObservation(phase, session, "baseline", baseline, primary)
                    reportCounterObservation(phase, session, "after-futures", afterFutures, primary)
                    val stopResult = stopError?.let { "stop=failed cleanupError=${it.javaClass.simpleName}" } ?: "stop=ok"
                    reportCounterObservation(
                        phase, session, "after-stop", final, primary,
                        "$stopResult stopInvokedAtMs=$stopInvokedAtMs",
                    )
                    reportCounterEvidence(primary) {
                        completed?.forEachIndexed { index, workload ->
                            Log.i(TAG, "Repeated counters: phase=$phase session=$session worker=${index + 1} " +
                                workload.echoes.joinToString(" | "))
                        }
                    }
                }
            }
        }
    }

    private data class CounterWorkload(val sent: Int, val received: Int, val echoes: List<String>)

    private data class CounterObservation(val observedAtMs: Long, val snapshot: TransportSnapshot?)

    private inline fun observeCounters(read: () -> TransportSnapshot?): Result<CounterObservation> = runCatching {
        val snapshot = read()
        CounterObservation(SystemClock.elapsedRealtime(), snapshot)
    }

    private inline fun reportCounterEvidence(primary: Throwable? = null, report: () -> Unit) {
        try {
            report()
        } catch (error: Throwable) {
            if (primary != null && primary !== error) primary.addSuppressed(error)
            runCatching { Log.w(TAG, "Repeated counters: diagnosticError=${error.javaClass.simpleName}") }
        }
    }

    private fun reportCounterObservation(
        phase: String, session: UUID, stage: String, observation: Result<CounterObservation>?,
        primary: Throwable?, extra: String = "",
    ) = reportCounterEvidence(primary) {
        val prefix = "Repeated counters: phase=$phase session=$session stage=$stage $extra"
        observation?.exceptionOrNull()?.let { error ->
            if (primary != null && primary !== error) primary.addSuppressed(error)
            Log.w(TAG, "$prefix diagnosticError=${error.javaClass.simpleName}")
            return@reportCounterEvidence
        }
        val sample = observation?.getOrNull()
        val current = sample?.snapshot
        if (sample == null) {
            Log.i(TAG, "$prefix snapshot=not-observed")
        } else if (current == null) {
            Log.i(TAG, "$prefix observedAtMs=${sample.observedAtMs} snapshot=unavailable")
        } else {
            Log.i(TAG, "$prefix observedAtMs=${sample.observedAtMs} snapshotSession=${current.sessionId} " +
                "sessionMatches=${session == current.sessionId} sentBytes=${current.sentBytes} " +
                "receivedBytes=${current.receivedBytes} tunSentPackets=${current.tunSentPackets} " +
                "tunReceivedPackets=${current.tunReceivedPackets} running=${current.running} finalized=${current.finalized} " +
                "openedTcp=${current.openedTcp} closedTcp=${current.closedTcp} " +
                "openedUdp=${current.openedUdp} closedUdp=${current.closedUdp}")
        }
    }

    private fun raceStopWithTcp(port: Int, holdPreparation: Boolean) {
        val before = snapshot()
        val prepared = CompletableFuture<Pair<Socket, Thread>>()
        val resume = CountDownLatch(1)
        TransportTestHooks.afterTcpPrepare = { socket ->
            if (prepared.complete(socket to Thread.currentThread()) && holdPreparation) {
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
        val attempt = executor.submit {
            try {
                dial.connect(InetSocketAddress(ip, port), 10_000)
            } catch (_: IOException) {
                // Проверка относится к исходящему сокету релея.
            }
        }
        try {
            val (outbound, worker) = prepared.get(6, TimeUnit.SECONDS)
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

    private inline fun <T> idleTcpPhase(phase: String, block: () -> T): T {
        Log.i(TAG, "Idle TCP: phase=$phase outcome=started")
        val result = try {
            block()
        } catch (error: Throwable) {
            Log.i(TAG, "Idle TCP: phase=$phase outcome=failed error=${error.javaClass.simpleName}")
            throw error
        }
        Log.i(TAG, "Idle TCP: phase=$phase outcome=ok")
        return result
    }

    private fun <T> withSession(preservePrimary: Boolean = false, block: (UUID) -> T): T =
        withActivity(preservePrimary) { activity ->
            val session = start(activity)
            withCleanup(preservePrimary, cleanup = ::stop) { block(session) }
        }

    private fun <T> withActivity(
        preservePrimary: Boolean = false,
        block: (ActivityScenario<TransportTestActivity>) -> T,
    ): T {
        assertNull("CI должен пройти системное согласие в этом AVD", VpnService.prepare(instrumentation.targetContext))
        return ActivityScenario.launch(TransportTestActivity::class.java).use { activity ->
            withCleanup(preservePrimary, cleanup = {
                if (VpnController.currentSessionId != null && VpnController.state.value != VpnState.Idle) {
                    requestStop()
                    awaitState(VpnState.Idle)
                }
            }) { block(activity) }
        }
    }

    private inline fun <T> withCleanup(preservePrimary: Boolean, cleanup: () -> Unit, block: () -> T): T {
        var primary: Throwable? = null
        try {
            return block()
        } catch (error: Throwable) {
            if (preservePrimary) primary = error
            throw error
        } finally {
            finishCleanup(primary, cleanup)
        }
    }

    private inline fun finishCleanup(primary: Throwable?, cleanup: () -> Unit) {
        try {
            cleanup()
        } catch (error: Throwable) {
            if (primary == null) throw error
            if (primary !== error) primary.addSuppressed(error)
        }
    }

    private fun start(activity: ActivityScenario<TransportTestActivity>): UUID {
        activity.onActivity {
            assertEquals(VpnState.Idle, VpnController.state.value)
            val consent = VpnController.requestStart(it, target)
            if (consent != null) VpnController.abandonConsent(consent.id)
            assertNull(consent)
        }
        awaitState(VpnState.EngineRunning)
        fixture.assertOnlyFixtureRoute(connectivity, ip)
        return checkNotNull(VpnController.currentSessionId)
    }

    private fun stop() {
        if (VpnController.state.value != VpnState.Idle) {
            requestStop()
            awaitState(VpnState.Idle)
        }
        val final = snapshot()
        assertTrue(final.finalized)
        assertFalse(final.running)
        assertEquals(0, final.connections)
        assertEquals(final.openedTcp, final.closedTcp)
        assertEquals(final.openedUdp, final.closedUdp)
    }

    private fun requestStop() = instrumentation.runOnMainSync { VpnController.stop() }

    private fun awaitState(state: VpnState) = runBlocking {
        withTimeout(20_000) { VpnController.state.first { it == state } }
    }

    private fun awaitSnapshot(predicate: (TransportSnapshot) -> Boolean) = runBlocking {
        withTimeout(8_000) { VpnController.transport.filterNotNull().first(predicate) }
    }

    private fun awaitTransportJournal(sessionId: UUID) = runBlocking {
        withTimeout(8_000) {
            TransportDiagnostics.state.first { it.session?.sessionId == sessionId && it.session?.finished == true }
                .entries.filter { it.sessionId == sessionId }.map { it.text() }
        }
    }

    private fun verifyCounters(
        before: TransportSnapshot, sent: Int, received: Int, phase: String? = null, session: UUID? = null,
    ) {
        var lastObserved: TransportSnapshot? = null
        var lastEvaluated: Result<CounterObservation>? = null
        try {
            awaitSnapshot {
                if (phase != null) {
                    lastObserved = it
                    lastEvaluated = observeCounters { it }
                }
                it.sessionId == before.sessionId && it.tunSentPackets > before.tunSentPackets &&
                    it.tunReceivedPackets > before.tunReceivedPackets && it.sentBytes == before.sentBytes + sent &&
                    it.receivedBytes == before.receivedBytes + received
            }
        } catch (error: TimeoutCancellationException) {
            if (phase != null && session != null) {
                val current = observeCounters { VpnController.transport.value }
                reportCounterEvidence(error) { logCounterTimeout(phase, before, lastObserved, sent, received) }
                reportCounterObservation(phase, session, "last-evaluated", lastEvaluated, error)
                val timeoutSnapshot = current.getOrNull()?.snapshot
                val sameContent = if (timeoutSnapshot == null || lastObserved == null) {
                    "UNKNOWN"
                } else {
                    (timeoutSnapshot == lastObserved).toString()
                }
                reportCounterObservation(
                    phase, session, "timeout-current", current, error, "sameContentAsEvaluated=$sameContent",
                )
            }
            throw error
        }
    }

    private fun logCounterTimeout(
        phase: String, before: TransportSnapshot, observed: TransportSnapshot?, sent: Int, received: Int,
    ) {
        val expectedSent = before.sentBytes + sent
        val expectedReceived = before.receivedBytes + received
        val prefix = "Repeated sessions: phase=$phase wait=counters outcome=timeout"
        if (observed == null) {
            Log.i(TAG, "$prefix snapshot=UNKNOWN sentBytesExpected=$expectedSent receivedBytesExpected=$expectedReceived")
            return
        }
        Log.i(TAG, "$prefix snapshot=last-evaluated " +
            "sessionMatches=${observed.sessionId == before.sessionId} " +
            "sessionIdsPresent=${before.sessionId != null && observed.sessionId != null} " +
            "sentPacketsAdvanced=${observed.tunSentPackets > before.tunSentPackets} " +
            "sentPacketsBaseline=${before.tunSentPackets} sentPacketsObserved=${observed.tunSentPackets} " +
            "receivedPacketsAdvanced=${observed.tunReceivedPackets > before.tunReceivedPackets} " +
            "receivedPacketsBaseline=${before.tunReceivedPackets} receivedPacketsObserved=${observed.tunReceivedPackets} " +
            "sentBytesMatch=${observed.sentBytes == expectedSent} sentBytesExpected=$expectedSent " +
            "sentBytesObserved=${observed.sentBytes} " +
            "receivedBytesMatch=${observed.receivedBytes == expectedReceived} receivedBytesExpected=$expectedReceived " +
            "receivedBytesObserved=${observed.receivedBytes}")
    }

    private fun snapshot() = checkNotNull(VpnController.transport.value)

    private fun acceptedByFixture() = connect(COUNTER).use { DataInputStream(it.getInputStream()).readInt() }

    private fun connect(port: Int, readTimeout: Int = 8_000, preservePrimary: Boolean = false) =
        Socket(Proxy.NO_PROXY).apply {
            try {
                soTimeout = readTimeout
                connect(InetSocketAddress(ip, port), 5_000)
            } catch (error: IOException) {
                finishCleanup(error.takeIf { preservePrimary }) { close() }
                throw error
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
        const val BLOCKED_TCP = 39_056
        const val TCP_SYN_SENT = "02"
        val WHITESPACE = Regex("\\s+")
        const val COUNTER = 39_057
        const val SAMPLES = 281
    }
}

private fun blockedStopEvents(
    entries: List<VpnJournalEvent>,
    session: UUID,
    priorEventIds: Set<UUID>?,
    from: OffsetDateTime,
    through: OffsetDateTime,
): Map<VpnEventType, VpnJournalEvent?> {
    val fresh = entries.filter {
        priorEventIds != null && it.sessionId == session && it.id !in priorEventIds &&
            !it.time.isBefore(from) && !it.time.isAfter(through)
    }
    val stop = fresh.singleOrNull { it.type == VpnEventType.StopFromApp }
    return listOf(
        VpnEventType.StopFromApp, VpnEventType.TransportStopped,
        VpnEventType.TransportTunClosed, VpnEventType.Stopped,
    ).associateWith { type ->
        stop?.let { start ->
            fresh.singleOrNull { it.type == type && !it.time.isBefore(start.time) }
        }
    }
}
