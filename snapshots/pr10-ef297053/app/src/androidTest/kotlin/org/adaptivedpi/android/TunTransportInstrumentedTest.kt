package org.adaptivedpi.android

import android.app.Activity
import android.net.ConnectivityManager
import android.net.LinkProperties
import android.net.Network
import android.net.NetworkCapabilities
import android.net.RouteInfo
import android.net.VpnService
import android.os.Build
import android.os.Bundle
import android.os.SystemClock
import android.util.Log
import android.util.Base64
import androidx.test.core.app.ActivityScenario
import androidx.test.platform.app.InstrumentationRegistry
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.filterNotNull
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.withTimeoutOrNull
import org.adaptivedpi.android.vpn.ExperimentalTarget
import org.adaptivedpi.android.vpn.BasicTcpRelay
import org.adaptivedpi.android.vpn.RepeatedOriginHooks
import org.adaptivedpi.android.vpn.TransportSnapshot
import org.adaptivedpi.android.vpn.TransportTestHooks
import org.adaptivedpi.android.vpn.VpnController
import org.adaptivedpi.android.vpn.VpnSessionTerminal
import org.adaptivedpi.android.vpn.VpnState
import org.adaptivedpi.android.vpn.diagnostics.VpnEventHistory
import org.adaptivedpi.android.vpn.diagnostics.VpnEventType
import org.adaptivedpi.android.vpn.diagnostics.VpnJournalEvent
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.DataInputStream
import java.io.IOException
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetSocketAddress
import java.net.InetAddress
import java.net.Inet4Address
import java.net.Proxy
import java.net.Socket
import java.net.SocketTimeoutException
import java.util.UUID

