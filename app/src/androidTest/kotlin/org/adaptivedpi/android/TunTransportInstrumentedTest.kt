package org.adaptivedpi.android

import android.app.Activity
import android.net.ConnectivityManager
import android.net.LinkProperties
import android.net.NetworkCapabilities
import android.net.RouteInfo
import android.net.VpnService
import android.os.Build
import android.os.Bundle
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
import org.adaptivedpi.android.vpn.TransportSnapshot
import org.adaptivedpi.android.vpn.TransportTestHooks
import org.adaptivedpi.android.vpn.VpnController
import org.adaptivedpi.android.vpn.VpnState
import org.adaptivedpi.android.vpn.diagnostics.VpnEventHistory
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
                scenario.onActivity { activity ->
                    requireIdle()
                    check(VpnController.requestStart(activity, target) == null)
                }
                assertEquals(VpnState.EngineRunning, awaitTransition("Проверка маршрута пробы", VpnState.Starting, VpnState.TransportStarting))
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
            repeat(2) { index ->
                val session = "Сеанс ${index + 1}"
                var ownsSession = false
                var failure: Throwable? = null
                var activeTcp: Socket? = null
                var activeUdp: DatagramSocket? = null
                try {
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
                    }
                    val started = awaitTransition("$session: запуск", VpnState.Starting, VpnState.TransportStarting)
                    assertEquals("$session: ожидался EngineRunning. ${vpnDetails()}", VpnState.EngineRunning, started)
                    reportPhase("$session: движок запущен, проверяю маршрут TUN")
                    observeBasicTunAwait(BasicTunAwait.ROUTE_INSTALL, index + 1) {
                        assertOnlyFixtureRoute(connectivity, ip)
                    }
                    var before = snapshot()
                    assertTrue(before.running)
                    exchangeAll(ip) { protocol, sent, received ->
                        val stage = when (protocol) {
                            "TCP" -> BasicTunAwait.TCP_COUNTERS
                            "UDP" -> BasicTunAwait.UDP_ECHO_COUNTERS
                            "DNS/UDP" -> BasicTunAwait.DNS_UDP_COUNTERS
                            else -> BasicTunAwait.OTHER_COUNTERS
                        }
                        val after = observeBasicTunAwait(stage, index + 1) {
                            verifyTunAdvanced(before, sent, received)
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
                                    current != null && current.openedTcp > before.openedTcp &&
                                        current.openedUdp > before.openedUdp && current.openedTcp > current.closedTcp &&
                                        current.openedUdp > current.closedUdp
                                }
                            }
                        }
                    }
                    reportPhase("$session: TCP и UDP подтверждены открытыми перед Stop")
                } catch (error: Throwable) {
                    failure = error
                    Log.w(TAG, "$session: ${error.javaClass.simpleName}. ${vpnDetails()}")
                    throw error
                } finally {
                    if (ownsSession) {
                        try {
                            reportPhase("$session: запрашиваю остановку")
                            instrumentation.runOnMainSync { VpnController.stop() }
                            val stopped = awaitTransition("$session: остановка", VpnState.Stopping)
                            observeBasicTunAwait(BasicTunAwait.AFTER_STOP_ROUTE_REMOVAL, index + 1) {
                                awaitRouteRemoval(connectivity, ip)
                            }
                            if (failure == null) {
                                assertEquals("$session: не завершён штатно. ${vpnDetails()}", VpnState.Idle, stopped)
                                val final = snapshot()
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

    private fun requireIdle() {
        check(VpnController.state.value == VpnState.Idle) {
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
        verified: (String, Int, Int) -> Unit,
    ) {
        val tcp = if (originOrdinal != null) org.adaptivedpi.android.vpn.RepeatedOriginHooks.bytes("TCP", false, originOrdinal) else if (tcpReadAttempt == null) {
            byteArrayOf(1, 2, 3, 4, 97)
        } else {
            // TCR1 and the ordinal occupy the same five bytes as the untagged echo.
            byteArrayOf(0x54, 0x43, 0x52, 0x31, tcpReadAttempt.toByte())
        }
        Socket(Proxy.NO_PROXY).use { client ->
            val response = exchangeTcp(client, ip, tcp, onTcpFailure, trace) {
                if (originOrdinal != null) runCatching { org.adaptivedpi.android.vpn.RepeatedOriginHooks.connected(client, "TCP", originOrdinal) }
            }
            try {
                assertArrayEquals("TCP echo", tcp, response)
            } catch (failure: AssertionError) {
                trace?.record("read", "PayloadMismatch", response.size)
                throw failure
            }
            trace?.record("read", "ok", response.size)
            if (originOrdinal != null) runCatching { org.adaptivedpi.android.vpn.RepeatedOriginHooks.verified(client); org.adaptivedpi.android.vpn.RepeatedOriginHooks.closed(client) }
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
        afterConnect: () -> Unit = {},
    ): ByteArray {
        client.soTimeout = TIMEOUT
        var phase = "tcpConnect"
        var received = 0
        try {
            trace?.record("connect", "start", 0)
            client.connect(InetSocketAddress(ip, trace?.port ?: 39_052), TIMEOUT)
            trace?.record("connect", "ok", 0)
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

    private fun verifyTunAdvanced(before: TransportSnapshot, sent: Int, received: Int): TransportSnapshot = runBlocking {
        withTimeout(TIMEOUT.toLong()) {
            VpnController.transport.first { current ->
                current != null && current.tunSentPackets > before.tunSentPackets &&
                    current.tunReceivedPackets > before.tunReceivedPackets &&
                    current.sentBytes == before.sentBytes + sent && current.receivedBytes == before.receivedBytes + received
            }!!
        }
    }

    private fun awaitTransition(phase: String, vararg pending: VpnState): VpnState = runBlocking {
        withTimeoutOrNull(20_000) {
            VpnController.state.first { state ->
                reportPhase("$phase, переход $state")
                state !in pending
            }
        } ?: error("$phase: переход не завершён за 20 секунд. ${vpnDetails()}")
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
