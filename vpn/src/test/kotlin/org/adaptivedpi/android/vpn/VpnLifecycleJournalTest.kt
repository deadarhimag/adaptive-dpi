package org.adaptivedpi.android.vpn

import org.adaptivedpi.android.vpn.diagnostics.DiagnosticCode
import org.adaptivedpi.android.vpn.diagnostics.VpnEventType
import org.adaptivedpi.android.vpn.diagnostics.VpnJournalEvent
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.UUID

class VpnLifecycleJournalTest {
    private val recorded = mutableListOf<VpnJournalEvent>()
    private val lifecycle = VpnLifecycle { recorded.add(it) }

    @Test
    fun logsConsentThenActualStartAndOnlyTheFirstStopSource() {
        val session = UUID.randomUUID()
        val id = "process:$session"
        assertTrue(lifecycle.beginConsent(id))
        assertTrue(recorded.isEmpty())
        lifecycle.permissionResult(id, VpnEventType.PermissionRequested)
        lifecycle.permissionResult(id, VpnEventType.PermissionRequested)
        lifecycle.permissionResult(id, VpnEventType.PermissionGranted)
        lifecycle.update(id, VpnEvent.StartRequested)
        assertTrue(lifecycle.attachService(id) { })
        assertFalse(recorded.any { it.type == VpnEventType.Started })

        lifecycle.update(id, VpnEvent.ServiceStarted)
        lifecycle.update(id, VpnEvent.ServiceStarted)
        lifecycle.stop(id, fromNotification = true)
        lifecycle.stop()
        lifecycle.serviceEnded(id, VpnEvent.ServiceDestroyed)
        lifecycle.serviceEnded(id, VpnEvent.ServiceDestroyed)
        assertEquals(
            listOf(
                VpnEventType.PermissionRequested, VpnEventType.PermissionGranted, VpnEventType.StartRequested,
                VpnEventType.Started, VpnEventType.StopFromNotification, VpnEventType.Stopped,
            ),
            recorded.map { it.type },
        )
        assertTrue(recorded.all { it.sessionId == session })
    }

    @Test
    fun logsSystemRevocationOnceAndKeepsTheSuccessorSeparate() {
        val first = "process:${UUID.randomUUID()}"
        val second = "process:${UUID.randomUUID()}"
        start(first)
        lifecycle.serviceEnded(first, VpnEvent.SystemConsentRevoked)
        lifecycle.serviceEnded(first, VpnEvent.SystemConsentRevoked)
        assertEquals(VpnState.ConsentRevoked, lifecycle.state.value)

        start(second)
        lifecycle.stop(first, fromNotification = true)
        assertEquals(VpnState.TestSessionRunning, lifecycle.state.value)
        lifecycle.stop()
        lifecycle.stop(second, fromNotification = true)
        lifecycle.serviceEnded(second, VpnEvent.ServiceDestroyed)
        assertEquals(
            listOf(
                VpnEventType.StartRequested, VpnEventType.Started, VpnEventType.SystemRevoked,
                VpnEventType.StartRequested, VpnEventType.Started, VpnEventType.StopFromApp, VpnEventType.Stopped,
            ),
            recorded.map { it.type },
        )
        assertTrue(recorded.take(3).all { it.sessionId == first.toSessionUuid() })
        assertTrue(recorded.drop(3).all { it.sessionId == second.toSessionUuid() })
    }

