package org.adaptivedpi.android

import org.adaptivedpi.android.vpn.TransportSnapshot
import org.adaptivedpi.android.vpn.VpnDiagnosticCoverage
import org.adaptivedpi.android.vpn.VpnSessionPoll
import org.adaptivedpi.android.vpn.VpnSessionTerminal
import org.adaptivedpi.android.vpn.VpnState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.adaptivedpi.android.testing.JvmMethodJournal
import org.junit.Rule
import org.junit.Test
import java.util.UUID

class VpnSessionExportReportTest {
    @get:Rule(order = Int.MIN_VALUE) val methodJournal = JvmMethodJournal.forApp()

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
        methodJournal.verify("export-no-terminal-before-stop") {
            assertEquals(null, report.terminal)
        }
        report = report.withCapture(
            SessionCapturePoint.AfterEcho, session, 60, poll(after.copy(sessionId = other), 70), true,
        )
        methodJournal.verify("export-after-echo-session-changed") {
            assertEquals(SessionCaptureGap.SESSION_CHANGED, report.afterEcho?.gap)
        }
        report = report.withCapture(SessionCapturePoint.AfterEcho, session, 60, poll(after, 70), true)
            .withTerminal(end)
        val fields = fields(report)
        methodJournal.verify("export-report-session-id") {
            assertEquals("report field sessionId", session.toString(), fields["sessionId"])
        }
        methodJournal.verify("export-report-stage-gaps") {
            assertEquals("report field stageGaps", "none", fields["stageGaps"])
        }
        methodJournal.verify("export-report-baseline-tun-packets-sent") {
            assertEquals("report field baseline.tunPacketsSent", "3", fields["baseline.tunPacketsSent"])
        }
        methodJournal.verify("export-report-baseline-tun-packets-received") {
            assertEquals("report field baseline.tunPacketsReceived", "0", fields["baseline.tunPacketsReceived"])
        }
        methodJournal.verify("export-report-after-echo-tun-packets-sent") {
            assertEquals("report field afterEcho.tunPacketsSent", "11", fields["afterEcho.tunPacketsSent"])
        }
        methodJournal.verify("export-report-after-echo-tun-packets-received") {
            assertEquals("report field afterEcho.tunPacketsReceived", "8", fields["afterEcho.tunPacketsReceived"])
        }
        methodJournal.verify("export-report-after-echo-payload-bytes-sent") {
            assertEquals("report field afterEcho.payloadBytesSent", "5", fields["afterEcho.payloadBytesSent"])
        }
        methodJournal.verify("export-report-after-echo-payload-bytes-received") {
            assertEquals("report field afterEcho.payloadBytesReceived", "5", fields["afterEcho.payloadBytesReceived"])
        }
        methodJournal.verify("export-report-after-echo-tcp-opened") {
            assertEquals("report field afterEcho.tcpOpened", "1", fields["afterEcho.tcpOpened"])
        }
        methodJournal.verify("export-report-after-echo-tcp-closed") {
            assertEquals("report field afterEcho.tcpClosed", "1", fields["afterEcho.tcpClosed"])
        }
        methodJournal.verify("export-report-after-echo-udp-opened") {
            assertEquals("report field afterEcho.udpOpened", "0", fields["afterEcho.udpOpened"])
        }
        methodJournal.verify("export-report-after-echo-udp-closed") {
            assertEquals("report field afterEcho.udpClosed", "0", fields["afterEcho.udpClosed"])
        }
        methodJournal.verify("export-report-after-echo-active") {
            assertEquals("report field afterEcho.active", "0", fields["afterEcho.active"])
        }
        methodJournal.verify("export-report-after-echo-recorded-errors") {
            assertEquals("report field afterEcho.recordedErrors", "0", fields["afterEcho.recordedErrors"])
        }
        methodJournal.verify("export-report-terminal-state") {
            assertEquals("report field terminal.state", "Idle", fields["terminal.state"])
        }
        methodJournal.verify("export-report-terminal-finalized") {
            assertEquals("report field terminal.finalized", "true", fields["terminal.finalized"])
        }
        methodJournal.verify("export-report-terminal-running") {
            assertEquals("report field terminal.running", "false", fields["terminal.running"])
        }
        methodJournal.verify("export-report-terminal-active") {
            assertEquals("report field terminal.active", "0", fields["terminal.active"])
        }
        methodJournal.verify("export-report-terminal-open-close-balanced") {
            assertEquals("report field terminal.openCloseBalanced", "true", fields["terminal.openCloseBalanced"])
        }
        val sampleStarted = fields.getValue("afterEcho.sampleStartedElapsedNanos").toLong()
        val shutdownStarted = checkNotNull(end.shutdownStartedAtNanos) { "shutdown start was not recorded" }
        methodJournal.verify("export-before-shutdown") {
            assertTrue("afterEcho must precede shutdown: sampleStarted=$sampleStarted shutdownStarted=$shutdownStarted",
                sampleStarted < shutdownStarted)
        }
        methodJournal.verify("export-other-session-omitted") {
            assertFalse("report contained the other fixture session", report.text().contains(other.toString()))
        }
    }

    @Test
    fun absentReadinessStalePollAndStoppedSnapshotRemainExplicitGaps() {
        val missing = VpnSessionExportReport(session)
        methodJournal.verify("export-missing-stage-gaps") {
            assertEquals("missing field stageGaps", "BASELINE,AFTER_ECHO,TERMINAL", fields(missing)["stageGaps"])
        }
        methodJournal.verify("export-missing-terminal-tun-closed") {
            assertEquals("missing field terminal.tunClosed", "unknown", fields(missing)["terminal.tunClosed"])
        }
        val notReady = missing.withCapture(SessionCapturePoint.Baseline, session, 40, null, false)
        methodJournal.verify("export-not-ready-baseline-status") {
            assertEquals("notReady field baseline.status", "NOT_READY", fields(notReady)["baseline.status"])
        }
        val stale = notReady.withCapture(SessionCapturePoint.Baseline, session, 50, poll(baseline, 50), true)
        methodJournal.verify("export-stale-baseline-status") {
            assertEquals("stale field baseline.status", "NO_FRESH_SAMPLE", fields(stale)["baseline.status"])
        }
        val stopped = stale.withCapture(SessionCapturePoint.AfterEcho, session, 60, poll(after.copy(running = false), 70), true)
        methodJournal.verify("export-stopped-after-echo-status") {
            assertEquals("stopped field afterEcho.status", "NO_FRESH_SAMPLE", fields(stopped)["afterEcho.status"])
        }
        methodJournal.verify("export-stopped-after-echo-payload-bytes-sent") {
            assertEquals("stopped field afterEcho.payloadBytesSent", "unknown", fields(stopped)["afterEcho.payloadBytesSent"])
        }
    }

    @Test
    fun orderAndTerminalUncertaintyArePreserved() {
        val report = VpnSessionExportReport(session)
            .withCapture(SessionCapturePoint.Baseline, session, 40, poll(baseline, 50), true)
            .withCapture(SessionCapturePoint.AfterEcho, session, 45, poll(after, 70), true)
            .withTerminal(end.copy(tunClosed = null, snapshot = null, cleanupIssue = true, coverage = null))
        methodJournal.verify("export-report-after-echo-status") {
            assertEquals("report field afterEcho.status", "OUT_OF_ORDER", fields(report)["afterEcho.status"])
        }
        methodJournal.verify("export-report-stage-gaps") {
            assertEquals("report field stageGaps", "AFTER_ECHO,TERMINAL_NOT_CONFIRMED", fields(report)["stageGaps"])
        }
        methodJournal.verify("export-report-terminal-tun-closed") {
            assertEquals("report field terminal.tunClosed", "unknown", fields(report)["terminal.tunClosed"])
        }
        methodJournal.verify("export-report-terminal-open-close-balanced") {
            assertEquals("report field terminal.openCloseBalanced", "unknown", fields(report)["terminal.openCloseBalanced"])
        }
        methodJournal.verify("export-report-terminal-known-drops-storage") {
            assertEquals("report field terminal.knownDrops.storage", "unknown", fields(report)["terminal.knownDrops.storage"])
        }
    }

    @Test
    fun longValuesAndPerSourceDropsSurviveWithoutCoercion() {
        val sample = poll(after.copy(sentBytes = Long.MAX_VALUE, receivedBytes = 9_007_199_254_740_993L), 70)
            .copy(coverage = VpnDiagnosticCoverage(false, 2, 1, 3, 4))
        val report = VpnSessionExportReport(session).withCapture(SessionCapturePoint.AfterEcho, session, 60, sample, true)
        val fields = fields(report)
        methodJournal.verify("export-report-after-echo-payload-bytes-sent") {
            assertEquals("report field afterEcho.payloadBytesSent", "9223372036854775807", fields["afterEcho.payloadBytesSent"])
        }
        methodJournal.verify("export-report-after-echo-payload-bytes-received") {
            assertEquals("report field afterEcho.payloadBytesReceived", "9007199254740993", fields["afterEcho.payloadBytesReceived"])
        }
        methodJournal.verify("export-report-after-echo-drop-counts-since-session-start") {
            assertEquals("report field afterEcho.dropCountsSinceSessionStart", "false", fields["afterEcho.dropCountsSinceSessionStart"])
        }
        methodJournal.verify("export-report-after-echo-known-drops-native") {
            assertEquals("report field afterEcho.knownDrops.native", "2", fields["afterEcho.knownDrops.native"])
        }
        methodJournal.verify("export-report-after-echo-known-drops-busy") {
            assertEquals("report field afterEcho.knownDrops.busy", "1", fields["afterEcho.knownDrops.busy"])
        }
        methodJournal.verify("export-report-after-echo-known-drops-limit") {
            assertEquals("report field afterEcho.knownDrops.limit", "3", fields["afterEcho.knownDrops.limit"])
        }
        methodJournal.verify("export-report-after-echo-known-drops-storage") {
            assertEquals("report field afterEcho.knownDrops.storage", "4", fields["afterEcho.knownDrops.storage"])
        }
        methodJournal.verify("export-report-baseline-known-drops-native") {
            assertEquals("report field baseline.knownDrops.native", "unknown", fields["baseline.knownDrops.native"])
        }
    }

    @Test
    fun terminalWithoutNativeFinalReadDoesNotExportFallbackPacketCounters() {
        val fallback = end.copy(nativeFinalRead = false, snapshot = after.copy(running = false, finalized = false))
        val fields = fields(VpnSessionExportReport(session).withTerminal(fallback))
        methodJournal.verify("export-report-terminal-native-final-read") {
            assertEquals("report field terminal.nativeFinalRead", "false", fields["terminal.nativeFinalRead"])
        }
        methodJournal.verify("export-report-terminal-finalized") {
            assertEquals("report field terminal.finalized", "false", fields["terminal.finalized"])
        }
        methodJournal.verify("export-report-terminal-tcp-closed") {
            assertEquals("report field terminal.tcpClosed", "1", fields["terminal.tcpClosed"])
        }
        methodJournal.verify("export-unconfirmed-terminal-no-fallback") {
            assertFalse("terminal.tunPacketsSent" in fields)
        }
        methodJournal.verify("export-terminal-gap-recorded") {
            assertTrue(fields.getValue("stageGaps").contains("TERMINAL_NOT_CONFIRMED"))
        }
    }

    @Test
    fun cleanTerminalNeedsAnAcceptedUserStop() {
        val report = VpnSessionExportReport(session)
            .withCapture(SessionCapturePoint.Baseline, session, 40, poll(baseline, 50), true)
            .withCapture(SessionCapturePoint.AfterEcho, session, 60, poll(after, 70), true)
        val user = fields(report.withTerminal(end))
        val automatic = fields(report.withTerminal(end.copy(userStopAccepted = false)))
        methodJournal.verify("export-user-stop-gap") {
            assertEquals("none", user["stageGaps"])
        }
        methodJournal.verify("export-user-stop-accepted") {
            assertEquals("true", user["terminal.userStopAccepted"])
        }
        methodJournal.verify("export-automatic-stop-gap") {
            assertEquals("USER_STOP_NOT_CONFIRMED", automatic["stageGaps"])
        }
        methodJournal.verify("export-automatic-stop-not-accepted") {
            assertEquals("false", automatic["terminal.userStopAccepted"])
        }
        methodJournal.verify("export-report-terminal-user-stop-accepted") {
            assertEquals("report field terminal.userStopAccepted", "unknown", fields(report)["terminal.userStopAccepted"])
        }
        methodJournal.verify("export-user-stop-independent-fields") {
            assertEquals(user - setOf("stageGaps", "terminal.userStopAccepted"),
                automatic - setOf("stageGaps", "terminal.userStopAccepted"))
        }
    }

    private fun poll(snapshot: TransportSnapshot, sampledAt: Long) = VpnSessionPoll(snapshot, 10, 20, sampledAt, coverage)

    private fun fields(report: VpnSessionExportReport) =
        report.text().lineSequence().drop(1).filter { it.isNotEmpty() }
            .associate { it.substringBefore('=') to it.substringAfter('=') }
}