class TunTransportInstrumentedTest {
    @Test
    fun protectedResourceProbeAvoidsTunAndVerifiesFixtureContent() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val args = InstrumentationRegistry.getArguments()
        val targetArgument = args.getString("transportTarget")
        if (args.getString("requireTransportFixture") == "true") assertNotNull("Нужен адрес стенда", targetArgument)
        assumeTrue("Нужен локальный HTTPS-стенд", targetArgument != null)
        val target = checkNotNull(targetArgument)
        val address = checkNotNull(ExperimentalTarget.parse(target))
        val cert = Base64.decode(checkNotNull(args.getString("transportCertificate")), Base64.DEFAULT)
        val connectivity = checkNotNull(instrumentation.targetContext.getSystemService(ConnectivityManager::class.java))
        ActivityScenario.launch(TransportTestActivity::class.java).use { scenario ->
            prepareVpn(scenario, false)
            val control = try {
                var operation: UUID? = null
                scenario.onActivity { activity ->
                    requireIdle()
                    check(VpnController.requestStart(activity, target) == null)
                    operation = VpnController.currentSessionId
                }
                observeAndroidVpnCheck(AndroidVpnCheck.ENGINE_READY, operation) {
                    val started = awaitTransition(
                        "Проверка маршрута пробы", VpnState.Starting, VpnState.TransportStarting, observation = this,
                    )
                    assertEquals(VpnState.EngineRunning, started)
                }
                assertOnlyFixtureRoute(connectivity, address)
                val before = snapshot()
                runBlocking {
                    val failure = TransportTestHooks.fixtureControlFailure(address, cert)
                    assertTrue(
                        "Контрольный запрос должен подтвердить содержимое" + (failure?.let { ": $it" } ?: ""),
                        failure == null,
                    )
                    val control = withTimeout(TIMEOUT.toLong()) {
                        VpnController.transport.first {
                            it != null && it.openedTcp > before.openedTcp && it.tunReceivedPackets > before.tunReceivedPackets
                        }!!
                    }
                    val probeFailure = TransportTestHooks.fixtureResourceFailure(address, cert, protected = true)
                    assertTrue(
                        "Штатная проба должна подтвердить то же содержимое" +
                            (probeFailure?.let { ": $it" } ?: ""),
                        probeFailure == null,
                    )
                    control
                }
            } finally {
                instrumentation.runOnMainSync { VpnController.stop() }
                assertEquals(VpnState.Idle, awaitTransition("Stop после пробы", VpnState.Stopping))
                awaitRouteRemoval(connectivity, address)
            }
            val after = snapshot()
            assertEquals(control.sessionId, after.sessionId)
            assertTrue("Для сравнения нужен окончательный снимок", after.finalized)
            assertEquals("Штатная проба открыла соединение релея", control.openedTcp, after.openedTcp)
        }
    }

    @Test
    fun tcpUdpAndDnsTraverseTunAcrossTwoSessions() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val arguments = InstrumentationRegistry.getArguments()
        val targetArg = arguments.getString("transportTarget")
        if (arguments.getString("requireTransportFixture") == "true") {
            assertNotNull("Нужно передать transportTarget", targetArg)
        }
        assumeTrue("Нужен локальный стенд и аргумент transportTarget", targetArg != null)
        val target = checkNotNull(targetArg)
        val ip = checkNotNull(ExperimentalTarget.parse(target))
        val connectivity = checkNotNull(instrumentation.targetContext.getSystemService(ConnectivityManager::class.java))
        ActivityScenario.launch(TransportTestActivity::class.java).use { scenario ->
            prepareVpn(scenario, arguments.getString("waitForVpnConsent") == "true")
            reportPhase("Проверка маршрута и доступности стенда до VPN")
            observeBasicTunAwait(BasicTunAwait.BEFORE_VPN_ROUTE_REMOVAL, 0) {
                awaitRouteRemoval(connectivity, ip)
            }
            exchangeAll(ip) { protocol, sent, received ->
                Log.i(TAG, "Стенд доступен до VPN: $protocol $sent/$received байт")
            }
            var previousDefault: Network? = null
            repeat(2) { index ->
                val session = "Сеанс ${index + 1}"
                var ownsSession = false
                var operation: UUID? = null
                var failure: Throwable? = null
                var activeTcp: Socket? = null
                var activeUdp: DatagramSocket? = null
                var tcpWitness: BasicTcpWitness? = null
                var tcpAttemptAt: Long? = null
                var tcpEchoAt: Long? = null
                var testStopAt: Long? = null
                try {
                    val beforeStart = try {
                        visibleBasicNetworks(connectivity, previousDefault)
                    } catch (_: RuntimeException) {
                        throw basicReadinessFailure(index + 1, BasicVpnReadinessReason.BASELINE_UNAVAILABLE)
                    }
                    scenario.onActivity { activity ->
                        requireIdle()
                        reportPhase("$session: запрашиваю запуск транспорта")
                        val consent = VpnController.requestStart(activity, target)
                        if (consent != null) {
                            VpnController.abandonConsent(consent.id)
                            error("$session: VPN-разрешение отозвано перед запуском. Повторите тест.")
                        }
                        assertEquals("$session: контроллер не принял запуск. ${vpnDetails()}", VpnState.Starting, VpnController.state.value)
                        ownsSession = true
                        operation = VpnController.currentSessionId
                    }
                    observeAndroidVpnCheck(AndroidVpnCheck.ENGINE_READY, operation) {
                        val started = awaitTransition(
                            "$session: запуск", VpnState.Starting, VpnState.TransportStarting, observation = this,
                        )
                        assertEquals("$session: ожидался EngineRunning. ${vpnDetails()}", VpnState.EngineRunning, started)
                    }
                    val activeOperation = checkNotNull(operation)
                    reportPhase("$session: движок запущен, проверяю маршрут TUN")
                    val readinessDeadline = BasicVpnRouteDeadline(SystemClock.elapsedRealtimeNanos(), TIMEOUT)
                    val routeSource = AndroidBasicVpnRouteSource(instrumentation, connectivity, activeOperation, ip)
                    val readiness = BasicVpnRouteReadiness(
                        routeSource,
                        instrumentation.targetContext.applicationInfo.uid,
                        beforeStart,
                    )
                    val ready = observeBasicTunAwait(BasicTunAwait.ROUTE_INSTALL, index + 1) {
                        awaitBasicVpnRoute(readiness, readinessDeadline, index + 1)
                    }
                    previousDefault = ready.network
                    var before = basicRunningBaseline(index + 1, routeSource::runningSnapshot)
                    tcpWitness = BasicTcpWitness(activeOperation, connectivity, ip,
                        instrumentation.targetContext.applicationInfo.uid)
                    var tcpSource = BasicTunTcpSource.UNAVAILABLE
                    exchangeAll(ip, tcpWitness = tcpWitness, beforeTcpConnect = {
                        val readback = readiness.sample(ready)
                        val readbackAt = SystemClock.elapsedRealtimeNanos()
                        val reason = when {
                            readinessDeadline.remainingMillis(readbackAt) == 0L -> BasicVpnReadinessReason.DEADLINE_EXPIRED
                            readback.ready == null -> checkNotNull(readback.reason)
                            else -> null
                        }
                        if (reason != null) throw basicReadinessFailure(index + 1, reason)
                        tcpAttemptAt = readbackAt
                    }, onVerifiedTcp = { client ->
                        tcpEchoAt = SystemClock.elapsedRealtimeNanos()
                        tcpSource = runCatching { basicTunTcpSource(client.localAddress) }
                            .getOrDefault(BasicTunTcpSource.UNAVAILABLE)
                    }) { protocol, sent, received ->
                        val stage = when (protocol) {
                            "TCP" -> BasicTunAwait.TCP_COUNTERS
                            "UDP" -> BasicTunAwait.UDP_ECHO_COUNTERS
                            "DNS/UDP" -> BasicTunAwait.DNS_UDP_COUNTERS
                            else -> BasicTunAwait.OTHER_COUNTERS
                        }
                        val after = observeBasicTunAwait(stage, index + 1) {
                            verifyTunAdvanced(activeOperation, before, sent, received, tcpSource.takeIf { protocol == "TCP" })
                        }
                        Log.i(TAG, "Сеанс ${index + 1}: $protocol $sent/$received байт, TUN " +
                            "+${after.tunSentPackets - before.tunSentPackets}/+${after.tunReceivedPackets - before.tunReceivedPackets}")
                        reportProgress("session${index + 1}=$protocol:$sent/$received")
                        before = after
                    }
                    assertTrue(before.transferred)
                    val tcp = Socket(Proxy.NO_PROXY).also { activeTcp = it }
                    val udp = DatagramSocket().also { activeUdp = it }
                    assertArrayEquals(byteArrayOf(71), exchangeTcp(tcp, ip, byteArrayOf(71)))
                    assertArrayEquals(byteArrayOf(72), exchangeUdp(udp, ip, 39_052, byteArrayOf(72)))
                    observeBasicTunAwait(BasicTunAwait.CONNECTIONS_OPEN, index + 1) {
                        runBlocking {
                            withTimeout(TIMEOUT.toLong()) {
                                VpnController.transport.first { current ->
                                    current != null &&
                                        basicTunSnapshotMatches(current, activeOperation, VpnController.state.value) &&
                                        current.openedTcp > before.openedTcp &&
                                        current.openedUdp > before.openedUdp && current.openedTcp > current.closedTcp &&
                                        current.openedUdp > current.closedUdp
                                }
                            }
                        }
                    }
                    reportPhase("$session: TCP и UDP подтверждены открытыми перед Stop")
                } catch (error: Throwable) {
                    failure = error
                    if (tcpAttemptAt != null) runCatching { tcpWitness?.attach(error) }
                    Log.w(TAG, "$session: ${error.javaClass.simpleName}. ${vpnDetails()}")
                    throw error
                } finally {
                    if (ownsSession) {
                        try {
                            reportPhase("$session: запрашиваю остановку")
                            instrumentation.runOnMainSync {
                                testStopAt = SystemClock.elapsedRealtimeNanos()
                                VpnController.stop()
                            }
                            val stopped = awaitTransition("$session: остановка", VpnState.Stopping)
                            observeBasicTunAwait(BasicTunAwait.AFTER_STOP_ROUTE_REMOVAL, index + 1) {
                                awaitRouteRemoval(connectivity, ip)
                            }
                            failure?.let { primary ->
                                runCatching {
                                    primary.suppressed.filterIsInstance<BasicTunCounterEvidence>().singleOrNull()
                                        ?.attachFinal(primary, VpnController.transport.value)
                                }
                            }
                            if (failure == null) {
                                assertEquals("$session: не завершён штатно. ${vpnDetails()}", VpnState.Idle, stopped)
                                val final = snapshot()
                                assertEquals(operation, final.sessionId)
                                assertFalse(final.running)
                                assertTrue("$session: счётчики TUN должны быть итоговыми", final.finalized)
                                assertTrue(final.transferred)
                                assertEquals(0, final.connections)
                                reportPhase("$session: маршрут снят, активных соединений 0")
                                reportProgress("session${index + 1}=closed")
                            }
                        } catch (cleanup: Throwable) {
                            Log.w(TAG, "$session: ошибка остановки ${cleanup.javaClass.simpleName}. ${vpnDetails()}")
                            if (failure == null) throw cleanup
                            failure.addSuppressed(cleanup)
                        } finally {
                            failure?.let { primary ->
                                runCatching {
                                    val connectFailure = tcpWitness?.connectFailureObservation(primary)
                                    val countersFailed = primary.suppressed.any { it is BasicTunPathEvidence }
                                    if (countersFailed || connectFailure != null) {
                                        val terminal = VpnController.sessionTerminal.value
                                        if (countersFailed) primary.addSuppressed(BasicTunShutdownEvidence(
                                            operation, terminal,
                                            VpnEventHistory.state.value.entries, tcpAttemptAt, tcpEchoAt, testStopAt,
                                        ))
                                        basicTunNetworkStopEvidence(
                                            operation, terminal, index + 1, tcpAttemptAt, tcpEchoAt, testStopAt,
                                            connectFailure,
                                        )?.let(primary::addSuppressed)
                                    }
                                }
                            }
                            try { activeTcp?.close() } finally { activeUdp?.close() }
                        }
                    }
                }
            }
        }
    }

    private fun prepareVpn(scenario: ActivityScenario<TransportTestActivity>, waitForConsent: Boolean) {
        var consentResult: StateFlow<Int?>? = null
        scenario.onActivity { activity ->
            requireIdle()
            val request = VpnService.prepare(activity)
            if (request == null) {
                reportPhase("Разрешение VPN уже выдано")
            } else {
                check(waitForConsent) { "Требуется системное согласие VPN. ${vpnDetails()}" }
                reportPhase("Открываю системный запрос на разрешение VPN")
                consentResult = activity.consentResult
                activity.launchConsent(request)
            }
        }
        consentResult?.let { result ->
            val code = runBlocking { withTimeoutOrNull(120_000) { result.filterNotNull().first() } }
            check(code != null) { "За две минуты не получен ответ на системный запрос VPN. ${vpnDetails()}" }
            reportPhase("Получен результат системного запроса VPN, код $code")
            assertEquals("Системное разрешение VPN не подтверждено. ${vpnDetails()}", Activity.RESULT_OK, code)
            InstrumentationRegistry.getInstrumentation().waitForIdleSync()
            scenario.onActivity { assertNull("Разрешение VPN недоступно после подтверждения", VpnService.prepare(it)) }
        }
    }

    private fun requireIdle() = observeAndroidVpnCheck(AndroidVpnCheck.IDLE_PRECONDITION) {
        observed = VpnController.state.value
        check(observed == VpnState.Idle) {
            "Занят контроллер VPN. Остановите действующий сеанс перед тестом. ${vpnDetails()}"
        }
    }

    private fun reportPhase(message: String) {
        val status = "$message. Состояние VPN: ${VpnController.state.value}"
        Log.i(TAG, status)
        InstrumentationRegistry.getInstrumentation().sendStatus(2, Bundle().apply {
            putString("transportPhase", status)
        })
    }

    private fun vpnDetails(): String {
        val events = VpnEventHistory.state.value.entries.take(12).joinToString(", ") {
            listOfNotNull(it.type.name, it.state?.name, it.code?.name).joinToString("/")
        }
        return "Состояние VPN: ${VpnController.state.value}. События VPN: $events"
    }

    private fun reportProgress(value: String) {
        InstrumentationRegistry.getInstrumentation().sendStatus(2, Bundle().apply {
            putString("transportProgress", value)
        })
    }

    internal enum class UdpExchange { UDP_ECHO, DNS_UDP }

    internal data class TcpTrace(val session: UUID, val attempt: Int) {
        init { require(attempt in 0..127) }

        val port = 39_060 + attempt

        fun record(phase: String, result: String, received: Int) {
            Log.i("TunTransportTest", "TCP_TRACE session=$session attempt=$attempt phase=$phase result=$result received=$received")
        }
    }

    internal fun exchangeAll(
        ip: InetAddress,
        onTcpFailure: ((String, IOException) -> Unit)? = null,
        onUdpReceiveTimeout: ((UdpExchange) -> Unit)? = null,
        tcpReadAttempt: Int? = null,
        originOrdinal: Int? = null,
        trace: TcpTrace? = null,
        onVerifiedTcp: ((Socket) -> Unit)? = null,
        tcpWitness: BasicTcpWitness? = null,
        beforeTcpConnect: (() -> Unit)? = null,
        verified: (String, Int, Int) -> Unit,
    ) {
        val tcp = if (originOrdinal != null) org.adaptivedpi.android.vpn.RepeatedOriginHooks.bytes("TCP", false, originOrdinal) else if (tcpReadAttempt == null) {
            byteArrayOf(1, 2, 3, 4, 97)
        } else {
            // TCR1 and the ordinal occupy the same five bytes as the untagged echo.
            byteArrayOf(0x54, 0x43, 0x52, 0x31, tcpReadAttempt.toByte())
        }
        try {
            Socket(Proxy.NO_PROXY).use { client ->
                runCatching { tcpWitness?.begin(tcp) }
                val response = exchangeTcp(client, ip, tcp, onTcpFailure, trace, tcpWitness, beforeTcpConnect) {
                    if (originOrdinal != null) runCatching { RepeatedOriginHooks.connected(client, "TCP", originOrdinal) }
                    runCatching { tcpWitness?.connected(client) }
                }
                try {
                    assertArrayEquals("TCP echo", tcp, response)
                } catch (failure: AssertionError) {
                    trace?.record("read", "PayloadMismatch", response.size)
                    throw failure
                }
                trace?.record("read", "ok", response.size)
                onVerifiedTcp?.invoke(client)
                runCatching { tcpWitness?.verified(client) }
                if (originOrdinal != null) runCatching { RepeatedOriginHooks.verified(client); RepeatedOriginHooks.closed(client) }
            }
        } finally {
            runCatching { tcpWitness?.finish() }
        }
        verified("TCP", tcp.size, tcp.size)

        val udp = originOrdinal?.let { org.adaptivedpi.android.vpn.RepeatedOriginHooks.bytes("UDP", false, it) } ?: byteArrayOf(5, 4, 3, 2, -14)
        DatagramSocket().use { client ->
            val reply = exchangeUdp(client, ip, 39_052, udp, afterConnect = {
                if (originOrdinal != null) runCatching { org.adaptivedpi.android.vpn.RepeatedOriginHooks.connected(client, "UDP", originOrdinal) }
            }) {
                onUdpReceiveTimeout?.invoke(UdpExchange.UDP_ECHO)
            }
            assertArrayEquals("UDP echo", udp, reply)
            if (originOrdinal != null) runCatching { org.adaptivedpi.android.vpn.RepeatedOriginHooks.verified(client); org.adaptivedpi.android.vpn.RepeatedOriginHooks.closed(client) }
        }
        verified("UDP", udp.size, udp.size)

        val dns = originOrdinal?.let { org.adaptivedpi.android.vpn.RepeatedOriginHooks.bytes("DNS", false, it) } ?: byteArrayOf(
            0x12, 0x34, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0,
            7, 101, 120, 97, 109, 112, 108, 101, 4, 116, 101, 115, 116, 0, 0, 1, 0, 1,
        )
        val dnsReply = dns.copyOf().apply {
            this[2] = 0x81.toByte()
            this[3] = 0x80.toByte()
            this[7] = 1
        } + byteArrayOf(0xc0.toByte(), 12, 0, 1, 0, 1, 0, 0, 0, 60, 0, 4, 192.toByte(), 0, 2, 45)
        DatagramSocket().use { client ->
            val reply = exchangeUdp(client, ip, 39_053, dns, afterConnect = {
                if (originOrdinal != null) runCatching { org.adaptivedpi.android.vpn.RepeatedOriginHooks.connected(client, "DNS", originOrdinal) }
            }) {
                onUdpReceiveTimeout?.invoke(UdpExchange.DNS_UDP)
            }
            assertArrayEquals("DNS A через UDP", dnsReply, reply)
            if (originOrdinal != null) runCatching { org.adaptivedpi.android.vpn.RepeatedOriginHooks.verified(client); org.adaptivedpi.android.vpn.RepeatedOriginHooks.closed(client) }
        }
        verified("DNS/UDP", dns.size, dnsReply.size)
    }

    private fun exchangeTcp(
        client: Socket,
        ip: InetAddress,
        payload: ByteArray,
        onFailure: ((String, IOException) -> Unit)? = null,
        trace: TcpTrace? = null,
        tcpWitness: BasicTcpWitness? = null,
        beforeConnect: (() -> Unit)? = null,
        afterConnect: () -> Unit = {},
    ): ByteArray {
        client.soTimeout = TIMEOUT
        var phase = "tcpConnect"
        var received = 0
        try {
            trace?.record("connect", "start", 0)
            runCatching { tcpWitness?.connectStarting() }
            beforeConnect?.invoke()
            try {
                client.connect(InetSocketAddress(ip, trace?.port ?: 39_052), TIMEOUT)
            } catch (error: IOException) {
                runCatching { tcpWitness?.connectFailed(error) }
                throw error
            }
            trace?.record("connect", "ok", 0)
            runCatching { tcpWitness?.connectFinished() }
            afterConnect()
            phase = "tcpWrite"
            client.getOutputStream().write(payload)
            trace?.record("write", "ok", 0)
            phase = "tcpReadFully"
            return ByteArray(payload.size).also { response ->
                val input = DataInputStream(client.getInputStream())
                if (trace == null) {
                    input.readFully(response)
                } else {
                    while (received < response.size) {
                        val count = input.read(response, received, response.size - received)
                        if (count < 0) throw java.io.EOFException()
                        received += count
                    }
                }
            }
        } catch (error: IOException) {
            val tracePhase = when (phase) {
                "tcpConnect" -> "connect"
                "tcpWrite" -> "write"
                else -> "read"
            }
            trace?.record(tracePhase, error.javaClass.simpleName, received)
            onFailure?.invoke(phase, error)
            throw error
        }
    }

    private fun exchangeUdp(
        client: DatagramSocket,
        ip: InetAddress,
        port: Int,
        payload: ByteArray,
        afterConnect: () -> Unit = {},
        onReceiveTimeout: (() -> Unit)? = null,
    ): ByteArray {
        client.soTimeout = TIMEOUT
        client.connect(InetSocketAddress(ip, port))
        afterConnect()
        client.send(DatagramPacket(payload, payload.size))
        val packet = DatagramPacket(ByteArray(512), 512)
        try {
            client.receive(packet)
        } catch (error: SocketTimeoutException) {
            try {
                onReceiveTimeout?.invoke()
            } finally {
                throw error
            }
        }
        return packet.data.copyOf(packet.length)
    }

    internal fun assertOnlyFixtureRoute(connectivity: ConnectivityManager, ip: InetAddress) = runBlocking {
        val link = withTimeout(TIMEOUT.toLong()) {
            while (true) {
                val found = findVpnRoute(connectivity, ip)
                if (found != null) return@withTimeout found
                delay(100)
            }
            error("Недостижимый код")
        }
        val routes = link.routes.filter {
            Build.VERSION.SDK_INT < 33 || it.type == RouteInfo.RTN_UNICAST
        }
        assertTrue("Нужен явный /32 к стенду", routes.any { it.destination.address == ip && it.destination.prefixLength == 32 })
        assertTrue("Неожиданный захватываемый маршрут", routes.all {
            val address = it.destination.address
            address is Inet4Address && it.destination.prefixLength == 32 &&
                (address == ip || address.address.contentEquals(byteArrayOf(192.toByte(), 0, 2, 1)))
        })
    }

    private fun awaitRouteRemoval(connectivity: ConnectivityManager, ip: InetAddress) = runBlocking {
        withTimeout(TIMEOUT.toLong()) {
            while (findVpnRoute(connectivity, ip) != null) delay(100)
        }
    }

    @Suppress("DEPRECATION")
    private fun visibleBasicNetworks(connectivity: ConnectivityManager, previous: Network?): Set<Network> =
        connectivity.allNetworks.toSet().let { if (previous == null) it else it + previous }

    private fun awaitBasicVpnRoute(
        readiness: BasicVpnRouteReadiness<Network>, deadline: BasicVpnRouteDeadline, session: Int,
    ): BasicVpnRouteReadiness.Ready<Network> = runBlocking {
        var reason = BasicVpnReadinessReason.DEFAULT_UNAVAILABLE
        val startingBudget = deadline.remainingMillis(SystemClock.elapsedRealtimeNanos())
        if (startingBudget == 0L) throw basicReadinessFailure(session, BasicVpnReadinessReason.DEADLINE_EXPIRED)
        try {
            withTimeout(startingBudget) {
                while (true) {
                    val result = readiness.sample()
                    val remaining = deadline.remainingMillis(SystemClock.elapsedRealtimeNanos())
                    result.reason?.let { reason = it }
                    if (remaining == 0L) {
                        throw basicReadinessFailure(session, result.reason ?: BasicVpnReadinessReason.DEADLINE_EXPIRED)
                    }
                    result.ready?.let { return@withTimeout it }
                    delay(minOf(100, remaining))
                }
                error("Недостижимый код")
            }
        } catch (error: TimeoutCancellationException) {
            error.addSuppressed(BasicVpnReadinessEvidence(reason))
            throw error
        }
    }

    private fun basicRunningBaseline(session: Int, running: () -> TransportSnapshot?): TransportSnapshot {
        val snapshot = try {
            running()
        } catch (_: RuntimeException) {
            throw basicReadinessFailure(session, BasicVpnReadinessReason.READBACK_UNAVAILABLE)
        }
        return snapshot ?: throw basicReadinessFailure(session, BasicVpnReadinessReason.OPERATION_NOT_RUNNING)
    }

    private fun basicReadinessFailure(session: Int, reason: BasicVpnReadinessReason): AssertionError =
        AssertionError("Android не подтвердил готовность VPN по умолчанию для Basic").apply {
            addSuppressed(BasicTunAwaitEvidence(BasicTunAwait.ROUTE_INSTALL, session))
            addSuppressed(BasicVpnReadinessEvidence(reason))
        }

    @Suppress("DEPRECATION")
    private fun findVpnRoute(connectivity: ConnectivityManager, ip: InetAddress): LinkProperties? =
        connectivity.allNetworks.asSequence().filter {
            connectivity.getNetworkCapabilities(it)?.hasTransport(NetworkCapabilities.TRANSPORT_VPN) == true
        }.mapNotNull(connectivity::getLinkProperties).firstOrNull { link ->
            link.routes.any { it.destination.address == ip && it.destination.prefixLength == 32 }
        }

    private fun snapshot(): TransportSnapshot {
        assertNotNull(VpnController.transport.value)
        return checkNotNull(VpnController.transport.value)
    }

    private fun verifyTunAdvanced(
        operation: UUID,
        before: TransportSnapshot,
        sent: Int,
        received: Int,
        tcpSource: BasicTunTcpSource?,
    ): TransportSnapshot {
        val expectedSent = before.sentBytes + sent
        val expectedReceived = before.receivedBytes + received
        var lastEvaluated: TransportSnapshot? = null
        return try {
            runBlocking {
                withTimeout(TIMEOUT.toLong()) {
                    VpnController.transport.first { current ->
                        lastEvaluated = current
                        current != null && basicTunSnapshotMatches(current, operation, VpnController.state.value) &&
                            current.tunSentPackets > before.tunSentPackets &&
                            current.tunReceivedPackets > before.tunReceivedPackets &&
                            current.sentBytes == expectedSent && current.receivedBytes == expectedReceived
                    }!!
                }
            }
        } catch (error: TimeoutCancellationException) {
            runCatching {
                error.addSuppressed(BasicTunCounterEvidence(before, lastEvaluated, expectedSent, expectedReceived))
                if (tcpSource != null) {
                    error.addSuppressed(BasicTunPathEvidence(before, lastEvaluated, tcpSource))
                }
            }
            throw error
        }
    }

    private fun awaitTransition(
        phase: String,
        vararg pending: VpnState,
        observation: AndroidVpnObservation? = null,
    ): VpnState = runBlocking {
        withTimeoutOrNull(20_000) {
            VpnController.state.first { state ->
                observation?.observed = state
                reportPhase("$phase, переход $state")
                state !in pending
            }
        } ?: run {
            observation?.limitExpired = true
            error("$phase: переход не завершён за 20 секунд. ${vpnDetails()}")
        }
    }

    private companion object {
        const val TIMEOUT = 8_000
        const val TAG = "TunTransportTest"
    }
}

