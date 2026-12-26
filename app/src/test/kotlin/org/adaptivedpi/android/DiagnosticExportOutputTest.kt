package org.adaptivedpi.android

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.withContext
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class DiagnosticExportOutputTest {
    private val output = DiagnosticExportOutput()
    private val activity = Job()
    private val scope = CoroutineScope(activity + Dispatchers.Unconfined)

    @Test
    fun safAndChooserExcludeEachOtherBeforeStartAndUntilHandoff() {
        val handoff = CompletableDeferred<Unit>()
        assertFalse(output.isAvailable(safBusy = true))
        assertFalse(output.launchChooser(scope, safBusy = true) { error("SAF занят") })

        var entered = false
        assertTrue(output.launchChooser(scope, safBusy = false) {
            entered = true
            // Unconfined выполняет этот вызов внутри start(), до возврата принятия.
            assertFalse(output.isAvailable(safBusy = false))
            assertFalse(output.launchChooser(scope, safBusy = false) { error("Chooser занят") })
            handoff.await()
        })
        assertTrue(entered)
        assertFalse(output.isAvailable(safBusy = false))
        handoff.complete(Unit)
        assertTrue(output.isAvailable(safBusy = false))
    }

    @Test
    fun cancellationKeepsBothOutputsBlockedUntilCleanupCompletes() {
        val handoff = CompletableDeferred<Unit>()
        val cleanup = CompletableDeferred<Unit>()
        var cleaning = false
        assertTrue(output.launchChooser(scope, safBusy = false) {
            try {
                handoff.await()
            } finally {
                withContext(NonCancellable) {
                    cleaning = true
                    cleanup.await()
                }
            }
        })
        activity.cancel()
        assertTrue(cleaning)
        assertFalse(output.isAvailable(safBusy = false))
        assertFalse(output.launchChooser(scope, safBusy = false) { error("Очистка ещё идёт") })
        cleanup.complete(Unit)
        assertTrue(output.isAvailable(safBusy = false))
    }

    @Test
    fun cancelledOwnerRejectsWithoutLeavingReservation() {
        activity.cancel()
        var entered = false
        assertFalse(output.launchChooser(scope, safBusy = false) { entered = true })
        assertFalse(entered)
        assertTrue(output.isAvailable(safBusy = false))
    }
}
