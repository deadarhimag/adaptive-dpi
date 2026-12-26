package org.adaptivedpi.android

import android.net.VpnService
import android.util.Log
import androidx.test.core.app.ActivityScenario
import androidx.test.platform.app.InstrumentationRegistry
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.adaptivedpi.android.vpn.ExperimentalTarget
import org.adaptivedpi.android.vpn.StopGapProbe
import org.adaptivedpi.android.vpn.VpnController
import org.adaptivedpi.android.vpn.VpnState
import org.adaptivedpi.android.vpn.diagnostics.VpnEventHistory
import org.adaptivedpi.android.vpn.diagnostics.VpnEventType
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.UUID
import java.util.concurrent.TimeUnit

/** Отдельный одноразовый стенд с выданным согласием, без посылки пакетов тестом. */
class StopGapTest {
    @Test
    fun queuedLossEntersAfterBothRemovalsBeforeStopCompletes() {
        val target = checkNotNull(InstrumentationRegistry.getArguments().getString("transportTarget"))
        checkNotNull(ExperimentalTarget.parse(target))
        ActivityScenario.launch(TransportTestActivity::class.java).use { activity ->
            lateinit var a: UUID
            lateinit var b: UUID
            lateinit var probe: StopGapProbe
            activity.onActivity {
                assertNull(VpnService.prepare(it))
                assertEquals(VpnState.Idle, VpnController.state.value)
                assertNull(VpnController.currentSessionId)
                assertNull(StopGapProbe.active)
            }
            withStopGapCleanup(
                stopAndWait = {
                    StopGapProbe.active?.apply {
                        allowSecond.countDown()
                        allowCleanup.countDown()
                    }
                    StopGapProbe.active = null
                    onMain { if (VpnController.state.value.canStop) VpnController.stop() }
                    runBlocking {
                        withTimeout(20_000) { VpnController.state.first { !it.canStop } }
                    }
                },
                snapshot = {
                    onMain {
                        StopGapResources(VpnController.state.value, VpnController.currentSessionId,
                            VpnController.resourcesBlocked.value)
                    }
                },
                report = { Log.i("StopGap41", it) },
            ) {
                activity.onActivity {
                    start(it, target)
                    a = checkNotNull(VpnController.currentSessionId)
                    probe = StopGapProbe("${VpnController.processIdentity}:$a")
                    StopGapProbe.active = probe
                }
                check(probe.registered.await(20, TimeUnit.SECONDS)) { "Нет первой регистрации: ${probe.points()}" }
                val first = listOf("registered/1", "queued")
                assertEquals(first, probe.points())
                activity.onActivity {
                    assertEquals(a, VpnController.currentSessionId)
                    assertEquals(VpnState.TransportStarting, VpnController.state.value)
                    VpnController.stop()
                    stopping(a)
                    probe.record("stopAccepted")
                }
                probe.allowSecond.countDown()
                check(probe.removed.await(20, TimeUnit.SECONDS)) { "Нет паузы очистки: ${probe.points()}" }
                val held = first + listOf("finish", "stopAccepted", "registered/2",
                    "remove/1", "removed/1", "remove/2", "removed/2", "hold")
                assertEquals(held, probe.points())
                activity.onActivity {
                    stopping(a)
                    // null также возвращается при успешном старте. Нужны прежние ID и состояние.
                    assertNull(VpnController.requestStart(it))
                    stopping(a)
                    probe.record("rejectedB")
                }
                check(probe.deliver()) { "Handler не принял работу A" }
                check(probe.returned.await(10, TimeUnit.SECONDS)) { "Работа A не завершилась: ${probe.points()}" }
                activity.onActivity { stopping(a) }
                val observed = held + listOf("rejectedB", "entered", "returned")
                assertEquals(observed, probe.points())
                probe.allowCleanup.countDown()
                awaitState(VpnState.Idle)
                activity.onActivity {
                    assertNull(VpnController.currentSessionId)
                    assertFalse(VpnController.resourcesBlocked.value)
                    assertEquals(observed + listOf("released", "destroy", "end/ServiceDestroyed/false"), probe.points())
                    StopGapProbe.active = null
                    start(it, null)
                    b = checkNotNull(VpnController.currentSessionId)
                    assertNotEquals(a, b)
                    Log.i("StopGap41", "A=$a admittedB=$b")
                }
                awaitState(VpnState.TestSessionRunning)
                activity.onActivity {
                    assertEquals(b, VpnController.currentSessionId)
                    VpnController.stop()
                }
                awaitState(VpnState.Idle)
                // Запись более позднего Stop служит границей обработки асинхронного журнала.
                val history = runBlocking {
                    withTimeout(10_000) {
                        VpnEventHistory.state.first { h ->
                            h.entries.any { it.sessionId == b && it.type == VpnEventType.Stopped }
                        }
                    }
                }
                check(history.loaded && !history.storageError && history.droppedCritical == 0L &&
                    history.droppedInformational == 0L && history.unreadableRecords == 0L)
                val events = history.entries.filter { it.sessionId == a }.map { it.type }
                Log.i("StopGap41", "A=$a events=$events")
                assertEquals(1, events.count { it == VpnEventType.StartRequested })
                assertEquals(1, events.count { it == VpnEventType.StopFromApp })
                assertEquals(1, events.count { it == VpnEventType.Stopped })
                assertTrue(events.none { it in setOf(VpnEventType.TransportNetworkLost,
                    VpnEventType.TransportNetworkChanged, VpnEventType.StopFromNotification,
                    VpnEventType.StopError, VpnEventType.UnexpectedStop, VpnEventType.SystemRevoked) })
            }
        }
    }

    // При аварии Activity может быть уже закрыта. Исключения возвращаем в поток теста.
    private fun <T> onMain(action: () -> T): T {
        var result: Result<T>? = null
        InstrumentationRegistry.getInstrumentation().runOnMainSync { result = runCatching(action) }
        return checkNotNull(result).getOrThrow()
    }

    private fun start(activity: TransportTestActivity, target: String?) {
        val consent = VpnController.requestStart(activity, target)
        if (consent != null) VpnController.abandonConsent(consent.id)
        assertNull(consent)
        assertEquals(VpnState.Starting, VpnController.state.value)
    }

    private fun stopping(owner: UUID) {
        assertEquals(VpnState.Stopping, VpnController.state.value)
        assertEquals(owner, VpnController.currentSessionId)
        assertFalse(VpnController.resourcesBlocked.value)
    }

    private fun awaitState(expected: VpnState) = runBlocking {
        withTimeout(20_000) { VpnController.state.first { it == expected } }
    }
}
