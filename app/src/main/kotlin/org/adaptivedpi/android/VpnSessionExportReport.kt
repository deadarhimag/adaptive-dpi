package org.adaptivedpi.android

import org.adaptivedpi.android.vpn.TransportSnapshot
import org.adaptivedpi.android.vpn.VpnBaselineFailures
import org.adaptivedpi.android.vpn.VpnDiagnosticCoverage
import org.adaptivedpi.android.vpn.VpnSessionPoll
import org.adaptivedpi.android.vpn.VpnSessionTerminal
import org.adaptivedpi.android.vpn.VpnState
import java.util.UUID

internal enum class SessionCapturePoint { Baseline, AfterEcho }
internal enum class SessionCaptureGap { NOT_REQUESTED, NOT_READY, NO_FRESH_SAMPLE, SESSION_CHANGED, OUT_OF_ORDER }

internal data class SessionCapture(
    val requestedAtNanos: Long,
    val sample: VpnSessionPoll? = null,
    val gap: SessionCaptureGap? = null,
)

internal data class VpnSessionExportReport(
    val sessionId: UUID,
    val baseline: SessionCapture? = null,
    val afterEcho: SessionCapture? = null,
    val terminal: VpnSessionTerminal? = null,
) {
    fun withCapture(
        point: SessionCapturePoint,
        currentId: UUID?,
        requestedAt: Long,
        sample: VpnSessionPoll?,
        wasReady: Boolean,
    ): VpnSessionExportReport {
        val gap = when {
            currentId != sessionId || sample != null && sample.snapshot.sessionId != sessionId ->
                SessionCaptureGap.SESSION_CHANGED
            !wasReady -> SessionCaptureGap.NOT_READY
            sample == null || !sample.snapshot.running || sample.snapshot.finalized ||
                sample.serviceStartedAtNanos > sample.engineReadyAtNanos ||
                sample.engineReadyAtNanos > requestedAt || sample.sampledAtNanos <= requestedAt ->
                SessionCaptureGap.NO_FRESH_SAMPLE
            point == SessionCapturePoint.Baseline && afterEcho?.sample != null ||
                point == SessionCapturePoint.AfterEcho &&
                (baseline?.sample?.sampledAtNanos ?: Long.MIN_VALUE) >= requestedAt ->
                SessionCaptureGap.OUT_OF_ORDER
            else -> null
        }
        val capture = SessionCapture(requestedAt, sample.takeIf { gap == null }, gap)
        return when (point) {
            SessionCapturePoint.Baseline -> copy(baseline = capture)
            SessionCapturePoint.AfterEcho -> copy(afterEcho = capture)
        }
    }

    fun withTerminal(value: VpnSessionTerminal): VpnSessionExportReport =
        if (value.sessionId == sessionId) copy(terminal = value) else this

    fun text(): String = buildString {
        val ended = terminal
        val shutdownAt = ended?.shutdownStartedAtNanos
        val stopped = ended?.snapshot?.takeIf { it.sessionId == sessionId }
        val balanced = stopped?.let { it.openedTcp == it.closedTcp && it.openedUdp == it.closedUdp }
        appendLine("adaptive-dpi-vpn-session/2")
        field("sessionId", sessionId)
        val stageGaps = listOfNotNull(
            if (baseline?.sample == null) "BASELINE" else null,
            if (afterEcho?.sample == null) "AFTER_ECHO" else null,
            if (ended == null) "TERMINAL" else null,
            if (ended?.userStopAccepted == false) "USER_STOP_NOT_CONFIRMED" else null,
            if (ended != null && afterEcho?.sample != null &&
                (shutdownAt == null || afterEcho.sample.sampledAtNanos >= shutdownAt)
            ) "AFTER_ECHO_ORDER" else null,
            if (ended != null && (ended.state != VpnState.Idle || stopped?.finalized != true ||
                    stopped.running || stopped.connections != 0 || balanced != true || ended.nativeFinalRead != true ||
                    ended.tunInstalled != true || ended.tunClosed != true ||
                    ended.failure != null || ended.cleanupIssue)) "TERMINAL_NOT_CONFIRMED" else null,
        )
        field("stageGaps", stageGaps.joinToString(",").ifEmpty { "none" })
        capture("baseline", baseline)
        capture("afterEcho", afterEcho)
        field("terminal.status", if (ended == null) "MISSING" else "OBSERVED")
        field("terminal.state", ended?.state)
        field("terminal.userStopAccepted", ended?.userStopAccepted)
        field("terminal.shutdownStartedElapsedNanos", ended?.shutdownStartedAtNanos)
        field("terminal.completedElapsedNanos", ended?.completedAtNanos)
        field("terminal.tunInstalled", ended?.tunInstalled)
        field("terminal.tunClosed", ended?.tunClosed)
        field("terminal.failure", ended?.let { it.failure?.name ?: "none_reported" })
        field("terminal.cleanupIssue", ended?.cleanupIssue)
        field("terminal.openCloseBalanced", balanced)
        field("terminal.nativeFinalRead", ended?.nativeFinalRead)
        field("terminal.running", stopped?.running)
        field("terminal.finalized", stopped?.finalized)
        field("terminal.active", stopped?.connections)
        connections("terminal", stopped)
        coverage("terminal", ended?.coverage)
    }

    private fun StringBuilder.capture(label: String, capture: SessionCapture?) {
        val sample = capture?.sample
        field("$label.status", capture?.gap ?: if (sample == null) SessionCaptureGap.NOT_REQUESTED else "OBSERVED")
        field("$label.requestedElapsedNanos", capture?.requestedAtNanos)
        field("$label.sampleStartedElapsedNanos", sample?.sampledAtNanos)
        field("$label.serviceStartedElapsedNanos", sample?.serviceStartedAtNanos)
        field("$label.engineReadyElapsedNanos", sample?.engineReadyAtNanos)
        val baseline = label == "baseline"
        val failures = sample?.baselineFailures?.takeIf { it.sessionId == sessionId && baseline }
        snapshot(label, sample?.snapshot, failures)
        if (baseline) baselineFailures(failures)
        coverage(label, sample?.coverage)
    }

    private fun StringBuilder.baselineFailures(failures: VpnBaselineFailures?) {
        field("baseline.failures.status", failures?.status ?: "UNAVAILABLE")
        field("baseline.failures.nativeIngressCompleteness", null)
        field("baseline.failures.knownNativeDetailLoss", failures?.knownNativeDetailLoss)
        field("baseline.failures.localDetailLoss", failures?.localDetailLoss)
        failures?.rows?.forEachIndexed { index, row ->
            val prefix = "baseline.failures.${index + 1}"
            field("$prefix.subsystem", row.subsystem)
            field("$prefix.operation", row.operation)
            field("$prefix.protocol", row.protocol)
            field("$prefix.category", row.category)
            field("$prefix.code", row.code)
            field("$prefix.errno", row.errno)
            field("$prefix.events", row.events)
        }
    }

    private fun StringBuilder.snapshot(label: String, snapshot: TransportSnapshot?, failures: VpnBaselineFailures?) {
        field("$label.running", snapshot?.running)
        field("$label.finalized", snapshot?.finalized)
        field("$label.tunPacketsSent", snapshot?.tunSentPackets)
        field("$label.tunPacketsReceived", snapshot?.tunReceivedPackets)
        field("$label.payloadBytesSent", snapshot?.sentBytes)
        field("$label.payloadBytesReceived", snapshot?.receivedBytes)
        field("$label.active", snapshot?.connections)
        field("$label.recordedErrors", if (failures != null) failures.recordedErrors else snapshot?.errors)
        connections(label, snapshot)
    }

    private fun StringBuilder.connections(label: String, snapshot: TransportSnapshot?) {
        field("$label.tcpOpened", snapshot?.openedTcp)
        field("$label.tcpClosed", snapshot?.closedTcp)
        field("$label.udpOpened", snapshot?.openedUdp)
        field("$label.udpClosed", snapshot?.closedUdp)
    }

    private fun StringBuilder.coverage(label: String, coverage: VpnDiagnosticCoverage?) {
        field("$label.dropCountsSinceSessionStart", coverage?.sinceSessionStart)
        field("$label.knownDrops.native", coverage?.native)
        field("$label.knownDrops.busy", coverage?.busy)
        field("$label.knownDrops.limit", coverage?.limit)
        field("$label.knownDrops.storage", coverage?.storage)
    }

    private fun StringBuilder.field(name: String, value: Any?) {
        appendLine("$name=${value ?: "unknown"}")
    }
}
