package org.adaptivedpi.android.vpn

import org.adaptivedpi.android.vpn.diagnostics.DiagnosticCode
import java.util.UUID

/** Только метаданные одного сеанса, без сведений о маршруте или приложениях. */
data class VpnDiagnosticCoverage(
    val sinceSessionStart: Boolean,
    val native: Long,
    val busy: Long,
    val limit: Long,
    val storage: Long,
)

data class VpnSessionPoll(
    val snapshot: TransportSnapshot,
    val serviceStartedAtNanos: Long,
    val engineReadyAtNanos: Long,
    val sampledAtNanos: Long,
    val coverage: VpnDiagnosticCoverage?,
    val baselineFailures: VpnBaselineFailures? = null,
)

data class VpnSessionTerminal(
    val sessionId: UUID,
    val state: VpnState,
    val shutdownStartedAtNanos: Long?,
    val completedAtNanos: Long,
    val userStopAccepted: Boolean,
    val snapshot: TransportSnapshot?,
    val nativeFinalRead: Boolean?,
    val tunInstalled: Boolean?,
    val tunClosed: Boolean?,
    val failure: DiagnosticCode?,
    val cleanupIssue: Boolean,
    val coverage: VpnDiagnosticCoverage?,
)
