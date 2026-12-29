package org.adaptivedpi.android.vpn

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import org.adaptivedpi.android.engine.TransportCategory
import org.adaptivedpi.android.engine.TransportCode
import org.adaptivedpi.android.engine.TransportFailure
import org.adaptivedpi.android.engine.TransportOperation
import org.adaptivedpi.android.engine.TransportProtocol
import org.adaptivedpi.android.engine.TransportSite
import org.adaptivedpi.android.engine.TransportSubsystem
import org.adaptivedpi.android.vpn.diagnostics.TransportJournal
import org.adaptivedpi.android.vpn.diagnostics.TransportSessionDiagnostics
import org.junit.Assert.*
import org.junit.Test
import java.util.UUID

class VpnBaselineFailureAccountingTest {
    private val id = UUID(0, 1)
    private val timeout = TransportFailure(
        TransportSite(TransportSubsystem.UDP, TransportOperation.RECEIVE, TransportProtocol.UDP),
        TransportCategory.TIMEOUT, TransportCode.TIMEOUT,
    )

    @Test
    fun observedBaselineCountsExactBatchesAndFreezesBeforeLaterEvents() {
        val session = TransportSessionDiagnostics(id, journal())
        session.record(VpnState.EngineRunning, timeout)
        session.recordBatch(VpnState.EngineRunning, timeout, 10, 11, 2)
        session.record(VpnState.EngineRunning, timeout.copy(category = TransportCategory.PROTECTION))
        session.record(VpnState.EngineRunning, TransportFailure(
            TransportSite(TransportSubsystem.HEV, TransportOperation.RUN), TransportCategory.UNKNOWN,
        ))
        val baseline = session.baselineFailures()
        session.record(VpnState.Stopping, timeout)
        assertEquals(5L, baseline.recordedErrors)
        assertEquals(5L, baseline.rows.sumOf { it.events })
        assertEquals(listOf(3L, 1L, 1L), baseline.rows.map { it.events })
        assertEquals(TransportProtocol.NONE.name, baseline.rows.last().protocol)
        assertEquals(TransportCategory.UNKNOWN.name, baseline.rows.last().category)
        assertNull(baseline.rows.last().errno)
        assertEquals(VpnBaselineFailureStatus.ACCOUNTED, baseline.status)
    }

    @Test
    fun nativePartialAndBoundedLocalLossDoNotDoubleCount() {
        val session = TransportSessionDiagnostics(id, journal())
        repeat(65) { session.record(VpnState.EngineRunning, timeout.copy(errno = it + 1)) }
        session.recordDropped(TransportCategory.TUN_IO, 12, 4)
        val baseline = session.baselineFailures()
        assertEquals(VpnBaselineFailureStatus.PARTIAL, baseline.status)
        assertEquals(69L, baseline.recordedErrors)
        assertEquals(68L, baseline.rows.sumOf { it.events })
        assertEquals(4L, baseline.knownNativeDetailLoss)
        assertEquals(1L, baseline.localDetailLoss)
        assertNull(baseline.rows.last().operation)
        assertEquals(TransportCategory.TUN_IO.name, baseline.rows.last().category)
    }

    @Test
    fun counterOverflowAndMissingSourceRemainExplicit() {
        val session = TransportSessionDiagnostics(id, journal())
        session.recordBatch(VpnState.EngineRunning, timeout, 1, 2, Long.MAX_VALUE)
        assertEquals(Long.MAX_VALUE, session.baselineFailures().recordedErrors)
        session.recordDropped(TransportCategory.TIMEOUT, 3, 1)
        val overflow = session.baselineFailures()
        assertEquals(VpnBaselineFailureStatus.OVERFLOW, overflow.status)
        assertTrue(overflow.rows.isEmpty())
        assertNull(overflow.recordedErrors)
        val noSource = TransportSessionDiagnostics(id, null)
        noSource.record(VpnState.EngineRunning, timeout)
        assertEquals(VpnBaselineFailureStatus.UNAVAILABLE, noSource.baselineFailures().status)
        assertEquals(1L, noSource.baselineFailures().recordedErrors)
    }

    @Test
    fun generationChangeBeforeOrAfterCaptureSuppressesRowsInSameSession() {
        val journal = journal()
        val session = TransportSessionDiagnostics(id, journal)
        session.record(VpnState.EngineRunning, timeout)
        val before = session.baselineFailures()
        journal.flowGeneration.advance()
        session.invalidateBaseline(journal.version)
        session.record(VpnState.EngineRunning, timeout)
        val cleared = session.baselineFailures()
        assertEquals(VpnBaselineFailureStatus.CLEARED, cleared.status)
        assertTrue(cleared.rows.isEmpty())
        assertEquals(2L, cleared.recordedErrors)
        assertEquals(1L, before.rows.single().events)
        val next = TransportSessionDiagnostics(UUID(0, 2), journal)
        assertEquals(VpnBaselineFailureStatus.ACCOUNTED, next.baselineFailures().status)
    }

    @Test
    fun stopOrReplacedUuidRejectsPendingBaseline() {
        val request = VpnController.PollRequest(id, 4, includeBaselineFailures = true)
        val snapshot = TransportSnapshot(true, 3, 0, 0, 0, 0, 0, sessionId = id)
        val sample = VpnSessionPoll(snapshot, 1, 2, 5, null)
        assertTrue(request.accepts(sample, id, VpnState.EngineRunning))
        assertFalse(request.accepts(sample, id, VpnState.Stopping))
        assertFalse(request.accepts(sample, UUID(0, 2), VpnState.EngineRunning))
        val mismatched = TransportSessionDiagnostics(UUID(0, 2), journal()).baselineFailures()
        assertFalse(request.accepts(sample.copy(baselineFailures = mismatched), id, VpnState.EngineRunning))
    }

    private fun journal() = TransportJournal(scope = CoroutineScope(Job().apply { cancel() })) {
        error("Дисковое хранилище не используется")
    }
}
