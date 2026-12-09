package org.adaptivedpi.android

import android.content.ComponentName
import android.content.Intent
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.InetAddresses
import android.net.VpnService
import android.os.Bundle
import android.os.Process
import android.os.ResultReceiver
import android.util.Log
import androidx.test.core.app.ActivityScenario
import androidx.test.platform.app.InstrumentationRegistry
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.withTimeoutOrNull
import org.adaptivedpi.android.vpn.TransportTestHooks
import org.adaptivedpi.android.vpn.VpnController
import org.adaptivedpi.android.vpn.VpnState
import org.adaptivedpi.android.vpn.diagnostics.TransportDiagnostics
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test

class ApplicationTransportInstrumentedTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val app = instrumentation.targetContext
    private val probePackage = instrumentation.context.packageName

    @Test
    fun separatePackageUsesTcpUdpDnsAndHttpsAcrossTwoVpnSessions() = runBlocking {
        val arguments = InstrumentationRegistry.getArguments()
        val target = arguments.getString("transportTarget")
        val certificate = arguments.getString("transportCertificate")
        if (arguments.getString("requireTransportFixture") == "true") {
            assertNotNull("Требуется адрес стенда", target)
            assertNotNull("Требуется публичный тестовый сертификат HTTPS", certificate)
        }
        assumeTrue("Нужен стенд с HTTPS", target != null && certificate != null)
        val before = awaitProbeNetwork(vpn = false)
        assertNotEquals("Проверка должна идти из отдельного пакета с другим UID", Process.myUid(), before.getInt("uid"))

        ActivityScenario.launch(TransportTestActivity::class.java).use { scenario ->
            repeat(2) { index ->
                try {
                    scenario.onActivity {
                        assertEquals(VpnState.Idle, VpnController.state.value)
                        assertNull("Стенд требует согласие VPN", VpnService.prepare(it))
                        assertNull(VpnController.requestStart(it, applicationPackage = probePackage))
                        assertEquals(VpnState.Starting, VpnController.state.value)
                    }
                    awaitState(VpnState.EngineRunning)
                    assertVpnPackageScope()
                    awaitProbeNetwork(vpn = true)
                    val result = queryProbe(target, certificate)
                    assertEquals(before.getInt("uid"), result.getInt("uid"))
                    assertTrue("Тестовый пакет должен использовать VPN", result.getBoolean("vpn"))
                    assertTrue("Требуется полный маршрут IPv4", result.getBoolean("ipv4Default"))
                    assertFalse("IPv6 не должен маршрутизироваться через VPN", result.getBoolean("ipv6Default"))
                    assertTrue("Android должен видеть DNS по IPv4", result.getBoolean("ipv4Dns"))
                    for (protocol in listOf("tcp", "udp", "udpLarge", "dns", "https")) {
                        assertTrue("Отдельное приложение не получило ответ $protocol", result.getBoolean(protocol))
                    }
                    withTimeout(8_000) {
                        VpnController.transport.first { stats ->
                            stats != null && stats.applicationMode && stats.transferred &&
                                stats.openedTcp >= 2 && stats.openedUdp >= 2
                        }
                    }
                    Log.i(TAG, "Сеанс ${index + 1}: отдельный UID подтвердил TCP, UDP с ответом 1400 байт, DNS/UDP и содержимое HTTPS")
                } finally {
                    instrumentation.runOnMainSync {
                        VpnController.stop()
                        VpnController.stop()
                    }
                    withTimeout(20_000) { VpnController.state.first { it.canStart } }
                }
                assertEquals(VpnState.Idle, VpnController.state.value)
                val stopped = checkNotNull(VpnController.transport.value)
                assertFalse(stopped.running)
                assertTrue("Показатели должны быть сохранены после выхода HEV и задач релея", stopped.finalized)
                assertTrue(stopped.transferred)
                assertEquals(0, stopped.connections)
                assertEquals(stopped.openedTcp, stopped.closedTcp)
                assertEquals(stopped.openedUdp, stopped.closedUdp)
                awaitProbeNetwork(vpn = false)
                val sessionId = checkNotNull(stopped.sessionId)
                val journal = withTimeout(8_000) {
                    TransportDiagnostics.state.first { view ->
                        val session = view.session
                        session != null && session.finished && session.sessionId == sessionId &&
                            view.entries.any { it.sessionId == sessionId }
                    }
                }
                val summary = checkNotNull(journal.session)
                assertEquals(stopped.errors, summary.total)
                assertTrue("Ожидаемые отмены операций при остановке должны быть учтены", summary.expected > 0)
                val entries = journal.entries.filter { it.sessionId == sessionId }
                assertFalse("У старого сеанса не должно быть событий с состоянием Idle", entries.any { it.vpnState == VpnState.Idle })
                assertFalse("При штатной остановке релей должен завершить все задачи", entries.any {
                    it.text().contains("/ RELAY_STOP") || it.text().contains("/ WORKER_REJECTED")
                })
                Log.i(TAG, "Сеанс ${index + 1}: журнал сохранил итог, отказов ${summary.total}, ожидаемых ${summary.expected}")
                Log.i(TAG, "Сеанс ${index + 1}: маршрут пакета снят, TCP и UDP закрыты")
            }
        }
    }

    @Test
    fun excludedUidTransfersWithoutAddingTunPackets() = runBlocking<Unit> {
        val arguments = InstrumentationRegistry.getArguments()
        val requireFixture = arguments.getString("requireTransportFixture") == "true"
        val target = arguments.getString("transportTarget")
        val certificate = arguments.getString("transportCertificate")
        val scopeFixture = arguments.getString("scopeProbeFixture") == "true"
        if (requireFixture) {
            assertNotNull("Требуется адрес стенда", target)
            assertNotNull("Требуется публичный сертификат стенда", certificate)
            assertTrue("Требуются выделенные порты проверок UID", scopeFixture)
        }
        assumeTrue("Нужен стенд с HTTPS и выделенными портами UID", target != null && certificate != null && scopeFixture)
        val address = InetAddresses.parseNumericAddress(checkNotNull(target))
        assertTrue("Стенд должен быть в выделенной локальной сети IPv4", address.address.size == 4 && address.isSiteLocalAddress)
        val pinnedCertificate = checkNotNull(certificate)
        val protocols = listOf("tcp", "udp", "dns", "https")
        val outside = Bundle()
        AppTransportProbe.exchange(address, pinnedCertificate, outside)
        val probe = awaitProbeNetwork(vpn = false)
        val probeUid = probe.getInt("uid")
        assertNotEquals(Process.myUid(), probeUid)

        ActivityScenario.launch(TransportTestActivity::class.java).use { scenario ->
            try {
                scenario.onActivity {
                    assertEquals(VpnState.Idle, VpnController.state.value)
                    assertNull("Стенд требует согласие VPN", VpnService.prepare(it))
                    assertNull(VpnController.requestStart(it, applicationPackage = probePackage))
                }
                awaitState(VpnState.EngineRunning)
                assertEquals(probeUid, awaitProbeNetwork(vpn = true).getInt("uid"))
                assertVpnPackageScope()
                val before = withTimeout(8_000) {
                    checkNotNull(VpnController.transport.first { it?.running == true && it.applicationMode })
                }
                val session = checkNotNull(before.sessionId)
                val token = TransportTestHooks.beginTunScope(address.address)
                assertTrue("Владелец TUN должен подтвердить начало наблюдения", token > 0)
                try {
                    assertNull("Чужой владелец не может снять наблюдение", TransportTestHooks.finishTunScope(token + 1))
                    val excluded = Bundle()
                    AppTransportProbe.scopeExchange(address, pinnedCertificate, true, excluded)
                    val included = queryProbe(target, pinnedCertificate, scopeProbe = true)
                    assertEquals(probeUid, included.getInt("uid"))
                    assertTrue("Разрешённый APK выбрал VPN", included.getBoolean("network") && included.getBoolean("vpn"))
                    assertVpnPackageScope()
                    for (protocol in protocols) {
                        assertTrue("Прямой обмен до запуска VPN: $protocol", outside.getBoolean(protocol))
                        assertTrue("Прямой обмен исключённого UID: $protocol", excluded.getBoolean(protocol))
                        assertTrue("Обмен разрешённого UID: $protocol", included.getBoolean(protocol))
                    }
                    val counts = checkNotNull(TransportTestHooks.finishTunScope(token)) {
                        "Неполное наблюдение либо сменился владелец TUN"
                    }
                    val after = checkNotNull(VpnController.transport.value)
                    assertEquals(session, after.sessionId)
                    assertTrue(after.running && after.applicationMode)
                    assertEquals(2 * protocols.size, counts.size)
                    Log.i(TAG, "UID_SCOPE counts=" + counts.joinToString(","))
                    Log.i(TAG, "TUN aggregate " + before.tunSentPackets + "/" + before.tunReceivedPackets +
                        " to " + after.tunSentPackets + "/" + after.tunReceivedPackets)
                    protocols.forEachIndexed { index, protocol ->
                        assertTrue("TUN должен увидеть разрешённый обмен $protocol", counts[index] > 0)
                        assertEquals("TUN увидел исключённый обмен $protocol", 0L, counts[index + protocols.size])
                    }
                } finally {
                    TransportTestHooks.cancelTunScope(token)
                }
            } finally {
                instrumentation.runOnMainSync { VpnController.stop() }
                withTimeout(20_000) { VpnController.state.first { it.canStart } }
            }
        }
        awaitProbeNetwork(vpn = false)
    }

    @Test
    fun concurrentExcludedTaggedTcpStaysOutsideRelay() = runBlocking<Unit> {
        val arguments = InstrumentationRegistry.getArguments()
        assumeTrue("Нужен стенд с трассировкой тестовых TCP-портов",
            arguments.getString("scopeTraceFixture") == "true")
        val target = checkNotNull(arguments.getString("transportTarget"))
        val address = InetAddresses.parseNumericAddress(target)
        val outside = awaitProbeNetwork(vpn = false)
        val capture = TransportTestHooks.beginTcpBoundaryCapture(scopedApplication = true)
        try {
            ActivityScenario.launch(TransportTestActivity::class.java).use { scenario ->
                try {
                    scenario.onActivity {
                        assertEquals(VpnState.Idle, VpnController.state.value)
                        assertNull(VpnService.prepare(it))
                        assertNull(VpnController.requestStart(it, applicationPackage = probePackage))
                    }
                    awaitState(VpnState.EngineRunning)
                    awaitProbeNetwork(vpn = true)
                    assertVpnPackageScope()
                    val (included, excluded) = coroutineScope {
                        val included = async(Dispatchers.IO) { queryProbe(target, tracePort = 39060) }
                        val excluded = async(Dispatchers.IO) { Bundle().also { AppTransportProbe.traceTcp(address, 39061, it) } }
                        included.await() to excluded.await()
                    }
                    assertEquals(outside.getInt("uid"), included.getInt("uid"))
                    assertNotEquals(Process.myUid(), included.getInt("uid"))
                    assertEquals(2048, included.getInt("traceBytes"))
                    assertEquals(2048, excluded.getInt("traceBytes"))
                    assertTrue(maxOf(included.getLong("firstPayloadNs"), excluded.getLong("firstPayloadNs")) <
                        minOf(included.getLong("lastPayloadNs"), excluded.getLong("lastPayloadNs")))
                } finally {
                    instrumentation.runOnMainSync { VpnController.stop() }
                    withTimeout(20_000) { VpnController.state.first { it.canStart } }
                }
            }
            val facts = capture.observations()
            assertFalse(facts.any { it == "TCP_RELAY_OVERFLOW" })
            assertTrue(facts.any { "attempt=0 phase=outcome" in it && "sent=2048 read=2048 " in it })
            assertFalse(facts.any { "attempt=1 " in it })
            awaitProbeNetwork(vpn = false)
        } finally {
            TransportTestHooks.endTcpBoundaryCapture(capture)
        }
    }

    private fun assertVpnPackageScope() {
        val connectivity = checkNotNull(app.getSystemService(ConnectivityManager::class.java))
        val active = checkNotNull(connectivity.activeNetwork)
        assertFalse(checkNotNull(connectivity.getNetworkCapabilities(active)).hasTransport(NetworkCapabilities.TRANSPORT_VPN))
    }

    private suspend fun awaitProbeNetwork(vpn: Boolean): Bundle {
        val actual = withTimeoutOrNull(8_000) {
            var result = queryProbe()
            while (!result.getBoolean("network") || result.getBoolean("vpn") != vpn) {
                delay(100)
                result = queryProbe()
            }
            result
        }
        val expected = if (vpn) "VPN" else "физическая сеть"
        return checkNotNull(actual) { "Отдельному приложению не стала доступна ожидаемая сеть ($expected)" }
    }

    private suspend fun queryProbe(target: String? = null, certificate: String? = null, tracePort: Int? = null,
        scopeProbe: Boolean = false,
    ): Bundle {
        val response = CompletableDeferred<Pair<Int, Bundle>>()
        val reply = object : ResultReceiver(null) {
            override fun onReceiveResult(resultCode: Int, resultData: Bundle) {
                response.complete(resultCode to resultData)
            }
        }
        val intent = Intent().setComponent(ComponentName(probePackage, AppTransportProbe::class.java.name))
            .addFlags(Intent.FLAG_INCLUDE_STOPPED_PACKAGES)
            .putExtra("reply", reply)
        if (target != null) intent.putExtra("target", target).putExtra("certificate", certificate)
        if (tracePort != null) intent.putExtra("tracePort", tracePort)
        if (scopeProbe) intent.putExtra("scopeProbe", true)
        app.sendBroadcast(intent)
        val (code, result) = withTimeout(20_000) { response.await() }
        assertEquals("Проверка отдельным приложением: ${result.getString("error")}", 0, code)
        return result
    }

    private suspend fun awaitState(expected: VpnState) {
        withTimeout(20_000) {
            val state = VpnController.state.first {
                it == expected || it == VpnState.Failed || it == VpnState.StartFailed || it == VpnState.ConsentRevoked
            }
            assertEquals("Транспорт приложения завершился в другом состоянии", expected, state)
        }
    }

    private companion object {
        const val TAG = "AppTransportTest"
    }
}
