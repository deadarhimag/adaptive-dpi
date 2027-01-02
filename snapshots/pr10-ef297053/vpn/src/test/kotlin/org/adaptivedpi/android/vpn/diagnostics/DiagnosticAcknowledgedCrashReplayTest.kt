package org.adaptivedpi.android.vpn.diagnostics

import org.adaptivedpi.android.vpn.VpnTestEvidence
import org.adaptivedpi.android.vpn.VpnState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.util.UUID

class DiagnosticAcknowledgedCrashReplayTest {
    @get:Rule(order = Int.MIN_VALUE)
    internal val evidence = VpnTestEvidence()

    @get:Rule val folder = TemporaryFolder()

    @Test
    fun reopeningWithAnOldCrashSlotPreservesAcknowledgementAndDoesNotRecoverItAgain() {
        val running = VpnSnapshot(VpnState.TestSessionRunning)
        val oldId = UUID(0, 1)
        center().captureCrash(running, IllegalStateException(), oldId)
        val firstOpen = center()
        val oldCrash = firstOpen.recovered.single().first
        assertEquals(oldId, oldCrash.id)
        assertEquals(DiagnosticCode.AppCrash, oldCrash.code)
        assertTrue(oldCrash.requiresNotification)
        assertFalse(oldCrash.acknowledged)
        firstOpen.acknowledge(oldId)

        // Повторно подаём прежний непрочитанный слот рядом с уже подтверждённой записью.
        journal().writeCrash(oldCrash)
        assertEquals(oldCrash, journal().readCrash())

        val reopened = center()
        assertEquals(oldCrash.copy(acknowledged = true), reopened.events.value.single())
        assertTrue(reopened.recovered.isEmpty())
        assertNull(journal().readCrash())

        // Новый экземпляр по-прежнему восстанавливает слот с другим идентификатором.
        val newId = UUID(0, 2)
        reopened.captureCrash(running, IllegalStateException(), newId)
        val withNewCrash = center()
        assertEquals(newId, withNewCrash.recovered.single().first.id)
        assertTrue(withNewCrash.events.value.single { it.id == oldId }.acknowledged)
        assertFalse(withNewCrash.events.value.single { it.id == newId }.acknowledged)
    }

    private fun journal() = DiagnosticJournal(folder.root, clock = { 1_000L }, monotonicMillis = { 100L })

    private fun center() = DiagnosticCenter(journal(), "0.1.0", 36, "16", notify = { false })
}
