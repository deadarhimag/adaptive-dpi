package org.adaptivedpi.android

import org.adaptivedpi.android.vpn.TransportSnapshot
import org.adaptivedpi.android.vpn.VpnDiagnosticCoverage
import org.adaptivedpi.android.vpn.VpnSessionPoll
import org.adaptivedpi.android.vpn.VpnSessionTerminal
import org.adaptivedpi.android.vpn.VpnState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.UUID

class VpnSessionExportReportTest {
    private val session = UUID.fromString("00000000-0000-0000-0000-000000000001")
    private val other = UUID.fromString("00000000-0000-0000-0000-000000000002")
    private val baseline = TransportSnapshot(true, 3, 0, 0, 0, 0, 0, sessionId = session)
    private val after = baseline.copy(
        tunSentPackets = 11, tunReceivedPackets = 8, sentBytes = 5, receivedBytes = 5, openedTcp = 1, closedTcp = 1,
    )
    private val coverage = VpnDiagnosticCoverage(true, 0, 0, 0, 0)
    private val end = VpnSessionTerminal(
        session, VpnState.Idle, 1_000_000, 2_000_000, true, after.copy(running = false, finalized = true),
        true, true, true, null, false, coverage,
    )

    @Test
    fun twoSessionsDoNotMixAndAfterEchoPrecedesShutdown() {
        var report = VpnSessionExportReport(session)
            .withCapture(SessionCapturePoint.Baseline, session, 40, poll(baseline, 50), true)
            .withTerminal(end.copy(sessionId = other))
        assertEquals(null, report.terminal)
        report = report.withCapture(
            SessionCapturePoint.AfterEcho, session, 60, poll(after.copy(sessionId = other), 70), true,
        )
        assertEquals(SessionCaptureGap.SESSION_CHANGED, report.afterEcho?.gap)
        report = report.withCapture(SessionCapturePoint.AfterEcho, session, 60, poll(after, 70), true)
            .withTerminal(end)
        val fields = fields(report)
        assertEquals(session.toString(), fields["sessionId"])
        assertEquals("none", fields["stageGaps"])
        assertEquals("3", fields["baseline.tunPacketsSent"])
        assertEquals("0", fields["baseline.tunPacketsReceived"])
        assertEquals("11", fields["afterEcho.tunPacketsSent"])
        assertEquals("8", fields["afterEcho.tunPacketsReceived"])
        assertEquals("5", fields["afterEcho.payloadBytesSent"])
        assertEquals("5", fields["afterEcho.payloadBytesReceived"])
        assertEquals("1", fields["afterEcho.tcpOpened"])
        assertEquals("1", fields["afterEcho.tcpClosed"])
        assertEquals("0", fields["afterEcho.udpOpened"])
        assertEquals("0", fields["afterEcho.udpClosed"])
        assertEquals("0", fields["afterEcho.active"])
        assertEquals("0", fields["afterEcho.recordedErrors"])
        assertEquals("Idle", fields["terminal.state"])
        assertEquals("true", fields["terminal.finalized"])
        assertEquals("false", fields["terminal.running"])
        assertEquals("0", fields["terminal.active"])
        assertEquals("true", fields["terminal.openCloseBalanced"])
        assertTrue(fields.getValue("afterEcho.sampleStartedElapsedNanos").toLong() < checkNotNull(end.shutdownStartedAtNanos))
        assertFalse(report.text().contains(other.toString()))
    }

    @Test
    fun absentReadinessStalePollAndStoppedSnapshotRemainExplicitGaps() {
        val missing = VpnSessionExportReport(session)
        assertEquals("BASELINE,AFTER_ECHO,TERMINAL", fields(missing)["stageGaps"])
        assertEquals("unknown", fields(missing)["terminal.tunClosed"])
        val notReady = missing.withCapture(SessionCapturePoint.Baseline, session, 40, null, false)
        assertEquals("NOT_READY", fields(notReady)["baseline.status"])
        val stale = notReady.withCapture(SessionCapturePoint.Baseline, session, 50, poll(baseline, 50), true)
        assertEquals("NO_FRESH_SAMPLE", fields(stale)["baseline.status"])
        val stopped = stale.withCapture(SessionCapturePoint.AfterEcho, session, 60, poll(after.copy(running = false), 70), true)
        assertEquals("NO_FRESH_SAMPLE", fields(stopped)["afterEcho.status"])
        assertEquals("unknown", fields(stopped)["afterEcho.payloadBytesSent"])
    }

