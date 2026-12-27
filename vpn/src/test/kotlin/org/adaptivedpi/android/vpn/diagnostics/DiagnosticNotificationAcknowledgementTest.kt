package org.adaptivedpi.android.vpn.diagnostics

import org.adaptivedpi.android.vpn.VpnState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.util.UUID

class DiagnosticNotificationAcknowledgementTest {
    @get:Rule val folder = TemporaryFolder()

    @Test
    fun acknowledgingUnpostedErrorPreventsNotificationAfterReopening() {
        val denied = mutableListOf<UUID>()
        val original = center { event ->
            denied += event.id
            false
        }
        val running = VpnSnapshot(VpnState.TestSessionRunning)
        val acknowledgedId = original.record(DiagnosticCode.EngineHung, running).id
        val unreadId = original.record(DiagnosticCode.EngineHung, running).id
        assertEquals(listOf(acknowledgedId, unreadId), denied)
        assertTrue(original.events.value.all { !it.acknowledged && !it.notified })

        original.acknowledge(acknowledgedId)

        val posted = mutableListOf<UUID>()
        val reopened = center { event ->
            posted += event.id
            true
        }
        val acknowledged = reopened.events.value.single { it.id == acknowledgedId }
        val unread = reopened.events.value.single { it.id == unreadId }
        assertTrue(acknowledged.acknowledged)
        assertTrue(acknowledged.requiresNotification)
        assertFalse(acknowledged.notified)
        assertEquals(acknowledged.copy(id = unreadId, acknowledged = false), unread)

        // Проверяем подтверждённое событие до контрольной публикации, пока подавление дублей неприменимо.
        reopened.notifyOnce(acknowledgedId)
        assertTrue(posted.isEmpty())
        reopened.notifyOnce(unreadId)
        assertEquals(listOf(unreadId), posted)
    }

    private fun center(notify: (DiagnosticEvent) -> Boolean) = DiagnosticCenter(
        DiagnosticJournal(folder.root, clock = { 1_000L }, monotonicMillis = { 100L }),
        "0.1.0",
        36,
        "16",
        notify = notify,
    )
}