private enum class BasicTunAwait {
    BEFORE_VPN_ROUTE_REMOVAL,
    ROUTE_INSTALL,
    TCP_COUNTERS,
    UDP_ECHO_COUNTERS,
    DNS_UDP_COUNTERS,
    OTHER_COUNTERS,
    CONNECTIONS_OPEN,
    AFTER_STOP_ROUTE_REMOVAL,
}

private inline fun <T> observeBasicTunAwait(stage: BasicTunAwait, session: Int, block: () -> T): T {
    try {
        return block()
    } catch (error: TimeoutCancellationException) {
        // Keep the original timeout and its stack. This diagnostic carries only the test stage.
        runCatching { error.addSuppressed(BasicTunAwaitEvidence(stage, session)) }
        throw error
    }
}

private class BasicTunAwaitEvidence(stage: BasicTunAwait, session: Int) :
    Exception("stage=${stage.name} session=$session", null, false, false)

private class BasicTunCounterEvidence(
    private val before: TransportSnapshot,
    lastEvaluated: TransportSnapshot?,
    expectedSent: Long,
    expectedReceived: Long,
) : Exception(
    if (lastEvaluated == null) {
        "snapshot=ABSENT"
    } else {
        "snapshot=PRESENT " +
            "tunSentPackets=${basicTunCounterRelation(lastEvaluated.tunSentPackets, before.tunSentPackets)} " +
            "tunReceivedPackets=${basicTunCounterRelation(lastEvaluated.tunReceivedPackets, before.tunReceivedPackets)} " +
            "sentBytes=${basicTunCounterRelation(lastEvaluated.sentBytes, expectedSent)} " +
            "receivedBytes=${basicTunCounterRelation(lastEvaluated.receivedBytes, expectedReceived)}"
    },
    null,
    false,
    false,
) {
    fun attachFinal(primary: Throwable, final: TransportSnapshot?) {
        val message = when {
            final == null -> "final=ABSENT"
            before.sessionId == null || final.sessionId != before.sessionId -> "final=UNMATCHED"
            !final.finalized -> "final=UNFINALIZED"
            else -> "final=MATCHED " +
                "tunSent=${basicTunCounterRelation(final.tunSentPackets, before.tunSentPackets)} " +
                "tunReceived=${basicTunCounterRelation(final.tunReceivedPackets, before.tunReceivedPackets)} " +
                "sent=${basicTunCounterRelation(final.sentBytes, before.sentBytes)} " +
                "received=${basicTunCounterRelation(final.receivedBytes, before.receivedBytes)} " +
                "openedTcp=${basicTunCounterRelation(final.openedTcp, before.openedTcp)}"
        }
        primary.addSuppressed(BasicTunFinalCounterEvidence(message))
    }
}