    @Test
    fun orderAndTerminalUncertaintyArePreserved() {
        val report = VpnSessionExportReport(session)
            .withCapture(SessionCapturePoint.Baseline, session, 40, poll(baseline, 50), true)
            .withCapture(SessionCapturePoint.AfterEcho, session, 45, poll(after, 70), true)
            .withTerminal(end.copy(tunClosed = null, snapshot = null, cleanupIssue = true, coverage = null))
        assertEquals("OUT_OF_ORDER", fields(report)["afterEcho.status"])
        assertEquals("AFTER_ECHO,TERMINAL_NOT_CONFIRMED", fields(report)["stageGaps"])
        assertEquals("unknown", fields(report)["terminal.tunClosed"])
        assertEquals("unknown", fields(report)["terminal.openCloseBalanced"])
        assertEquals("unknown", fields(report)["terminal.knownDrops.storage"])
    }

    @Test
    fun longValuesAndPerSourceDropsSurviveWithoutCoercion() {
        val sample = poll(after.copy(sentBytes = Long.MAX_VALUE, receivedBytes = 9_007_199_254_740_993L), 70)
            .copy(coverage = VpnDiagnosticCoverage(false, 2, 1, 3, 4))
        val report = VpnSessionExportReport(session).withCapture(SessionCapturePoint.AfterEcho, session, 60, sample, true)
        val fields = fields(report)
        assertEquals("9223372036854775807", fields["afterEcho.payloadBytesSent"])
        assertEquals("9007199254740993", fields["afterEcho.payloadBytesReceived"])
        assertEquals("false", fields["afterEcho.dropCountsSinceSessionStart"])
        assertEquals("2", fields["afterEcho.knownDrops.native"])
        assertEquals("1", fields["afterEcho.knownDrops.busy"])
        assertEquals("3", fields["afterEcho.knownDrops.limit"])
        assertEquals("4", fields["afterEcho.knownDrops.storage"])
        assertEquals("unknown", fields["baseline.knownDrops.native"])
    }

    @Test
    fun terminalWithoutNativeFinalReadDoesNotExportFallbackPacketCounters() {
        val fallback = end.copy(nativeFinalRead = false, snapshot = after.copy(running = false, finalized = false))
        val fields = fields(VpnSessionExportReport(session).withTerminal(fallback))
        assertEquals("false", fields["terminal.nativeFinalRead"])
        assertEquals("false", fields["terminal.finalized"])
        assertEquals("1", fields["terminal.tcpClosed"])
        assertFalse("terminal.tunPacketsSent" in fields)
        assertTrue(fields.getValue("stageGaps").contains("TERMINAL_NOT_CONFIRMED"))
    }

    @Test
    fun cleanTerminalNeedsAnAcceptedUserStop() {
        val report = VpnSessionExportReport(session)
            .withCapture(SessionCapturePoint.Baseline, session, 40, poll(baseline, 50), true)
            .withCapture(SessionCapturePoint.AfterEcho, session, 60, poll(after, 70), true)
        val user = fields(report.withTerminal(end))
        val automatic = fields(report.withTerminal(end.copy(userStopAccepted = false)))
        assertEquals("none", user["stageGaps"])
        assertEquals("true", user["terminal.userStopAccepted"])
        assertEquals("USER_STOP_NOT_CONFIRMED", automatic["stageGaps"])
        assertEquals("false", automatic["terminal.userStopAccepted"])
        assertEquals("unknown", fields(report)["terminal.userStopAccepted"])
        assertEquals(user - setOf("stageGaps", "terminal.userStopAccepted"),
            automatic - setOf("stageGaps", "terminal.userStopAccepted"))
    }

    private fun poll(snapshot: TransportSnapshot, sampledAt: Long) = VpnSessionPoll(snapshot, 10, 20, sampledAt, coverage)

    private fun fields(report: VpnSessionExportReport) =
        report.text().lineSequence().drop(1).filter { it.isNotEmpty() }
            .associate { it.substringBefore('=') to it.substringAfter('=') }
}
