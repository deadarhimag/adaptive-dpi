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
import android.os.SystemClock
import android.util.Log
import androidx.test.core.app.ActivityScenario
import androidx.test.platform.app.InstrumentationRegistry
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.withTimeoutOrNull
import org.adaptivedpi.android.vpn.TransportTestHooks
import org.adaptivedpi.android.vpn.TransportSnapshot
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
import java.util.UUID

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
                    var operation: UUID? = null
                    scenario.onActivity {
                        assertEquals(VpnState.Idle, VpnController.state.value)
                        assertNull("Стенд требует согласие VPN", VpnService.prepare(it))
                        assertNull(VpnController.requestStart(it, applicationPackage = probePackage))
                        assertEquals(VpnState.Starting, VpnController.state.value)
                        operation = VpnController.currentSessionId
                    }
                    awaitEngineReady(operation)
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
                var operation: UUID? = null
                scenario.onActivity {
                    assertEquals(VpnState.Idle, VpnController.state.value)
                    assertNull("Стенд требует согласие VPN", VpnService.prepare(it))
                    assertNull(VpnController.requestStart(it, applicationPackage = probePackage))
                    operation = VpnController.currentSessionId
                }
                awaitEngineReady(operation)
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
                    var operation: UUID? = null
                    scenario.onActivity {
                        assertEquals(VpnState.Idle, VpnController.state.value)
                        assertNull(VpnService.prepare(it))
                        assertNull(VpnController.requestStart(it, applicationPackage = probePackage))
                        operation = VpnController.currentSessionId
                    }
                    awaitEngineReady(operation)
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

    @Test
    fun comparesHevAppCapacityAt32() = runBlocking<Unit> {
        val args = InstrumentationRegistry.getArguments()
        val variant = args.getString("capacityVariant")
        val target = researchTarget()
        assertTrue("Сценарий требует явного варианта A или B", variant in listOf("A", "B"))
        val outside = awaitProbeNetwork(vpn = false)
        assertNotEquals(Process.myUid(), outside.getInt("uid"))
        val capture = TransportTestHooks.beginTcpBoundaryCapture(scopedApplication = true)
        val attempted = mutableListOf<Int>()
        val ticket = SystemClock.elapsedRealtimeNanos()
        try {
            ActivityScenario.launch(TransportTestActivity::class.java).use { scenario ->
                suspend fun start() {
                    var operation: UUID? = null
                    scenario.onActivity {
                        assertEquals(VpnState.Idle, VpnController.state.value)
                        assertNull(VpnService.prepare(it))
                        assertNull(VpnController.requestStart(it, applicationPackage = probePackage))
                        operation = VpnController.currentSessionId
                    }
                    awaitEngineReady(operation)
                    assertEquals(outside.getInt("uid"), awaitProbeNetwork(vpn = true).getInt("uid"))
                    assertVpnPackageScope()
                }
                suspend fun probe(operation: String, slot: Int, round: Int): String {
                    if (operation == "open") attempted.add(slot)
                    val result = queryProbe(target, capacity = Triple(operation, slot, round), capacityTicket = ticket)
                    assertEquals(outside.getInt("uid"), result.getInt("uid"))
                    if (operation == "open" || operation == "echo" || operation == "udp") {
                        assertTrue(result.getBoolean("vpn"))
                    }
                    return checkNotNull(result.getString("capacityResult")).also {
                        Log.i(TAG, "CAP_PROBE op=$operation slot=$slot round=$round result=$it")
                    }
                }
                suspend fun snapshot(stage: String, opened: Long, closed: Long, udp: Long = 0) =
                    checkNotNull(withTimeoutOrNull(8_000) {
                        VpnController.transport.first { it != null && it.running && it.applicationMode &&
                            it.openedTcp == opened && it.closedTcp == closed &&
                            it.connections == (opened - closed + udp).toInt() && it.openedUdp == udp }
                    }) { "Снимок $stage: ${VpnController.transport.value}" }.also {
                        Log.i(TAG, "CAP_SNAPSHOT stage=$stage $it")
                    }
                suspend fun stop() {
                    val id = VpnController.transport.value?.sessionId
                    instrumentation.runOnMainSync { VpnController.stop() }
                    awaitState(VpnState.Idle)
                    awaitProbeNetwork(vpn = false)
                    val stopped = checkNotNull(VpnController.transport.value)
                    Log.i(TAG, "CAP_SNAPSHOT stage=stopped $stopped")
                    assertNotNull(id)
                    assertEquals(id, stopped.sessionId)
                    assertFalse(stopped.running)
                    assertTrue(stopped.finalized)
                    assertEquals(0, stopped.connections)
                    assertEquals(stopped.openedTcp, stopped.closedTcp)
                    assertEquals(stopped.openedUdp, stopped.closedUdp)
                }
                var workloadFailure: Throwable? = null
                try {
                    start()
                    AppTransportProbe.HevCapacityProbe.direct(InetAddresses.parseNumericAddress(target))
                    Log.i(TAG, "CAP_DIRECT slot=33 result=ok")
                    for (slot in 0..30) assertEquals("ok", probe("open", slot, 1))
                    val first = snapshot("held31", 31, 0)
                    for (slot in 0..30) assertEquals("ok", probe("echo", slot, 2))
                    assertEquals("ok", probe("open", 31, 1))
                    val boundary = if (variant == "A") 31L else 32L
                    snapshot("boundary32", 32, 32 - boundary)
                    if (variant == "B") {
                        for (slot in 0..31) assertEquals("ok", probe("echo", slot, 3))
                        assertEquals("ok", probe("open", 32, 1))
                        snapshot("overflow33", 33, 1)
                    }
                    assertTrue("Требуется наблюдаемое завершение старейшего потока",
                        probe("peer-close", 0, 4) in listOf("eof", "socket-error"))
                    for (slot in 1..boundary.toInt()) assertEquals("ok", probe("echo", slot, 4))
                    stop()
                    assertTrue(probe("peer-close", boundary.toInt(), 5) in listOf("eof", "socket-error"))
                    for (slot in attempted.toList()) assertEquals("ok", probe("close", slot, 0))
                    attempted.clear()
                    start()
                    assertEquals("ok", probe("open", 34, 1))
                    assertEquals("ok", probe("udp", 34, 1))
                    val next = snapshot("next", 1, 0, udp = 1)
                    assertNotEquals(first.sessionId, next.sessionId)
                    stop()
                    assertTrue(probe("peer-close", 34, 5) in listOf("eof", "socket-error"))
                    for (slot in attempted) assertEquals("ok", probe("close", slot, 0))
                    attempted.clear()
                } catch (error: Throwable) {
                    workloadFailure = error
                    throw error
                } finally {
                    finishHevCapacityCleanup(workloadFailure, stop = {
                        if (VpnController.state.value != VpnState.Idle) stop()
                    }, closeSockets = {
                        val closed = queryProbe(target, capacity = Triple("close-all", 0, 0), capacityTicket = ticket)
                        assertEquals(outside.getInt("uid"), closed.getInt("uid"))
                        val outcome = closed.getString("capacityResult")
                        val failures = closed.getString("capacityFailures")
                        Log.i(TAG, "CAP_CLEANUP result=$outcome failures=$failures")
                        assertEquals("Итоговое закрытие сокетов UID: $failures", "ok", outcome)
                    })
                }
            }
            val observations = capture.observations()
            val last = if (variant == "A") 31 else 32
            for (slot in (0..last).toList() + 34) {
                assertTrue("Нет чтения релея для слота $slot",
                    observations.any { "attempt=$slot phase=first-read bytes=3" in it })
                assertEquals(1, observations.count { "attempt=$slot phase=outcome" in it })
            }
            assertFalse(observations.any { "attempt=33 " in it })
        } finally {
            capture.observations().forEach { Log.i(TAG, it) }
            TransportTestHooks.endTcpBoundaryCapture(capture)
        }
    }

    @Test
    fun researchAbortRetiresProbeOnAndroid() = runBlocking<Unit> {
        val target = researchTarget()
        val uid = awaitProbeNetwork(vpn = false).getInt("uid")
        val firstTicket = SystemClock.elapsedRealtimeNanos()
        val primary = AssertionError("research-workload")
        val secondary = IllegalStateException("research-after-stop")
        ActivityScenario.launch(TransportTestActivity::class.java).use { scenario ->
            startResearchSession(scenario, uid)
            val id = checkNotNull(VpnController.transport.value?.sessionId)
            val outcome = runCatching {
                var failure: Throwable? = null
                try {
                    researchProbe(target, uid, firstTicket, "open", 32, 1)
                    throw primary
                } catch (error: Throwable) {
                    failure = error
                    throw error
                } finally {
                    finishHevCapacityCleanup(failure, stop = {
                        stopResearchSession(id, "abort")
                        if (failure === primary) throw secondary
                    }, closeSockets = {
                        closeResearchProbe(target, uid, firstTicket, "abort")
                    })
                }
            }
            assertTrue(outcome.exceptionOrNull() === primary && primary.suppressed.singleOrNull() === secondary)
            Log.i(TAG, "XR_ABORT primary=research-workload suppressed=research-after-stop")
            val late = runCatching { queryProbe(target, capacity = Triple("open", 33, 1), capacityTicket = firstTicket) }
            assertTrue("Запоздалый open должен получить именно отказ завершённого билета",
                late.exceptionOrNull()?.message?.contains("IOException: Запуск стенда уже завершён") == true)
            Log.i(TAG, "XR_LATE slot=33 result=retired")
            val freshTicket = SystemClock.elapsedRealtimeNanos()
            startResearchSession(scenario, uid)
            val fresh = checkNotNull(VpnController.transport.value?.sessionId)
            try {
                assertNotEquals(id, fresh)
                researchProbe(target, uid, freshTicket, "open", 34, 1)
            } finally {
                finishHevCapacityCleanup(null, stop = { stopResearchSession(fresh, "fresh") },
                    closeSockets = { closeResearchProbe(target, uid, freshTicket, "fresh") })
            }
        }
    }

    @Test
    fun researchMixedCapacityRetainsUdpAtBoundary() = runBlocking<Unit> {
        val target = researchTarget()
        val uid = awaitProbeNetwork(vpn = false).getInt("uid")
        val ticket = SystemClock.elapsedRealtimeNanos()
        val capture = TransportTestHooks.beginTcpBoundaryCapture(scopedApplication = true)
        try {
            ActivityScenario.launch(TransportTestActivity::class.java).use { scenario ->
                startResearchSession(scenario, uid)
                val id = checkNotNull(VpnController.transport.value?.sessionId)
                var failure: Throwable? = null
                try {
                    for (slot in 0..30) researchProbe(target, uid, ticket, "open", slot, 1)
                    for (slot in 0..30) researchProbe(target, uid, ticket, "echo", slot, 2)
                    val token = TransportTestHooks.beginTunScope(InetAddresses.parseNumericAddress(target).address)
                    assertTrue(token > 0)
                    try {
                        researchProbe(target, uid, ticket, "udp-hold", 34, 1)
                        researchCapacitySnapshot("mixed32", id, tcpOpened = 31, tcpClosed = 0)
                        researchProbe(target, uid, ticket, "open", 31, 1)
                        researchCapacitySnapshot("mixed33", id, tcpOpened = 32, tcpClosed = 1)
                        val victim = queryProbe(target, capacity = Triple("peer-close", 0, 4), capacityTicket = ticket)
                        val result = victim.getString("capacityResult")
                        Log.i(TAG, "XR_VICTIM slot=0 result=$result")
                        assertEquals(uid, victim.getInt("uid"))
                        assertTrue(result in listOf("eof", "socket-error"))
                        for (slot in 1..31) researchProbe(target, uid, ticket, "echo", slot, 4)
                        researchProbe(target, uid, ticket, "udp-echo", 34, 2)
                        researchCapacitySnapshot("mixed-survivors", id, tcpOpened = 32, tcpClosed = 1)
                        val counts = checkNotNull(TransportTestHooks.finishTunScope(token))
                        Log.i(TAG, "XR_TUN counts=${counts.joinToString(",")}")
                        assertTrue(counts.size == 8 && counts[1] >= 2 && counts.withIndex().all { it.index == 1 || it.value == 0L })
                    } finally {
                        TransportTestHooks.cancelTunScope(token)
                    }
                } catch (error: Throwable) {
                    failure = error
                    throw error
                } finally {
                    finishHevCapacityCleanup(failure, stop = {
                        val summary = stopResearchSession(id, "mixed")
                        if (failure == null) {
                            assertTrue(summary.contains("UDP: ассоциаций 1, датаграмм исходящих 2, входящих 2,"))
                        }
                    }, closeSockets = { closeResearchProbe(target, uid, ticket, "mixed") })
                }
            }
        } finally {
            capture.observations().forEach { Log.i(TAG, it) }
            TransportTestHooks.endTcpBoundaryCapture(capture)
        }
    }

    @Test
    fun researchPreviouslySentOpenAndMissingReply() = runBlocking<Unit> {
        val target = researchTarget()
        val uid = awaitProbeNetwork(vpn = false).getInt("uid")
        val ticket = SystemClock.elapsedRealtimeNanos()
        ActivityScenario.launch(TransportTestActivity::class.java).use { scenario ->
            startResearchSession(scenario, uid)
            val id = checkNotNull(VpnController.transport.value?.sessionId)
            var held: IpcReply? = null
            var primary: Throwable? = null
            try {
                val omitted = IpcReply()
                dispatchProbe(omitted, target, capacity = Triple("open", 32, 1),
                    capacityTicket = ticket, ipcControl = "omit-result")
                val performed = withTimeout(5_000) { omitted.pending.await() }
                assertEquals(uid, performed.getInt("uid"))
                assertEquals("ok", performed.getString("capacityResult"))
                assertTrue(performed.getBoolean("vpn"))
                assertNull(withTimeoutOrNull(600) { omitted.terminal.await() })
                Log.i(TAG, "IPC_CONTROL slot=32 performed=ok terminal=missing")

                val waiting = IpcReply()
                dispatchProbe(waiting, target, capacity = Triple("open", 33, 1),
                    capacityTicket = ticket, ipcControl = "park-before-open")
                val beforeOpen = withTimeout(5_000) { waiting.pending.await() }
                assertEquals(uid, beforeOpen.getInt("uid"))
                assertTrue(beforeOpen.getBoolean("vpn"))
                held = waiting
                val caller = async(start = CoroutineStart.UNDISPATCHED) { waiting.terminal.await() }
                caller.cancelAndJoin()
                assertTrue(caller.isCancelled && !waiting.terminal.isCompleted)
                Log.i(TAG, "IPC_CONTROL slot=33 beforeOpen=received caller=cancelled")
            } catch (error: Throwable) {
                primary = error
                throw error
            } finally {
                finishHevCapacityCleanup(primary, stop = { stopResearchSession(id, "ipc-stopped") }, closeSockets = {
                    closeResearchProbe(target, uid, ticket, "ipc-stopped")
                    held?.let {
                        val unlocked = queryProbe(target, capacity = Triple("open", 33, 1),
                            capacityTicket = ticket, ipcControl = "release-open")
                        assertEquals(uid, unlocked.getInt("uid"))
                        val (code, terminal) = withTimeout(5_000) { it.terminal.await() }
                        assertEquals(uid, terminal.getInt("uid"))
                        assertEquals(1, code)
                        assertEquals("IOException: Запуск стенда уже завершён", terminal.getString("error"))
                        Log.i(TAG, "IPC_CONTROL slot=33 released=yes terminal=retired")
                    }
                })
            }

            val freshTicket = SystemClock.elapsedRealtimeNanos()
            startResearchSession(scenario, uid)
            val fresh = checkNotNull(VpnController.transport.value?.sessionId)
            var freshFailure: Throwable? = null
            try {
                assertNotEquals(id, fresh)
                researchProbe(target, uid, freshTicket, "open", 34, 1)
            } catch (error: Throwable) {
                freshFailure = error
                throw error
            } finally {
                finishHevCapacityCleanup(freshFailure, stop = { stopResearchSession(fresh, "ipc-fresh") },
                    closeSockets = { closeResearchProbe(target, uid, freshTicket, "ipc-fresh") })
            }
        }
    }

    @Test
    fun researchHelperProcessDeathReleasesTcp() = runBlocking<Unit> {
        val target = researchTarget()
        val uid = awaitProbeNetwork(vpn = false).getInt("uid")
        val ticket = SystemClock.elapsedRealtimeNanos()
        ActivityScenario.launch(TransportTestActivity::class.java).use { scenario ->
            startResearchSession(scenario, uid)
            val id = checkNotNull(VpnController.transport.value?.sessionId)
            val oldPid = awaitProbeNetwork(vpn = true).getInt("pid")
            var failure: Throwable? = null
            var activeTicket = ticket
            try {
                assertTrue(oldPid > 0 && Process.myPid() != oldPid)
                val exiting = IpcReply()
                dispatchProbe(exiting, target, capacity = Triple("open", 32, 1),
                    capacityTicket = ticket, ipcControl = "exit-after-open")
                val exchange = withTimeout(5_000) { exiting.pending.await() }
                assertEquals(uid, exchange.getInt("uid"))
                assertEquals(oldPid, exchange.getInt("pid"))
                assertEquals("ok", exchange.getString("capacityResult"))
                assertTrue(exchange.getBoolean("vpn"))
                Log.i(TAG, "IPC_EXIT pid=$oldPid uid=$uid hostPid=${Process.myPid()} slot=32 performed=ok")

                val newPid = withTimeout(8_000) {
                    var probe = queryProbe()
                    while (probe.getInt("pid") == oldPid) {
                        delay(100)
                        probe = queryProbe()
                    }
                    assertEquals(uid, probe.getInt("uid"))
                    assertTrue(probe.getBoolean("vpn"))
                    probe.getInt("pid")
                }
                assertTrue(newPid > 0 && newPid != Process.myPid())
                assertEquals(VpnState.EngineRunning, VpnController.state.value)
                val drained = withTimeout(8_000) {
                    checkNotNull(VpnController.transport.first { it?.sessionId == id && it.running &&
                        it.openedTcp == 1L && it.closedTcp == 1L && it.connections == 0 })
                }
                Log.i(TAG, "IPC_RESTART pid=$newPid uid=$uid session=$id vpn=running")
                Log.i(TAG, "XR_SNAPSHOT phase=pid-drained $drained")
                activeTicket = SystemClock.elapsedRealtimeNanos()
                researchProbe(target, uid, activeTicket, "open", 34, 1)
            } catch (error: Throwable) {
                failure = error
                throw error
            } finally {
                finishHevCapacityCleanup(failure, stop = { stopResearchSession(id, "pid-stopped") },
                    closeSockets = { closeResearchProbe(target, uid, activeTicket, "pid-stopped") })
            }
        }
    }

    private class IpcReply : ResultReceiver(null) {
        val pending = CompletableDeferred<Bundle>()
        val terminal = CompletableDeferred<Pair<Int, Bundle>>()

        override fun onReceiveResult(resultCode: Int, resultData: Bundle) {
            if (resultCode == AppTransportProbe.IPC_PENDING) pending.complete(resultData)
            else terminal.complete(resultCode to resultData)
        }
    }

    private fun researchTarget(): String =
        checkNotNull(InstrumentationRegistry.getArguments().getString("transportTarget")).also {
            assertEquals(AppTransportProbe.capacityFixtureTarget(InstrumentationRegistry.getInstrumentation().context), it)
        }

    private suspend fun startResearchSession(scenario: ActivityScenario<TransportTestActivity>, uid: Int) {
        assertNotEquals(Process.myUid(), uid)
        var operation: UUID? = null
        scenario.onActivity {
            assertEquals(VpnState.Idle, VpnController.state.value)
            assertNull(VpnService.prepare(it))
            assertNull(VpnController.requestStart(it, applicationPackage = probePackage))
            operation = VpnController.currentSessionId
        }
        awaitEngineReady(operation)
        assertEquals(uid, awaitProbeNetwork(vpn = true).getInt("uid"))
        assertVpnPackageScope()
        withTimeout(8_000) { VpnController.transport.first { it?.running == true && it.applicationMode } }
    }

    private suspend fun researchProbe(target: String, uid: Int, ticket: Long, op: String, slot: Int, round: Int) {
        val reply = queryProbe(target, capacity = Triple(op, slot, round), capacityTicket = ticket)
        val result = reply.getString("capacityResult")
        Log.i(TAG, "XR_EXCHANGE op=$op slot=$slot round=$round result=$result")
        assertEquals(uid, reply.getInt("uid"))
        assertTrue(reply.getBoolean("vpn"))
        assertEquals("ok", result)
    }

    private suspend fun closeResearchProbe(target: String, uid: Int, ticket: Long, phase: String) {
        val reply = queryProbe(target, capacity = Triple("close-all", 0, 0), capacityTicket = ticket)
        val result = reply.getString("capacityResult")
        val failures = reply.getString("capacityFailures")
        Log.i(TAG, "XR_CLEANUP phase=$phase result=$result failures=$failures")
        assertEquals(uid, reply.getInt("uid"))
        assertEquals("ok", result)
        assertEquals("", failures)
    }

    private suspend fun researchCapacitySnapshot(phase: String, id: java.util.UUID, tcpOpened: Long, tcpClosed: Long) {
        val snapshot = withTimeoutOrNull(8_000) {
            VpnController.transport.first { it != null && it.sessionId == id && it.running && it.applicationMode &&
                it.openedTcp == tcpOpened && it.closedTcp == tcpClosed && it.openedUdp == 1L &&
                it.closedUdp == 0L && it.connections == (tcpOpened - tcpClosed + 1).toInt() }
        }
        Log.i(TAG, "XR_SNAPSHOT phase=$phase ${snapshot ?: VpnController.transport.value}")
        assertNotNull("Не достигнут смешанный барьер $phase", snapshot)
    }

    private suspend fun stopResearchSession(id: java.util.UUID, phase: String): String {
        instrumentation.runOnMainSync { VpnController.stop() }
        awaitState(VpnState.Idle)
        awaitProbeNetwork(vpn = false)
        val final: TransportSnapshot = checkNotNull(VpnController.transport.value)
        Log.i(TAG, "XR_SNAPSHOT phase=$phase $final")
        assertEquals(id, final.sessionId)
        assertFalse(final.running)
        assertTrue(final.finalized)
        assertEquals(0, final.connections)
        assertEquals(final.openedTcp, final.closedTcp)
        assertEquals(final.openedUdp, final.closedUdp)
        val state = withTimeout(8_000) {
            TransportDiagnostics.state.first { it.session?.sessionId == id && it.session?.finished == true }
        }
        val summary = checkNotNull(state.session)
        assertEquals(final.errors, summary.total)
        assertEquals(summary.total, summary.expected + summary.unexpected + summary.unknown)
        Log.i(TAG, "XR_OPS phase=$phase session=$id total=${summary.total} expected=${summary.expected} " +
            "unexpected=${summary.unexpected} unknown=${summary.unknown} merged=${summary.merged} dropped=${summary.dropped}")
        return summary.text().also { detail ->
            val category = Regex("^.* \\(([A-Z_]+)\\) ([0-9]+)$")
            detail.lineSequence().forEach { line ->
                category.matchEntire(line)?.let { Log.i(TAG, "XR_CATEGORY phase=$phase name=${it.groupValues[1]} count=${it.groupValues[2]}") }
                if (line.startsWith("UDP:")) Log.i(TAG, "XR_UDP phase=$phase $line")
                if (line.startsWith("Пропуски по источникам:")) Log.i(TAG, "XR_DROPS phase=$phase $line")
            }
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
        capacity: Triple<String, Int, Int>? = null,
        capacityTicket: Long = 0,
        ipcControl: String? = null,
    ): Bundle {
        val reply = IpcReply()
        dispatchProbe(reply, target, certificate, tracePort, scopeProbe, capacity, capacityTicket, ipcControl)
        val (code, result) = withTimeout(20_000) { reply.terminal.await() }
        assertEquals("Проверка отдельным приложением: ${result.getString("error")}", 0, code)
        return result
    }

    private fun dispatchProbe(reply: ResultReceiver, target: String?, certificate: String? = null,
        tracePort: Int? = null, scopeProbe: Boolean = false, capacity: Triple<String, Int, Int>? = null,
        capacityTicket: Long = 0, ipcControl: String? = null,
    ) {
        val intent = Intent().setComponent(ComponentName(probePackage, AppTransportProbe::class.java.name))
            .addFlags(Intent.FLAG_INCLUDE_STOPPED_PACKAGES)
            .putExtra("reply", reply)
        if (target != null) intent.putExtra("target", target).putExtra("certificate", certificate)
        if (tracePort != null) intent.putExtra("tracePort", tracePort)
        if (scopeProbe) intent.putExtra("scopeProbe", true)
        capacity?.let { (operation, slot, round) ->
            intent.putExtra("capacityOperation", operation).putExtra("capacitySlot", slot).putExtra("capacityRound", round)
                .putExtra("capacityTicket", capacityTicket)
        }
        if (ipcControl != null) intent.putExtra("capacityIpcControl", ipcControl)
        app.sendBroadcast(intent)
    }

    private suspend fun awaitEngineReady(operation: UUID?) =
        observeAndroidVpnCheck(AndroidVpnCheck.ENGINE_READY, operation) {
            awaitState(VpnState.EngineRunning) { observed = it }
        }

    private suspend fun awaitState(expected: VpnState, onState: (VpnState) -> Unit = {}) {
        withTimeout(20_000) {
            val state = VpnController.state.first {
                onState(it)
                it == expected || it == VpnState.Failed || it == VpnState.StartFailed || it == VpnState.ConsentRevoked
            }
            assertEquals("Транспорт приложения завершился в другом состоянии", expected, state)
        }
    }

    private companion object {
        const val TAG = "AppTransportTest"
    }
}