private class BasicTunFinalCounterEvidence(message: String) : Exception(message, null, false, false)

private enum class BasicTunTcpSource { TUN_ADDRESS, OTHER_ADDRESS, UNAVAILABLE }

private fun basicTunTcpSource(address: InetAddress?): BasicTunTcpSource = when {
    address == null || address.isAnyLocalAddress -> BasicTunTcpSource.UNAVAILABLE
    address.address.contentEquals(byteArrayOf(192.toByte(), 0, 2, 1)) -> BasicTunTcpSource.TUN_ADDRESS
    else -> BasicTunTcpSource.OTHER_ADDRESS
}

private class BasicTunPathEvidence(
    before: TransportSnapshot,
    last: TransportSnapshot?,
    source: BasicTunTcpSource,
) : Exception(
    "tcpSource=${source.name} " + when {
        last == null -> "observation=ABSENT"
        before.sessionId == null || last.sessionId != before.sessionId -> "observation=UNMATCHED"
        else -> "observation=${if (last === before) "BASELINE_INSTANCE" else "OTHER_INSTANCE"} " +
            "running=${last.running} openedTcp=${basicTunCounterRelation(last.openedTcp, before.openedTcp)} " +
            "sentFromBaseline=${basicTunCounterRelation(last.sentBytes, before.sentBytes)} " +
            "receivedFromBaseline=${basicTunCounterRelation(last.receivedBytes, before.receivedBytes)}"
    },
    null,
    false,
    false,
)

