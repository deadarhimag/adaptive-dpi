package org.adaptivedpi.android.vpn.diagnostics

import org.adaptivedpi.android.vpn.VpnState
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.time.Instant
import java.time.ZoneOffset
import java.util.UUID

class StopRecoveryTest {
    @get:Rule val folder = TemporaryFolder()

    @Test fun confirmedStopSuppressesTheStaleMarkerOnLaterRestores() {
        val fixture = Fixture(folder.root)
        fixture.store.write(fixture.completed())
        fixture.assertRecovery(null)
        fixture.store.write(emptyList())
        fixture.assertRecovery(null)
    }

    @Test fun confirmedNotificationStopAlsoSuppressesTheMarker() {
        val fixture = Fixture(folder.root)
        fixture.store.write(fixture.completed(request = VpnEventType.StopFromNotification))
        fixture.assertRecovery(null)
    }

    @Test fun lateRevocationConflictsWithAnOtherwiseCompletedStopOnlyForItsOwnSession() {
        val fixture = Fixture(folder.root)
        val (terminal, request) = fixture.completed()
        // При позднем отзыве остаётся отдельная запись, а выбранное завершение Stop сохраняется.
        val revoked = VpnJournalEvent.create(
            VpnEventType.SystemRevoked, fixture.session, state = VpnState.Stopping,
            time = request.time.plusNanos(1_000_000),
        )
        fun restoreWith(event: VpnJournalEvent, expected: DiagnosticCode?) {
            val history = listOf(terminal, event, request)
            fixture.store.write(history)
            assertEquals(history, fixture.store.read())
            fixture.assertRecovery(expected)
        }

        restoreWith(revoked, DiagnosticCode.VpnInterrupted)
        fixture.resetDiagnosticJournal()
        restoreWith(revoked.copy(sessionId = UUID(0, 2)), null)
    }

    @Test fun aStopFromAnotherGenerationDoesNotSuppressInterruption() {
        val fixture = Fixture(folder.root)
        fixture.store.write(fixture.completed(id = UUID(0, 2)))
        fixture.assertRecovery(DiagnosticCode.VpnInterrupted)
    }

    @Test fun absenceOfStopEvidenceDoesNotSuppressInterruption() {
        Fixture(folder.root).assertRecovery(DiagnosticCode.VpnInterrupted)
    }

    @Test fun unsuccessfulOrAmbiguousTerminalDoesNotSuppressInterruption() {
        val fixture = Fixture(folder.root)
        val evidence = fixture.completed()
        val terminal = evidence.first()
        val request = evidence.last()
        val failures = listOf(
            listOf(terminal),
            listOf(request),
            listOf(terminal.copy(state = null), request),
            listOf(terminal.copy(code = DiagnosticCode.VpnCleanupFailed), request),
            listOf(terminal.copy(type = VpnEventType.SystemRevoked), request),
            listOf(terminal.copy(id = UUID(0, 3), type = VpnEventType.StopError), terminal, request),
            listOf(terminal, request, request.copy(id = UUID(0, 4), type = VpnEventType.TransportNetworkLost,
                time = request.time.minusNanos(1_000_000))),
            listOf(terminal, request, request.copy(id = UUID(0, 5), type = VpnEventType.TransportNetworkChanged,
                time = request.time.minusNanos(1_000_000))),
            listOf(request, terminal),
            listOf(terminal, request.copy(time = request.time.minusSeconds(1))),
        )
        for (events in failures) {
            fixture.store.write(events)
            fixture.assertRecovery(DiagnosticCode.VpnInterrupted)
            fixture.resetDiagnosticJournal()
        }
    }

    @Test fun partialAuditDoesNotSuppressInterruption() {
        val fixture = Fixture(folder.root)
        fixture.store.write(fixture.completed(), unreadable = 1)
        fixture.assertRecovery(DiagnosticCode.VpnInterrupted)
    }

    @Test fun unreadableAuditDoesNotSuppressInterruption() {
        val fixture = Fixture(folder.root)
        val path = File(folder.root, "vpn-events/journal")
        check(path.mkdirs())
        fixture.assertRecovery(DiagnosticCode.VpnInterrupted)
    }

    @Test fun confirmedStopDoesNotSuppressARealCrash() {
        val fixture = Fixture(folder.root)
        fixture.store.write(fixture.completed())
        fixture.center().apply {
            markActive(VpnSnapshot(VpnState.EngineRunning), fixture.session)
            captureCrash(VpnSnapshot(VpnState.EngineRunning), IllegalStateException(), fixture.session)
        }
        fixture.assertRecovery(DiagnosticCode.AppCrash)
    }

    private class Fixture(private val root: File) {
        val session = UUID(0, 1)
        val store = VpnEventStore.inAppDirectory(root)
        private var index = 0
        private var now = 1000L
        private val callbacks = mutableListOf<DiagnosticEvent>()

        init { seedMarker() }

        fun completed(id: UUID = session, request: VpnEventType = VpnEventType.StopFromApp) = listOf(
            event(VpnEventType.Stopped, id, VpnState.Idle, 1200),
            event(request, id, VpnState.Stopping, 1100),
        )

        fun center() = DiagnosticCenter(
            DiagnosticJournal(File(root, "diagnostics-$index"), clock = { now }, monotonicMillis = { now }, bootCount = 1),
            "0.1.0", 37, "17", completedStop = store::hasCompletedStop,
        ) { callbacks.add(it) }

        fun assertRecovery(expected: DiagnosticCode?) {
            now = 1300
            callbacks.clear()
            val recovered = center()
            recovered.recovered.forEach { (event, _) -> recovered.notifyOnce(event.id) }
            assertEquals(listOfNotNull(expected), recovered.recovered.map { it.first.code })
            assertEquals(if (expected == null) emptyList() else listOf(session), recovered.recovered.map { it.second })
            assertEquals(listOfNotNull(expected), callbacks.map { it.code })
            callbacks.forEach { assertEquals(session, it.id) }
        }

        fun resetDiagnosticJournal() {
            index++
            seedMarker()
        }

        private fun seedMarker() {
            now = 1000
            center().markActive(VpnSnapshot(VpnState.EngineRunning), session)
        }

        private fun event(type: VpnEventType, id: UUID, state: VpnState, millis: Long) =
            VpnJournalEvent.create(type, id, state = state, time = Instant.ofEpochMilli(millis).atOffset(ZoneOffset.UTC))
    }
}
