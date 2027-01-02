package org.adaptivedpi.android.vpn

import org.adaptivedpi.android.engine.TransportFailure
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
    val networkStop: VpnNetworkStopEvidence? = null,
)

/** Выбранная ветка подтверждённой остановки. Идентификаторы Android Network не сохраняются. */
data class VpnNetworkStopEvidence(
    val trigger: VpnNetworkStopTrigger,
    val signal: VpnNetworkSignal,
    val selectedAvailability: VpnSelectedAvailability,
    val defaultRelation: VpnDefaultRelation,
    val usedStartupFallback: Boolean,
    val consistentRead: Boolean,
    val rechecked: Boolean,
)

enum class VpnNetworkStopTrigger { SELECTED_LOST, DEFAULT_CHANGED, FALLBACK_DENIED, FALLBACK_UNVERIFIED }
enum class VpnNetworkSignal { INITIAL_READBACK, SELECTED_LOST_CALLBACK, DEFAULT_CAPABILITIES_CALLBACK, DEFAULT_LOST_CALLBACK }
enum class VpnSelectedAvailability { AVAILABLE, LOST, UNKNOWN }
enum class VpnDefaultRelation { SELECTED, OTHER, ABSENT, UNKNOWN }

/** Безопасное свидетельство подготовки VPN для одной операции. */
data class VpnStartupFailure internal constructor(
    val sessionId: UUID,
    val step: VpnStartupStep,
    val diagnostic: DiagnosticCode,
    val failure: TransportFailure,
    val exceptionKind: String,
    val network: VpnStartupNetworkEvidence? = null,
)

enum class VpnStartupStep {
    FOREGROUND, PREVIOUS_TRANSPORT, TUN_BUILDER, PHYSICAL_NETWORK, NETWORK_CONFIGURATION, TUN_ESTABLISH, ENGINE_START,
}

data class VpnStartupNetworkEvidence internal constructor(
    val lastDefault: VpnDefaultNetworkState,
    val visibleNonVpn: VpnVisibleNetworkState,
    val fallbackPolicy: VpnFallbackPolicy,
    val fallbackCandidate: VpnFallbackCandidate,
    val window: VpnStartupNetworkWindow? = null,
)

data class VpnStartupNetworkWindow(
    val first: VpnStartupNetworkPoint,
    val last: VpnStartupNetworkPoint,
    val defaultRelation: VpnStartupReadRelation,
    val observedCandidatesRelation: VpnStartupReadRelation,
)

data class VpnStartupNetworkPoint(
    val default: VpnDefaultNetworkState,
    val policy: VpnFallbackPolicy,
    val candidateClass: VpnFallbackCandidate,
    val reference: VpnStartupReferenceRelation,
)

enum class VpnStartupReadRelation { SAME_OBSERVED, DIFFERENT, OVERLAP, UNAVAILABLE }
enum class VpnStartupReferenceRelation { NOT_CAPTURED, OBSERVED, NOT_PRESENT, UNAVAILABLE }

enum class VpnDefaultNetworkState { ABSENT, CAPABILITIES_UNAVAILABLE, VPN, NOT_VPN_MISSING, NOT_VPN }

enum class VpnVisibleNetworkState { PRESENT, NONE_VISIBLE, UNAVAILABLE }

enum class VpnFallbackPolicy {
    NOT_CHECKED, OWN_UNMANAGED, FOREIGN_OR_HIDDEN_OWNER, OWNER_UNAVAILABLE,
    MANAGED_OR_LOCKDOWN, POLICY_UNAVAILABLE, DEFAULT_CHANGED,
}

enum class VpnFallbackCandidate {
    NOT_CHECKED, NONE, MULTIPLE, CAPABILITIES_UNAVAILABLE, LOST, DEFAULT_CHANGED_OR_POLICY, SELECTED,
}
