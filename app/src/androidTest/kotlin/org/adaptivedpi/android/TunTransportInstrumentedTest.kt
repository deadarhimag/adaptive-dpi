package org.adaptivedpi.android

import android.app.Activity
import android.content.Context
import android.net.ConnectivityManager
import android.net.LinkProperties
import android.net.NetworkCapabilities
import android.net.RouteInfo
import android.net.VpnService
import android.os.Build
import android.os.Bundle
import android.os.Process
import android.os.SystemClock
import android.system.ErrnoException
import android.util.Log
import android.util.Base64
import androidx.test.core.app.ActivityScenario
import androidx.test.platform.app.InstrumentationRegistry
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.filterNotNull
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.withTimeoutOrNull
import org.adaptivedpi.android.vpn.C1SnapshotTrace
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
                    assertTrue("Контрольный запрос должен подтвердить содержимое", TransportTestHooks.checkFixtureResource(address, cert, false))
                    val control = withTimeout(TIMEOUT.toLong()) {
                        VpnController.transport.first {
                            it != null && it.openedTcp > before.openedTcp && it.tunReceivedPackets > before.tunReceivedPackets
                        }!!
                    }
                    assertTrue("Штатная проба должна подтвердить то же содержимое", TransportTestHooks.checkFixtureResource(address, cert, true))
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
            awaitRouteRemoval(connectivity, ip)
            exchangeAll(ip) { protocol, sent, received ->
                Log.i(TAG, "Стенд доступен до VPN: $protocol $sent/$received байт")
            }
            val c1TraceRun = if (arguments.getString("c1CounterTrace") == "true") UUID.randomUUID() else null
            repeat(2) { index ->
                var c1Trace: C1SnapshotTrace? = null
                var c1AfterStop: TransportSnapshot? = null
                val session = "Сеанс ${index + 1}"
                var ownsSession = false
                var owned: UUID? = null
                val readiness = RouteReadiness()
                var failure: Throwable? = null
                var activeTcp: Socket? = null
                var activeUdp: DatagramSocket? = null
                var tcpBaseline: TransportSnapshot? = null
                var tcpCounterTimeout: C1CounterTimeout? = null
                val tcpObservation = PhysicalTcpObservation { Log.i(TAG, "session=${index + 1} $it") }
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
                        owned = VpnController.currentSessionId
                        if (c1TraceRun != null) {
                            c1Trace = owned?.let {
                                TransportTestHooks.armC1SnapshotTrace(c1TraceRun, it)
                            }
                        }
                    }
                    val started = awaitTransition("$session: запуск", VpnState.Starting, VpnState.TransportStarting)
                    assertEquals("$session: ожидался EngineRunning. ${vpnDetails()}", VpnState.EngineRunning, started)
                    reportPhase("$session: движок запущен, проверяю маршрут TUN")
                    tcpObservation.stage(PhysicalTcpStage.ROUTE) {
                        requireDefaultVpnRoute(connectivity, instrumentation.targetContext, ip, checkNotNull(owned), readiness)
                    }
                    var before = tcpObservation.stage<TransportSnapshot>(PhysicalTcpStage.BASELINE, {
                        physicalTcpSnapshot(tcpBaseline, VpnController.transport.value)
                    }) {
                        val before = snapshot()
                        tcpBaseline = before
                        assertTrue(before.running)
                        before
                    }
                    val counterBaseline = c1CounterSample(before)
                    c1Trace?.baseline(before)
                    var tcpSource = "UNKNOWN"
                    reportSnapshot(index + 1, "live", before)
                    reportPublishedCounters(index + 1, "before-tcp", before)
                    exchangeAll(ip, tcpObservation, observeClientSource = { protocol, source ->
                        if (protocol == "TCP") tcpSource = source
                        readiness.recordTcpEcho(protocol, source)
                    }) { protocol, sent, received ->
                        val after = if (protocol == "TCP") {
                            reportC1Phase("C1FixtureEcho/v1|${index + 1}|TCP|EXACT_ECHO|$sent|$received")
                            tcpObservation.stage<TransportSnapshot>(PhysicalTcpStage.COUNTERS, { accepted ->
                                "expectedSent=$sent expectedReceived=$received " +
                                    physicalTcpSnapshot(before, accepted ?: VpnController.transport.value)
                            }) {
                                var lastEvaluated: C1CounterSample? = null
                                try {
                                    verifyTunAdvanced(before, sent, received) { current ->
                                        lastEvaluated = c1CounterSample(current)
                                        c1Trace?.evaluated(current)
                                    }
                                } catch (error: TimeoutCancellationException) {
                                    val timeoutCurrent = currentC1CounterSample()
                                    tcpCounterTimeout = C1CounterTimeout(
                                        counterBaseline, lastEvaluated, timeoutCurrent, tcpSource,
                                        before.sentBytes + sent, before.receivedBytes + received,
                                    )
                                    c1Trace?.timeout(timeoutCurrent?.snapshot)
                                    throw error
                                }
                            }.also {
                                reportPublishedCounters(index + 1, "after-tcp", it)
                            }
                        } else {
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
                    runBlocking {
                        withTimeout(TIMEOUT.toLong()) {
                            VpnController.transport.first { current ->
                                current != null && current.openedTcp > before.openedTcp &&
                                    current.openedUdp > before.openedUdp && current.openedTcp > current.closedTcp &&
                                    current.openedUdp > current.closedUdp
                            }
                        }
                    }
                    reportPhase("$session: TCP и UDP подтверждены открытыми перед Stop")
                } catch (error: Throwable) {
                    failure = error
                    if (ownsSession) tcpObservation.record {
                        "checkpoint=beforeStop " + physicalTcpSnapshot(tcpBaseline, VpnController.transport.value)
                    }
                    Log.w(TAG, "$session: ${error.javaClass.simpleName}. ${vpnDetails()}")
                    throw error
                } finally {
                    if (ownsSession) {
                        var routeRemoved = false
                        var stopFailed = false
                        try {
                            reportPhase("$session: запрашиваю остановку")
                            instrumentation.runOnMainSync { VpnController.stop() }
                            val stopped = awaitTransition("$session: остановка", VpnState.Stopping)
                            awaitRouteRemoval(connectivity, ip)
                            routeRemoved = true
                            if (failure == null) {
                                assertEquals("$session: не завершён штатно. ${vpnDetails()}", VpnState.Idle, stopped)
                                val final = snapshot()
                                assertFalse(final.running)
                                assertTrue("$session: счётчики TUN должны быть итоговыми", final.finalized)
                                assertTrue(final.transferred)
                                assertEquals(0, final.connections)
                                reportSnapshot(index + 1, "final", final)
                                reportPublishedCounters(index + 1, "after-stop", final)
                                reportPhase("$session: маршрут снят, активных соединений 0")
                                reportProgress("session${index + 1}=closed")
                                c1AfterStop = final
                            }
                        } catch (cleanup: Throwable) {
                            stopFailed = true
                            Log.w(TAG, "$session: ошибка остановки ${cleanup.javaClass.simpleName}. ${vpnDetails()}")
                            if (failure == null) throw cleanup
                            failure.addSuppressed(cleanup)
                        } finally {
                            try {
                                try { activeTcp?.close() } finally { activeUdp?.close() }
                            } finally {
                                try {
                                    if (failure != null || stopFailed) tcpObservation.record {
                                        "checkpoint=afterStopAttempt idle=${VpnController.state.value == VpnState.Idle} " +
                                            "routeRemoved=$routeRemoved stopFailed=$stopFailed " +
                                            physicalTcpSnapshot(tcpBaseline, VpnController.transport.value.also { c1AfterStop = it })
                                    }
                                    val timeout = tcpCounterTimeout
                                    val primary = failure
                                    if (timeout != null && primary != null) {
                                        val afterStop = currentC1CounterSample()
                                        c1AfterStop = afterStop?.snapshot
                                        reportC1CounterTimeout(index + 1, timeout, afterStop, routeRemoved, stopFailed, primary)
                                    }
                                } finally {
                                    if (c1TraceRun != null) runCatching {
                                        val trace = c1Trace
                                        if (trace == null) {
                                            reportC1Phase("C1Trace/v1|${index + 1}|run=$c1TraceRun|coverage=UNAVAILABLE")
                                        } else {
                                            try {
                                                trace.afterStop(c1AfterStop)
                                            } finally {
                                                val lines = TransportTestHooks.finishC1SnapshotTrace(trace)
                                                lines.forEach { reportC1Phase("C1Trace/v1|${index + 1}|$it") }
                                            }
                                        }
                                    }
                                    runCatching { reportRouteReadiness("C1", index + 1, readiness) }
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    // Вложенный класс исключён из общего сканирования AndroidJUnitRunner.
    class Steps {
        @Test
        fun selectedStep() {
            val args = InstrumentationRegistry.getArguments()
            require(args.getString("class") == "${Steps::class.java.name}#selectedStep")
            require(!args.containsKey("testFile"))
            val digit = args.getString("c1Step")?.singleOrNull()
            require(digit != null && digit in '0'..'4')
            val target = requireNotNull(args.getString("transportTarget"))
            val ip = requireNotNull(ExperimentalTarget.parse(target))
            val test = TunTransportInstrumentedTest()
            val diagnostics = if (digit == '2') mutableListOf<Step2Diag>() else null
            val routeDiagnostics = if (digit in '3'..'4') mutableListOf<RouteReadiness>() else null
            try {
                test.runStep(digit - '0', target, ip, diagnostics, routeDiagnostics)
            } finally {
                diagnostics?.forEachIndexed { index, diag ->
                    runCatching { test.reportStep2(index + 1, diag) }
                }
                routeDiagnostics?.forEachIndexed { index, readiness ->
                    runCatching { test.reportRouteReadiness("step$digit", index + 1, readiness) }
                }
            }
        }
    }

    @Suppress("DEPRECATION")
    private fun runStep(
        step: Int, target: String, ip: Inet4Address, diagnostics: MutableList<Step2Diag>?,
        routeDiagnostics: MutableList<RouteReadiness>?,
    ) {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val connectivity = checkNotNull(instrumentation.targetContext.getSystemService(ConnectivityManager::class.java))
        fun requireDirect() {
            requireIdle()
            check(connectivity.allNetworks.none {
                checkNotNull(connectivity.getNetworkCapabilities(it)).hasTransport(NetworkCapabilities.TRANSPORT_VPN)
            }) { "Для прямой сети требуется отсутствие VPN" }
        }
        requireDirect()
        if (step == 0) {
            exchangeFixture(ip, 1) { protocol, sent, received -> reportProgress("step0=$protocol:$sent/$received") }
            requireDirect()
            return
        }
        ActivityScenario.launch(TransportTestActivity::class.java).use { scenario ->
            prepareVpn(scenario, false)
            var previous: UUID? = null
            repeat(if (step == 1) 1 else 2) { index ->
                val label = "step$step/session${index + 1}"
                val diag = diagnostics?.let { Step2Diag().also(it::add) }
                val extendedReadiness = routeDiagnostics?.let { RouteReadiness().also(it::add) }
                val readiness = diag?.readiness ?: extendedReadiness
                var owned: UUID? = null
                var failure: Throwable? = null
                try {
                    scenario.onActivity { activity ->
                        requireIdle()
                        val consent = VpnController.requestStart(activity, target)
                        if (consent != null) {
                            VpnController.abandonConsent(consent.id)
                            error("$label: требуется разрешение VPN")
                        }
                        check(VpnController.state.value == VpnState.Starting)
                        owned = checkNotNull(VpnController.currentSessionId)
                    }
                    val id = checkNotNull(owned)
                    check(id != previous)
                    previous = id
                    assertEquals(VpnState.EngineRunning, awaitTransition(label, VpnState.Starting, VpnState.TransportStarting))
                    diag?.owned = id
                    diag?.phase = "ROUTE_32"
                    if (readiness == null) {
                        assertOnlyFixtureRoute(connectivity, ip)
                    } else {
                        try {
                            requireDefaultVpnRoute(connectivity, instrumentation.targetContext, ip, id, readiness)
                        } finally {
                            if (readiness.outcome == "READY_TIMEOUT") diag?.phase = "READY_TIMEOUT"
                        }
                    }
                    diag?.phase = "BASELINE"
                    var before = snapshot()
                    diag?.baseline = before
                    check(before.sessionId == id && before.running && !before.finalized)
                    diag?.phase = "TCP"
                    exchangeFixture(
                        ip, maxOf(1, step - 1),
                        observeClientSource = readiness?.let { observation -> observation::recordTcpEcho },
                        observeTcpFailure = diag?.let { observation ->
                            { stage, error ->
                                observation.tcpFailureStage = stage
                                observation.tcpFailureType = error.javaClass.simpleName
                                observation.tcpErrno = (error.cause as? ErrnoException)?.errno
                            }
                        },
                    ) { protocol, sent, received ->
                        before = if (diag == null) {
                            verifyTunAdvanced(before, sent, received)
                        } else {
                            diag.phase = "COUNTERS"
                            diag.expectedSentDelta = sent
                            diag.expectedReceivedDelta = received
                            verifyTunAdvanced(before, sent, received) { diag.last = c1CounterSample(it) }
                        }
                        diag?.phase = "LIVE_CHECK"
                        check(before.running && !before.finalized)
                        diag?.phase = "PROGRESS"
                        reportProgress("$label=$protocol:$sent/$received")
                        diag?.phase = "DONE"
                    }
                } catch (error: Throwable) {
                    failure = error
                    if (diag != null) {
                        diag.failureCurrent = currentC1CounterSample()
                        if (diag.phase == "COUNTERS" && error is TimeoutCancellationException) {
                            diag.phase = "COUNTERS_TIMEOUT"
                        }
                    }
                    throw error
                } finally {
                    owned?.let { id ->
                        try {
                            diag?.cleanup = "STOP"
                            var requested = false
                            instrumentation.runOnMainSync {
                                if (VpnController.currentSessionId == id) {
                                    VpnController.stop()
                                    requested = true
                                }
                            }
                            val stopped = awaitTransition("$label Stop", VpnState.Stopping)
                            diag?.cleanup = "ROUTE_REMOVAL"
                            awaitRouteRemoval(connectivity, ip)
                            diag?.cleanup = "IDLE_CHECK"
                            check(requested && stopped == VpnState.Idle)
                            diag?.cleanup = "DIRECT_CHECK"
                            requireDirect()
                            diag?.cleanup = "FINAL_CHECK"
                            val final = snapshot()
                            check(final.sessionId == id && !final.running && final.finalized && final.connections == 0)
                            if (failure == null) {
                                check(final.transferred)
                                reportProgress("$label=closed")
                            }
                            diag?.cleanup = "DONE"
                        } catch (cleanup: Throwable) {
                            if (failure == null) throw cleanup
                            if (failure !== cleanup) failure.addSuppressed(cleanup)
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

    private fun reportSnapshot(session: Int, stage: String, snapshot: TransportSnapshot) {
        reportC1Phase("C1Snapshot/v1|$session|$stage|${snapshot.sessionId}")
    }

    private fun reportPublishedCounters(session: Int, stage: String, snapshot: TransportSnapshot) {
        reportC1Phase(
            "C1Published/v1|$session|$stage|${snapshot.sessionId}|" +
                "${snapshot.sentBytes}|${snapshot.receivedBytes}|${snapshot.finalized}",
        )
    }

    private fun reportC1Phase(value: String) {
        InstrumentationRegistry.getInstrumentation().sendStatus(2, Bundle().apply {
            putString("transportPhase", value)
        })
    }

    private data class C1CounterSample(val observedAtMs: Long, val snapshot: TransportSnapshot?)

    private class Step2Diag {
        var phase = "START"
        var cleanup = "NOT_STARTED"
        val readiness = RouteReadiness()
        var tcpFailureStage: FixtureTcpStage? = null
        var tcpFailureType: String? = null
        var tcpErrno: Int? = null
        var owned: UUID? = null
        var baseline: TransportSnapshot? = null
        var last: C1CounterSample? = null
        var failureCurrent: C1CounterSample? = null
        var expectedSentDelta: Int? = null
        var expectedReceivedDelta: Int? = null
    }

    private fun reportStep2(session: Int, d: Step2Diag) {
        fun emit(stage: String, fields: String) {
            runCatching { reportC1Phase("Step2A/v1|$session|$stage|$fields") }
        }
        emit(
            "result", "phase=${d.phase}|cleanup=${d.cleanup}|exactEcho=${d.readiness.exactTcpEcho}|source=${d.readiness.tcpSource}|" +
                "tcpFailureStage=${d.tcpFailureStage ?: "UNKNOWN"}|tcpFailureType=${d.tcpFailureType ?: "UNKNOWN"}|" +
                "tcpErrno=${d.tcpErrno ?: "UNKNOWN"}|expectedSentDelta=${d.expectedSentDelta ?: "UNKNOWN"}|" +
                "expectedReceivedDelta=${d.expectedReceivedDelta ?: "UNKNOWN"}",
        )
        emit("readiness", d.readiness.fields())
        val base = d.baseline
        fun sample(stage: String, value: TransportSnapshot?, observedAtMs: Long?, sampled: Boolean) {
            val at = "observedAtMs=${observedAtMs ?: "UNKNOWN"}"
            if (value == null) {
                emit(stage, "$at|snapshot=${if (sampled) "null" else "UNKNOWN"}")
                return
            }
            val flags = if (stage == "baseline" || base == null) "" else
                "|sameSession=${value.sessionId != null && value.sessionId == base.sessionId}|" +
                    "tunSentDelta=${value.tunSentPackets - base.tunSentPackets}|tunReceivedDelta=${value.tunReceivedPackets - base.tunReceivedPackets}|" +
                    "sentDelta=${value.sentBytes - base.sentBytes}|receivedDelta=${value.receivedBytes - base.receivedBytes}|" +
                    "tunSentUp=${value.tunSentPackets > base.tunSentPackets}|tunReceivedUp=${value.tunReceivedPackets > base.tunReceivedPackets}|" +
                    "sentExact=${d.expectedSentDelta?.let { value.sentBytes == base.sentBytes + it } ?: "UNKNOWN"}|" +
                    "receivedExact=${d.expectedReceivedDelta?.let { value.receivedBytes == base.receivedBytes + it } ?: "UNKNOWN"}"
            emit(
                stage, "$at|owned=${value.sessionId != null && value.sessionId == d.owned}|" +
                    "sent=${value.sentBytes}|received=${value.receivedBytes}|tunSent=${value.tunSentPackets}|tunReceived=${value.tunReceivedPackets}|" +
                    "openedTcp=${value.openedTcp}|closedTcp=${value.closedTcp}|running=${value.running}|finalized=${value.finalized}$flags",
            )
        }
        sample("baseline", base, null, base != null)
        sample("last-evaluated", d.last?.snapshot, d.last?.observedAtMs, d.last != null)
        if (d.phase != "DONE") {
            val stage = if (d.phase == "COUNTERS_TIMEOUT") "timeout-current" else "failure-current"
            sample(stage, d.failureCurrent?.snapshot, d.failureCurrent?.observedAtMs, d.failureCurrent != null)
        }
    }

    private data class C1CounterTimeout(
        val baseline: C1CounterSample?,
        val lastEvaluated: C1CounterSample?,
        val timeoutCurrent: C1CounterSample?,
        val tcpSource: String,
        val expectedSent: Long,
        val expectedReceived: Long,
    )

    private fun c1CounterSample(snapshot: TransportSnapshot?): C1CounterSample? =
        runCatching { C1CounterSample(SystemClock.elapsedRealtime(), snapshot) }.getOrNull()

    private fun currentC1CounterSample(): C1CounterSample? =
        runCatching { c1CounterSample(VpnController.transport.value) }.getOrNull()

    private fun reportC1CounterTimeout(
        session: Int, timeout: C1CounterTimeout, afterStop: C1CounterSample?,
        routeRemoved: Boolean, stopFailed: Boolean, primary: Throwable,
    ) {
        val baselineId = timeout.baseline?.snapshot?.sessionId
        val evaluated = timeout.lastEvaluated?.snapshot
        val current = timeout.timeoutCurrent?.snapshot
        val sameContent = if (evaluated == null || current == null) "UNKNOWN" else (evaluated == current).toString()
        fun report(stage: String, sample: C1CounterSample?, extra: String = "") {
            runCatching {
                val value = sample?.snapshot
                val prefix = "C1CounterDiag/v1|$session|$stage|baselineSession=$baselineId|$extra"
                if (sample == null || value == null) {
                    reportC1Phase("$prefix|observedAtMs=${sample?.observedAtMs}|snapshot=unavailable")
                } else {
                    reportC1Phase(
                        "$prefix|observedAtMs=${sample.observedAtMs}|snapshotSession=${value.sessionId}|" +
                            "sent=${value.sentBytes}|received=${value.receivedBytes}|" +
                            "tunSent=${value.tunSentPackets}|tunReceived=${value.tunReceivedPackets}|" +
                            "openedTcp=${value.openedTcp}|closedTcp=${value.closedTcp}|" +
                            "running=${value.running}|finalized=${value.finalized}",
                    )
                }
            }.exceptionOrNull()?.let { if (it !== primary) primary.addSuppressed(it) }
        }
        report(
            "baseline", timeout.baseline,
            "tcpEcho=verified|source=${timeout.tcpSource}|path=UNKNOWN|" +
                "expectedSent=${timeout.expectedSent}|expectedReceived=${timeout.expectedReceived}",
        )
        report("last-evaluated", timeout.lastEvaluated)
        report("timeout-current", timeout.timeoutCurrent, "sameContentAsEvaluated=$sameContent")
        report("after-stop-attempt", afterStop, "routeRemoved=$routeRemoved|stopFailed=$stopFailed")
    }

    private fun reportProgress(value: String) {
        InstrumentationRegistry.getInstrumentation().sendStatus(2, Bundle().apply {
            putString("transportProgress", value)
        })
    }

    internal enum class FixtureTcpStage { CONNECT, WRITE, READ }

    internal fun exchangeAll(
        ip: InetAddress,
        tcpObservation: PhysicalTcpObservation? = null,
        observeClientSource: ((String, String) -> Unit)? = null,
        observeTcpFailure: ((FixtureTcpStage, IOException) -> Unit)? = null,
        tcpPayload: ByteArray? = null,
        verified: (String, Int, Int) -> Unit,
    ) = exchangeFixture(ip, 3, tcpObservation, observeClientSource, observeTcpFailure, tcpPayload, verified)

    private fun exchangeFixture(
        ip: InetAddress,
        protocolCount: Int,
        tcpObservation: PhysicalTcpObservation? = null,
        observeClientSource: ((String, String) -> Unit)? = null,
        observeTcpFailure: ((FixtureTcpStage, IOException) -> Unit)? = null,
        tcpPayload: ByteArray? = null,
        verified: (String, Int, Int) -> Unit,
    ) {
        val tcp = tcpPayload ?: byteArrayOf(1, 2, 3, 4, 97)
        var echoMatched = false
        val echo: () -> Unit = {
            Socket(Proxy.NO_PROXY).use { client ->
                assertArrayEquals("TCP echo", tcp, exchangeTcp(client, ip, tcp, observeTcpFailure))
                echoMatched = true
                observeClientSource?.invoke("TCP", clientSource { client.localAddress })
            }
        }
        if (tcpObservation == null) {
            echo()
        } else {
            tcpObservation.stage(PhysicalTcpStage.PAYLOAD, {
                "expected=${tcp.size} echoMatched=$echoMatched"
            }, echo)
        }
        verified("TCP", tcp.size, tcp.size)
        if (protocolCount == 1) return

        val udp = byteArrayOf(5, 4, 3, 2, -14)
        DatagramSocket().use {
            assertArrayEquals("UDP echo", udp, exchangeUdp(it, ip, 39_052, udp))
            observeClientSource?.invoke("UDP", clientSource { it.localAddress })
        }
        verified("UDP", udp.size, udp.size)
        if (protocolCount == 2) return

        val dns = byteArrayOf(
            0x12, 0x34, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0,
            7, 101, 120, 97, 109, 112, 108, 101, 4, 116, 101, 115, 116, 0, 0, 1, 0, 1,
        )
        val dnsReply = dns.copyOf().apply {
            this[2] = 0x81.toByte()
            this[3] = 0x80.toByte()
            this[7] = 1
        } + byteArrayOf(0xc0.toByte(), 12, 0, 1, 0, 1, 0, 0, 0, 60, 0, 4, 192.toByte(), 0, 2, 45)
        DatagramSocket().use {
            assertArrayEquals("DNS A через UDP", dnsReply, exchangeUdp(it, ip, 39_053, dns))
            observeClientSource?.invoke("DNS/UDP", clientSource { it.localAddress })
        }
        verified("DNS/UDP", dns.size, dnsReply.size)
    }

    private inline fun clientSource(readAddress: () -> InetAddress?): String = runCatching {
        val address = readAddress()
        when {
            address == null || address.isAnyLocalAddress -> "UNKNOWN"
            address.hostAddress == "192.0.2.1" -> "TUN_ADDRESS"
            else -> "OTHER"
        }
    }.getOrElse { "UNKNOWN sourceError=${it.javaClass.simpleName}" }

    private fun exchangeTcp(
        client: Socket,
        ip: InetAddress,
        payload: ByteArray,
        observeFailure: ((FixtureTcpStage, IOException) -> Unit)? = null,
    ): ByteArray {
        client.soTimeout = TIMEOUT
        observeFixtureTcpFailure(FixtureTcpStage.CONNECT, observeFailure) {
            client.connect(InetSocketAddress(ip, 39_052), TIMEOUT)
        }
        observeFixtureTcpFailure(FixtureTcpStage.WRITE, observeFailure) {
            client.getOutputStream().write(payload)
        }
        return observeFixtureTcpFailure(FixtureTcpStage.READ, observeFailure) {
            ByteArray(payload.size).also { DataInputStream(client.getInputStream()).readFully(it) }
        }
    }

    private inline fun <T> observeFixtureTcpFailure(
        stage: FixtureTcpStage,
        noinline observeFailure: ((FixtureTcpStage, IOException) -> Unit)?,
        operation: () -> T,
    ): T {
        if (observeFailure == null) return operation()
        try {
            return operation()
        } catch (error: IOException) {
            runCatching { observeFailure(stage, error) }
            throw error
        }
    }

    private fun exchangeUdp(client: DatagramSocket, ip: InetAddress, port: Int, payload: ByteArray): ByteArray {
        client.soTimeout = TIMEOUT
        client.connect(InetSocketAddress(ip, port))
        client.send(DatagramPacket(payload, payload.size))
        val packet = DatagramPacket(ByteArray(512), 512)
        client.receive(packet)
        return packet.data.copyOf(packet.length)
    }

    internal fun assertOnlyFixtureRoute(connectivity: ConnectivityManager, ip: InetAddress) = runBlocking {
        withTimeout(TIMEOUT.toLong()) {
            while (!assertOnlyFixtureRouteIfPresent(connectivity, ip)) delay(100)
        }
    }

    internal fun assertOnlyFixtureRouteIfPresent(connectivity: ConnectivityManager, ip: InetAddress): Boolean {
        val link = findVpnRoute(connectivity, ip) ?: return false
        assertFixtureRoutes(link, ip)
        return true
    }

    private fun assertFixtureRoutes(link: LinkProperties, ip: InetAddress) {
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

    private enum class VpnReadiness {
        NO_VISIBLE_ROUTE, ROUTE_REJECTED, UID_MISMATCH, OWNER_UNSUPPORTED, PROCESS_BOUND, ACTIVE_UNAVAILABLE,
        CAPABILITIES_UNAVAILABLE, ACTIVE_NOT_VPN, OWNER_UNCONFIRMED, LINK_UNAVAILABLE,
        DEFAULT_ROUTE_MISSING, SESSION_UNCONFIRMED, ACTIVE_CHANGED, DEADLINE_EXPIRED, READY,
    }

    private data class ReadinessSample(val state: VpnReadiness, val atMs: Long)

    private class RouteReadiness {
        private var initial: ReadinessSample? = null
        private var latest: ReadinessSample? = null
        private var firstReadyAtMs: Long? = null
        var outcome = "UNKNOWN"
        var exactTcpEcho = false
            private set
        var tcpSource = "UNKNOWN"
            private set

        fun record(state: VpnReadiness, atMs: Long = SystemClock.elapsedRealtime()) {
            val sample = ReadinessSample(state, atMs)
            if (initial == null) initial = sample
            latest = sample
            if (state == VpnReadiness.READY) firstReadyAtMs = sample.atMs
        }

        fun recordTcpEcho(protocol: String, source: String) {
            if (protocol != "TCP") return
            exactTcpEcho = true
            tcpSource = if (source == "TUN_ADDRESS" || source == "OTHER") source else "UNKNOWN"
        }

        fun fields(): String {
            fun format(sample: ReadinessSample?) = "${sample?.state ?: "UNKNOWN"}:${sample?.atMs ?: "UNKNOWN"}"
            return "initial=${format(initial)}|last=${format(latest)}|firstReadyAtMs=${firstReadyAtMs ?: "UNKNOWN"}"
        }
    }

    private fun reportRouteReadiness(method: String, session: Int, readiness: RouteReadiness) {
        reportC1Phase(
            "DefaultVpnReady/v1|$method|$session|outcome=${readiness.outcome}|${readiness.fields()}|" +
                "exactTcpEcho=${readiness.exactTcpEcho}|tcpSource=${readiness.tcpSource}",
        )
    }

    private fun requireDefaultVpnRoute(
        connectivity: ConnectivityManager, target: Context, ip: Inet4Address, id: UUID, readiness: RouteReadiness,
    ) {
        val ready = try {
            awaitDefaultVpnRoute(connectivity, target, ip, id, readiness)
        } catch (error: TimeoutCancellationException) {
            readiness.outcome = "READY_TIMEOUT"
            throw error
        } catch (error: Throwable) {
            readiness.outcome = "ROUTE_FAILED"
            throw error
        }
        if (!ready) {
            readiness.outcome = "READY_TIMEOUT"
            error("Окно готовности default VPN истекло")
        }
        readiness.outcome = "READY"
    }

    private fun awaitDefaultVpnRoute(
        connectivity: ConnectivityManager, target: Context, ip: Inet4Address, id: UUID, readiness: RouteReadiness,
    ): Boolean = runBlocking {
        val deadline = SystemClock.elapsedRealtime() + TIMEOUT
        withTimeout(TIMEOUT.toLong()) {
            var accepted: Boolean
            while (true) {
                val state = try {
                    defaultVpnReadiness(connectivity, target, ip, id)
                } catch (error: AssertionError) {
                    readiness.record(VpnReadiness.ROUTE_REJECTED)
                    throw error
                }
                val observedAt = SystemClock.elapsedRealtime()
                if (state == VpnReadiness.READY) {
                    accepted = observedAt < deadline
                    readiness.record(if (accepted) state else VpnReadiness.DEADLINE_EXPIRED, observedAt)
                    break
                }
                readiness.record(state, observedAt)
                delay(100)
            }
            accepted
        }
    }

    private suspend fun defaultVpnReadiness(
        connectivity: ConnectivityManager, target: Context, ip: Inet4Address, id: UUID,
    ): VpnReadiness {
        if (!assertOnlyFixtureRouteIfPresent(connectivity, ip)) return VpnReadiness.NO_VISIBLE_ROUTE
        val uid = Process.myUid()
        if (uid != target.applicationInfo.uid) return VpnReadiness.UID_MISMATCH
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) return VpnReadiness.OWNER_UNSUPPORTED
        if (connectivity.boundNetworkForProcess != null) return VpnReadiness.PROCESS_BOUND
        val active = connectivity.activeNetwork ?: return VpnReadiness.ACTIVE_UNAVAILABLE
        val capabilities = connectivity.getNetworkCapabilities(active) ?: return VpnReadiness.CAPABILITIES_UNAVAILABLE
        if (!capabilities.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) return VpnReadiness.ACTIVE_NOT_VPN
        if (capabilities.ownerUid != uid) return VpnReadiness.OWNER_UNCONFIRMED
        val link = connectivity.getLinkProperties(active) ?: return VpnReadiness.LINK_UNAVAILABLE
        if (link.routes.none {
            it.destination.address == ip && it.destination.prefixLength == 32 &&
                (Build.VERSION.SDK_INT < 33 || it.type == RouteInfo.RTN_UNICAST)
        }) return VpnReadiness.DEFAULT_ROUTE_MISSING
        assertFixtureRoutes(link, ip)

        // Идентификатор жизненного цикла читается только в главном потоке.
        val sameSession = withContext(Dispatchers.Main.immediate) {
            val live = VpnController.transport.value
            VpnController.state.value == VpnState.EngineRunning && VpnController.currentSessionId == id &&
                live != null && live.sessionId == id && live.running && !live.finalized
        }
        if (!sameSession) return VpnReadiness.SESSION_UNCONFIRMED
        if (connectivity.boundNetworkForProcess != null) return VpnReadiness.PROCESS_BOUND
        return if (connectivity.activeNetwork == active) VpnReadiness.READY else VpnReadiness.ACTIVE_CHANGED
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

    private fun verifyTunAdvanced(
        before: TransportSnapshot, sent: Int, received: Int,
        onEvaluated: ((TransportSnapshot?) -> Unit)? = null,
    ): TransportSnapshot = runBlocking {
        withTimeout(TIMEOUT.toLong()) {
            VpnController.transport.first { current ->
                onEvaluated?.invoke(current)
                current != null && current.sessionId != null && current.sessionId == before.sessionId &&
                    current.tunSentPackets > before.tunSentPackets &&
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