private fun basicTunCounterRelation(actual: Long, reference: Long): String = when {
    actual < reference -> "BELOW"
    actual > reference -> "ABOVE"
    else -> "EXACT"
}

private class BasicTunShutdownEvidence(
    operation: UUID?,
    terminal: VpnSessionTerminal?,
    events: List<VpnJournalEvent>,
    attemptAt: Long?,
    echoAt: Long?,
    testStopAt: Long?,
) : Exception(
    basicTunShutdownMessage(operation, terminal, events, attemptAt, echoAt, testStopAt),
    null,
    false,
    false,
)

internal data class BasicTcpConnectFailureObservation(val atNs: Long, val running: Boolean)

internal fun basicTunNetworkStopEvidence(
    operation: UUID?,
    terminal: VpnSessionTerminal?,
    session: Int,
    attemptAt: Long?,
    echoAt: Long?,
    testStopAt: Long?,
    connectFailure: BasicTcpConnectFailureObservation? = null,
): Throwable? {
    if (operation == null || terminal?.sessionId != operation) return null
    val shutdownAt = terminal.shutdownStartedAtNanos ?: return null
    val stop = terminal.networkStop
    val stage = if (connectFailure == null) "TCP_COUNTERS" else "TCP_CONNECT"
    val phase = if (connectFailure == null) basicTunShutdownPhase(shutdownAt, attemptAt, echoAt, testStopAt)
        else basicTcpConnectShutdownPhase(shutdownAt, attemptAt, connectFailure.atNs, testStopAt)
    val live = when (connectFailure?.running) {
        null -> "NOT_APPLICABLE"
        true -> "RUNNING"
        false -> "UNAVAILABLE"
    }
    val binding = "stage=$stage session=$session shutdownPhase=$phase liveAtConnectFailure=$live"
    if (stop == null) {
        if (connectFailure?.running != true || !terminal.userStopAccepted || phase != "AFTER_TEST_STOP_REQUEST") return null
        return BasicTunNetworkStopEvidence("$binding outcome=TEST_STOP_AFTER_CONNECT_FAILURE")
    }
    if (terminal.userStopAccepted) return null
    return BasicTunNetworkStopEvidence(
        "$binding outcome=NETWORK_STOP trigger=${stop.trigger.name} signal=${stop.signal.name} " +
            "selectedAvailability=${stop.selectedAvailability.name} defaultRelation=${stop.defaultRelation.name} " +
            "usedStartupFallback=${stop.usedStartupFallback} consistentRead=${stop.consistentRead} rechecked=${stop.rechecked}",
    )
}