    @Test
    fun lateServiceStopFromAIsIgnoredWhileEngineBIsRunning() {
        val a = UUID(0, 1)
        val b = UUID(0, 2)
        val stops = mutableListOf<UUID>()
        fun startEngine(session: UUID): String {
            val id = "process:$session"
            assertTrue(lifecycle.beginConsent(id))
            lifecycle.update(id, VpnEvent.StartRequested)
            assertTrue(lifecycle.attachService(id) { stops.add(session) })
            lifecycle.update(id, VpnEvent.TransportTunCreated)
            lifecycle.update(id, VpnEvent.EngineConfirmed)
            assertEquals(VpnState.EngineRunning, lifecycle.state.value)
            assertEquals(session, lifecycle.currentSessionId)
            return id
        }

        // Синтетический вход на границе VpnController.serviceStopping → VpnLifecycle.update.
        fun serviceStop(id: String) = { lifecycle.update(id, VpnEvent.StopRequested) }

        val idA = startEngine(a)
        val lateStop = serviceStop(idA)
        lifecycle.stop()
        lifecycle.serviceEnded(idA, VpnEvent.ServiceDestroyed)
        assertEquals(VpnState.Idle, lifecycle.state.value)
        assertNull(lifecycle.currentSessionId)

        val idB = startEngine(b)
        val before = recorded.toList()
        lateStop()
        assertEquals(VpnState.EngineRunning, lifecycle.state.value)
        assertEquals(b, lifecycle.currentSessionId)
        assertFalse(lifecycle.resourcesBlocked.value)
        assertNull(lifecycle.cleanupDelay.value)
        assertEquals(listOf(a), stops)
        assertEquals(before, recorded)

        serviceStop(idB).invoke()
        assertEquals(VpnState.Stopping, lifecycle.state.value)
        assertEquals(b, lifecycle.currentSessionId)
        assertEquals(listOf(a), stops)
        lifecycle.stop()
        assertEquals(listOf(a, b), stops)
        lifecycle.serviceEnded(idB, VpnEvent.ServiceDestroyed)
        assertEquals(VpnState.Idle, lifecycle.state.value)
        assertNull(lifecycle.currentSessionId)
        assertEquals(listOf(a, b), recorded.filter { it.type == VpnEventType.Stopped }.map { it.sessionId })
    }

    @Test
    fun distinguishesFailuresAndDoesNotInventSystemRevocationOrTunCreation() {
        val denied = "process:${UUID.randomUUID()}"
        val unavailable = "process:${UUID.randomUUID()}"
        val failed = "process:${UUID.randomUUID()}"
        lifecycle.beginConsent(denied)
        lifecycle.update(denied, VpnEvent.ConsentDenied)
        lifecycle.beginConsent(unavailable)
        lifecycle.update(unavailable, VpnEvent.StartRequested)
        lifecycle.update(unavailable, VpnEvent.ConsentRevoked)
        lifecycle.beginConsent(failed)
        lifecycle.update(failed, VpnEvent.StartRequested)
        lifecycle.update(failed, VpnEvent.ServiceFailed, DiagnosticCode.TunnelFailed)
        assertEquals(
            listOf(
                VpnEventType.PermissionDenied, VpnEventType.StartRequested, VpnEventType.PermissionUnavailable,
                VpnEventType.StartRequested, VpnEventType.StartError,
            ),
            recorded.map { it.type },
        )
        assertEquals(DiagnosticCode.TunnelFailed, recorded.last().code)
        assertEquals(VpnState.StartFailed, recorded.last().state)
    }

    @Test
    fun restorationRecordsUiAndLeavesVpnStateAlone() {
        val id = "process:${UUID.randomUUID()}"
        start(id)
        lifecycle.activityRestored(sameProcess = true)
        assertEquals(VpnEventType.ActivityRestored, recorded.last().type)
        assertEquals(id.toSessionUuid(), recorded.last().sessionId)
        assertEquals(1, recorded.count { it.type == VpnEventType.Started })
        assertEquals(VpnState.TestSessionRunning, lifecycle.state.value)

        val restored = mutableListOf<VpnJournalEvent>()
        val newProcess = VpnLifecycle { restored.add(it) }
        newProcess.activityRestored(sameProcess = false)
        assertEquals(VpnEventType.ProcessStateRestored, restored.single().type)
        assertNull(restored.single().sessionId)
        assertEquals(VpnState.Idle, newProcess.state.value)
    }

    private fun start(id: String) {
        assertTrue(lifecycle.beginConsent(id))
        lifecycle.update(id, VpnEvent.StartRequested)
        assertTrue(lifecycle.attachService(id) { })
        lifecycle.update(id, VpnEvent.ServiceStarted)
    }
}
