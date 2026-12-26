package org.adaptivedpi.android.vpn

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticCode
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class VpnRevokedRestartTest {
    @Test fun noOfferWhileRevokedCleanupIsHeld() = runBlocking {
        val lifecycle = VpnLifecycle()
        start(lifecycle, "a")
        val releaseEntered = CompletableDeferred<Unit>()
        val release = CompletableDeferred<Unit>()
        val complete = CompletableDeferred<String?>()
        val shutdown = VpnShutdown(
            scope = this,
            delayMillis = 3000,
            clock = { 0L },
            release = {
                releaseEntered.complete(Unit)
                release.await()
            },
            onDelay = {},
            onComplete = { complete.complete(lifecycle.serviceEnded("a", VpnEvent.SystemConsentRevoked, released = it.isSuccess)) },
        )
        lifecycle.update("a", VpnEvent.StopRequested)
        shutdown.start()
        try {
            withTimeout(3000) { releaseEntered.await() }
            assertFalse(complete.isCompleted)
            assertEquals(VpnState.Stopping, lifecycle.state.value)
            assertFalse(lifecycle.consumeRevokedRestart("a"))
        } finally {
            release.complete(Unit)
        }
        val ticket = checkNotNull(withTimeout(3000) { complete.await() })
        assertEquals(VpnState.ConsentRevoked, lifecycle.state.value)
        assertTrue(lifecycle.consumeRevokedRestart(ticket))
        assertFalse(lifecycle.consumeRevokedRestart(ticket))
        assertFalse(lifecycle.consumeRevokedRestart("a"))
        assertNull(lifecycle.serviceEnded("a", VpnEvent.SystemConsentRevoked))
    }

    @Test fun wrongGenerationCannotPublishOrConsumeAnOffer() {
        val lifecycle = VpnLifecycle()
        start(lifecycle, "a")
        lifecycle.update("a", VpnEvent.StopRequested)
        assertNull(lifecycle.serviceEnded("b", VpnEvent.SystemConsentRevoked))
        assertFalse(lifecycle.consumeRevokedRestart("a"))
        val ticket = checkNotNull(lifecycle.serviceEnded("a", VpnEvent.SystemConsentRevoked))
        assertFalse(lifecycle.consumeRevokedRestart("a"))
        assertFalse(lifecycle.consumeRevokedRestart("b"))
        assertTrue(lifecycle.consumeRevokedRestart(ticket))
    }

    @Test fun newConsentInvalidatesPreviousOfferEvenAfterTheNextOrdinaryStop() {
        val lifecycle = VpnLifecycle()
        start(lifecycle, "a")
        val ticket = checkNotNull(lifecycle.serviceEnded("a", VpnEvent.SystemConsentRevoked))
        start(lifecycle, "b")
        assertFalse(lifecycle.consumeRevokedRestart(ticket))
        lifecycle.stop("b")
        assertNull(lifecycle.serviceEnded("b", VpnEvent.ServiceDestroyed))
        assertEquals(VpnState.Idle, lifecycle.state.value)
        assertFalse(lifecycle.consumeRevokedRestart(ticket))
        assertFalse(lifecycle.consumeRevokedRestart("b"))
        start(lifecycle, "c")
        val nextTicket = checkNotNull(lifecycle.serviceEnded("c", VpnEvent.SystemConsentRevoked))
        assertFalse(lifecycle.consumeRevokedRestart(ticket))
        assertTrue(lifecycle.consumeRevokedRestart(nextTicket))
    }

    @Test fun failedCleanupDoesNotIssueAnOffer() {
        val lifecycle = VpnLifecycle()
        start(lifecycle, "a")
        lifecycle.update("a", VpnEvent.StopRequested)
        assertNull(lifecycle.serviceEnded("a", VpnEvent.SystemConsentRevoked, released = false))
        assertTrue(lifecycle.resourcesBlocked.value)
        assertFalse(lifecycle.consumeRevokedRestart("a"))
    }

    @Test fun failedTerminalAndManualStopDoNotIssueAnOffer() {
        val lifecycle = VpnLifecycle()
        start(lifecycle, "a")
        assertNull(lifecycle.serviceEnded("a", VpnEvent.SystemConsentRevoked, DiagnosticCode.VpnCleanupFailed))
        assertFalse(lifecycle.consumeRevokedRestart("a"))
        start(lifecycle, "b")
        lifecycle.stop("b")
        // Поздний onRevoke не заменяет уже выбранный terminal штатного Stop.
        assertNull(lifecycle.serviceEnded("b", VpnEvent.ServiceDestroyed))
        assertFalse(lifecycle.consumeRevokedRestart("b"))
    }

    @Test fun offerDoesNotSurviveProcessRestart() {
        val old = VpnLifecycle()
        start(old, "a")
        val ticket = checkNotNull(old.serviceEnded("a", VpnEvent.SystemConsentRevoked))
        assertFalse(VpnLifecycle().consumeRevokedRestart(ticket))
        assertFalse(old.consumeRevokedRestart(""))
        assertTrue(old.consumeRevokedRestart(ticket))
    }

    private fun start(lifecycle: VpnLifecycle, id: String) {
        assertTrue(lifecycle.beginConsent(id))
        lifecycle.update(id, VpnEvent.StartRequested)
        assertTrue(lifecycle.attachService(id) {})
        lifecycle.update(id, VpnEvent.ServiceStarted)
    }
}
