package org.adaptivedpi.android

import org.adaptivedpi.android.vpn.VpnState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertSame
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.UUID
import java.util.concurrent.TimeoutException

class StopGapCleanupTest {
    @Test
    fun timeoutAndBlockedFailureRemainSecondaryToOriginalAssertion() {
        val primary = AssertionError("Нет входа A")
        val timeout = TimeoutException("Stop A")
        val reports = mutableListOf<String>()
        val thrown = assertThrows(AssertionError::class.java) {
            withStopGapCleanup({ throw timeout }, { StopGapResources(VpnState.Failed, null, true) },
                reports::add) { throw primary }
        }
        assertSame(primary, thrown)
        assertEquals(2, thrown.suppressed.size)
        assertSame(timeout, thrown.suppressed[0])
        val message = reports.single()
        assertEquals(message, thrown.suppressed[1].message)
        assertTrue(message.contains("state=Failed"))
        assertTrue(message.contains("resourcesBlocked=true"))
        assertTrue(message.contains("controllerReleased=false"))
    }

    @Test
    fun failedWithReleasedResourcesIsDistinctFromBlockedAndFromIdle() {
        val reports = mutableListOf<String>()
        assertThrows(IllegalStateException::class.java) {
            withStopGapCleanup({ reports.add("stop") }, { StopGapResources(VpnState.Failed, null, false) },
                reports::add) { reports.add("scenario") }
        }
        assertEquals(listOf("scenario", "stop"), reports.take(2))
        assertTrue(reports.last().contains("controllerReleased=true"))
    }

    @Test
    fun failureToReadSnapshotCannotHideStopError() {
        val stop = IllegalStateException("Stop")
        val read = IllegalStateException("Нет снимка")
        val thrown = assertThrows(IllegalStateException::class.java) {
            withStopGapCleanup({ throw stop }, { throw read }, { error("Нет данных") }) { Unit }
        }
        assertSame(stop, thrown)
        assertSame(read, thrown.suppressed.single())
    }

    @Test
    fun successfulCleanupRequiresIdleNoOwnerAndNoBlock() {
        val idle = StopGapResources(VpnState.Idle, null, false)
        assertFalse(idle.copy(state = VpnState.Stopping).controllerReleased)
        assertFalse(idle.copy(owner = UUID(0, 1)).controllerReleased)
        assertFalse(idle.copy(resourcesBlocked = true).controllerReleased)
        val order = mutableListOf<String>()
        withStopGapCleanup({ order.add("stop") }, { idle }, { order.add("reported") }) { order.add("scenario") }
        assertEquals(listOf("scenario", "stop", "reported"), order)
    }
}
