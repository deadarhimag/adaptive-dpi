package org.adaptivedpi.android.vpn

import org.junit.Rule
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class VpnUserStopEvidenceTest {
    @get:Rule(order = Int.MIN_VALUE)
    internal val evidence = VpnTestEvidence()

    @Test
    fun explicitAppAndNotificationStopAreAcceptedOnlyByCurrentOwner() {
        for (notification in listOf(false, true)) evidence.perform(
            "verify-explicit-stop-owner", conditions = mapOf("notification" to notification),
        ) {
            val lifecycle = VpnLifecycle()
            val observed = mutableListOf<Boolean>()
            installRunningOwner(lifecycle, "current") { observed += lifecycle.acceptedUserStop("current") }

            lifecycle.stop("stale", fromNotification = notification)
            assertFalse(lifecycle.acceptedUserStop("current"))
            assertTrue(observed.isEmpty())

            lifecycle.stop("current", fromNotification = notification)
            lifecycle.stop("current", fromNotification = notification)
            assertEquals(listOf(true), observed)
            assertFalse(lifecycle.acceptedUserStop("stale"))
            complete(lifecycle, "current")
            assertFalse(lifecycle.acceptedUserStop("current"))

            installRunningOwner(lifecycle, "next") { error("Stop не запрошен") }
            assertFalse(lifecycle.acceptedUserStop("next"))
        }
    }

    @Test
    fun networkStoppingAndLateUserStopStayUnattributedWithSuccessfulCleanup() {
        for (lateUserRequest in listOf(false, true)) evidence.perform(
            "verify-network-stop-attribution", conditions = mapOf("lateUserRequest" to lateUserRequest),
        ) {
            val lifecycle = VpnLifecycle()
            val observed = mutableListOf<Boolean>()
            installRunningOwner(lifecycle, "current") { observed += lifecycle.acceptedUserStop("current") }
            // Общий переход stopForNetwork для потери и смены физической сети.
            lifecycle.update("current", VpnEvent.StopRequested)
            if (lateUserRequest) lifecycle.stop("current")
            assertEquals(if (lateUserRequest) listOf(false) else emptyList<Boolean>(), observed)
            assertFalse(lifecycle.acceptedUserStop("current"))
            complete(lifecycle, "current")
            assertFalse(lifecycle.acceptedUserStop("current"))
        }
    }

    @Test
    fun stopWithoutAttachedOrAuthorizedOwnerCannotCreateEvidence() {
        val lifecycle = VpnLifecycle()
        assertTrue(lifecycle.beginConsent("pending"))
        lifecycle.stop("pending")
        assertFalse(lifecycle.acceptedUserStop("pending"))
        lifecycle.update("pending", VpnEvent.StartRequested)
        lifecycle.stop("pending")
        assertTrue(lifecycle.attachService("pending") { error("Повторная команда") })
        lifecycle.stop("pending")
        assertFalse(lifecycle.acceptedUserStop("pending"))
        complete(lifecycle, "pending")
    }

    private fun installRunningOwner(lifecycle: VpnLifecycle, id: String, stop: () -> Unit) {
        assertTrue(lifecycle.beginConsent(id))
        lifecycle.update(id, VpnEvent.StartRequested)
        assertTrue(lifecycle.attachService(id, stop))
        lifecycle.update(id, VpnEvent.TransportTunCreated)
        lifecycle.update(id, VpnEvent.EngineConfirmed)
        assertEquals(VpnState.EngineRunning, lifecycle.state.value)
    }

    private fun complete(lifecycle: VpnLifecycle, id: String) {
        lifecycle.serviceEnded(id, VpnEvent.ServiceDestroyed)
        assertEquals(VpnState.Idle, lifecycle.state.value)
    }
}
