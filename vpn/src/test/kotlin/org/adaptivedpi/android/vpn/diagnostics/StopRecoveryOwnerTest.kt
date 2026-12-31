package org.adaptivedpi.android.vpn.diagnostics

import java.io.File
import java.util.UUID
import org.adaptivedpi.android.vpn.VpnEvent
import org.adaptivedpi.android.vpn.VpnLifecycle
import org.adaptivedpi.android.vpn.VpnState
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class StopRecoveryOwnerTest {
    @get:Rule val folder = TemporaryFolder()

    @Test
    fun lateCleanupErrorKeepsItsOwnerAndDoesNotMaskTheNextCompletedStop() {
        val root = folder.root
        val idA = UUID(0, 1)
        val idB = UUID(0, 2)
        val store = VpnEventStore.inAppDirectory(root)
        val journal = DiagnosticJournal(File(root, "diagnostics"), clock = { 1000L })
        fun center() = DiagnosticCenter(journal, "fixture", 36, null, completedStop = store::hasCompletedStop) {
            true
        }

        val entriesA = mutableListOf<VpnJournalEvent>()
        val processA = VpnLifecycle { entriesA.add(it) }
        beginThroughStop(processA, idA)
        val cleanup = VpnCleanupDetails(
            idA, 10, true, true, null, null, 0, 0,
            listOf(CleanupIssue(CleanupStep.NetworkCallback, ExceptionKind.IOException)),
        )
        check(cleanup.incomplete)
        val beforeExit = center()
        beforeExit.markActive(VpnSnapshot(VpnState.TransportStarting), idA)
        val markerA = checkNotNull(journal.readActive())
        processA.serviceEnded(
            idA.toString(), VpnEvent.CleanupFailed, DiagnosticCode.VpnCleanupFailed,
            released = !cleanup.incomplete,
        )
        check(processA.resourcesBlocked.value && !processA.beginConsent(idB.toString()))
        val stopError = entriesA.single { it.type == VpnEventType.StopError }
        check(stopError.sessionId == idA && stopError.code == DiagnosticCode.VpnCleanupFailed)
        check(entriesA.none { it.type == VpnEventType.Stopped })
        store.write(entriesA.asReversed())
        check(!store.hasCompletedStop(markerA))
        val afterA = center()
        check(afterA.recovered.single().let { (event, owner) ->
            event.id == idA && owner == idA && event.code == DiagnosticCode.VpnInterrupted
        })

        // Снимок задаёт порядок строк после смены процесса. Очередь старого процесса не запускается.
        val entriesB = mutableListOf<VpnJournalEvent>()
        val processB = VpnLifecycle { entriesB.add(it) }
        beginThroughStop(processB, idB)
        afterA.markActive(VpnSnapshot(VpnState.TransportStarting), idB)
        val markerB = checkNotNull(journal.readActive())
        processB.serviceEnded(idB.toString(), VpnEvent.ServiceDestroyed)
        check(entriesB.single { it.type == VpnEventType.Stopped }.sessionId == idB)
        val snapshot = listOf(stopError) + entriesB.asReversed() + entriesA.asReversed().filter { it.id != stopError.id }
        store.write(snapshot)
        check(store.read() == snapshot)
        check(!store.hasCompletedStop(markerA) && store.hasCompletedStop(markerB))
        val storedDiagnostic = afterA.record(DiagnosticCode.VpnCleanupFailed, VpnSnapshot(VpnState.Failed), cleanup = cleanup)
        check(storedDiagnostic.cleanup?.session == idA && storedDiagnostic.id != idB)
        val afterB = center()
        check(afterB.recovered.isEmpty() && journal.readActive() == null)
        check(afterB.events.value.none { it.id == idB || it.cleanup?.session == idB })
        check(afterB.events.value.single { it.id == storedDiagnostic.id }.cleanup?.session == idA)
        check(store.read() == snapshot)
    }

    private fun beginThroughStop(lifecycle: VpnLifecycle, id: UUID) {
        val owner = id.toString()
        check(lifecycle.beginConsent(owner))
        lifecycle.update(owner, VpnEvent.StartRequested)
        check(lifecycle.attachService(owner) {})
        lifecycle.update(owner, VpnEvent.TransportTunCreated)
        lifecycle.stop()
        check(lifecycle.state.value == VpnState.Stopping)
    }
}