private fun basicTcpConnectShutdownPhase(shutdownAt: Long, attemptAt: Long?, failedAt: Long, testStopAt: Long?): String =
    when {
        attemptAt == null || testStopAt == null || attemptAt >= failedAt || failedAt >= testStopAt -> "UNAVAILABLE"
        shutdownAt == attemptAt || shutdownAt == failedAt || shutdownAt == testStopAt -> "UNAVAILABLE"
        shutdownAt < attemptAt -> "BEFORE_TCP_ATTEMPT"
        shutdownAt < failedAt -> "DURING_TCP_ATTEMPT"
        shutdownAt < testStopAt -> "AFTER_CONNECT_FAILURE_BEFORE_TEST_STOP"
        else -> "AFTER_TEST_STOP_REQUEST"
    }

private class BasicTunNetworkStopEvidence(message: String) : Exception(message, null, false, false)

private fun basicTunShutdownMessage(
    operation: UUID?,
    terminal: VpnSessionTerminal?,
    events: List<VpnJournalEvent>,
    attemptAt: Long?,
    echoAt: Long?,
    testStopAt: Long?,
): String {
    if (operation == null) return "terminal=UNAVAILABLE networkEvent=UNAVAILABLE"
    val networkEvents = events.asSequence().filter { it.sessionId == operation }.map { it.type }.toSet()
    val networkEvent = when {
        VpnEventType.TransportNetworkLost in networkEvents && VpnEventType.TransportNetworkChanged in networkEvents -> "MULTIPLE"
        VpnEventType.TransportNetworkLost in networkEvents -> "LOST"
        VpnEventType.TransportNetworkChanged in networkEvents -> "CHANGED"
        else -> "UNAVAILABLE"
    }
    if (terminal?.sessionId != operation) return "terminal=UNAVAILABLE networkEvent=$networkEvent"
    val phase = basicTunShutdownPhase(terminal.shutdownStartedAtNanos, attemptAt, echoAt, testStopAt)
    return "terminal=MATCHED shutdownPhase=$phase userStopAccepted=${terminal.userStopAccepted} " +
        "state=${terminal.state.name} diagnostic=${terminal.failure?.name ?: "UNAVAILABLE"} networkEvent=$networkEvent"
}

private fun basicTunShutdownPhase(shutdownAt: Long?, attemptAt: Long?, echoAt: Long?, testStopAt: Long?): String =
    when {
        shutdownAt == null || attemptAt == null || echoAt == null || testStopAt == null -> "UNAVAILABLE"
        attemptAt >= echoAt || echoAt >= testStopAt -> "UNAVAILABLE"
        shutdownAt == attemptAt || shutdownAt == echoAt || shutdownAt == testStopAt -> "UNAVAILABLE"
        shutdownAt < attemptAt -> "BEFORE_TCP_ATTEMPT"
        shutdownAt < echoAt -> "DURING_TCP_ATTEMPT"
        shutdownAt < testStopAt -> "AFTER_ECHO_BEFORE_TEST_STOP"
        else -> "AFTER_TEST_STOP_REQUEST"
    }
