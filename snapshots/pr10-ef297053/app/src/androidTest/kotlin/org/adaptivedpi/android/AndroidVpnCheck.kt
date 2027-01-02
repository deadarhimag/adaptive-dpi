package org.adaptivedpi.android

import android.os.SystemClock
import androidx.compose.ui.test.ComposeTimeoutException
import kotlinx.coroutines.TimeoutCancellationException
import org.adaptivedpi.android.engine.TransportCode
import org.adaptivedpi.android.vpn.VpnController
import org.adaptivedpi.android.vpn.VpnStartupFailure
import org.adaptivedpi.android.vpn.VpnStartupStep
import org.adaptivedpi.android.vpn.VpnState
import java.util.UUID

internal enum class AndroidVpnCheck(val expected: VpnState, val limitMs: Long) {
    ENGINE_READY(VpnState.EngineRunning, 20_000),
    IDLE_PRECONDITION(VpnState.Idle, 0),
}

internal class AndroidVpnObservation(initial: VpnState) {
    var observed = initial
    var limitExpired = false
}

internal inline fun <T> observeAndroidVpnCheck(
    check: AndroidVpnCheck,
    operation: UUID? = null,
    resolveOperation: () -> UUID? = { null },
    block: AndroidVpnObservation.() -> T,
): T {
    val observation = AndroidVpnObservation(VpnController.state.value)
    val startedAt = SystemClock.elapsedRealtime()
    try {
        return observation.block()
    } catch (failure: Throwable) {
        runCatching {
            val elapsedMs = SystemClock.elapsedRealtime() - startedAt
            val owner = operation ?: resolveOperation()
            val start = VpnController.startupFailure?.takeIf { owner != null && it.sessionId == owner }
            val relation = when {
                check == AndroidVpnCheck.IDLE_PRECONDITION -> "PRECONDITION"
                start != null -> "SAME_OPERATION"
                else -> "UNAVAILABLE"
            }
            val limitExpired = observation.limitExpired ||
                failure is TimeoutCancellationException || failure is ComposeTimeoutException
            val cause = when {
                start != null -> "START_FAILURE"
                limitExpired -> "TIMEOUT"
                failure is AssertionError -> "ASSERTION"
                else -> "UNKNOWN"
            }
            failure.addSuppressed(AndroidVpnCheckEvidence(
                "check=${check.name} limitMs=${check.limitMs} elapsedMs=$elapsedMs " +
                    "expected=${check.expected.name} observed=${observation.observed.name} cause=$cause relation=$relation " +
                    "limitExpired=$limitExpired " +
                    "startStep=${start?.step?.name ?: "UNAVAILABLE"} diagnostic=${start?.diagnostic?.name ?: "UNAVAILABLE"} " +
                    "subsystem=${start?.failure?.site?.subsystem?.name ?: "UNAVAILABLE"} " +
                    "operation=${start?.failure?.site?.operation?.name ?: "UNAVAILABLE"} " +
                    "category=${start?.failure?.category?.name ?: "UNAVAILABLE"} " +
                    "transportCode=${start?.failure?.code?.name ?: "UNAVAILABLE"} " +
                    "exceptionKind=${start?.exceptionKind ?: "UNAVAILABLE"} " +
                    "lastDefault=${start?.network?.lastDefault?.name ?: "UNAVAILABLE"} " +
                    "visibleNonVpn=${start?.network?.visibleNonVpn?.name ?: "UNAVAILABLE"} " +
                    "fallbackPolicy=${start?.network?.fallbackPolicy?.name ?: "UNAVAILABLE"} " +
                    "fallbackCandidate=${start?.network?.fallbackCandidate?.name ?: "UNAVAILABLE"}",
            ))
            startupNetworkWindowEvidence(check, start)?.let(failure::addSuppressed)
        }
        throw failure
    }
}

internal class AndroidVpnCheckEvidence(message: String) : Exception(message, null, false, false)

internal fun startupNetworkWindowEvidence(check: AndroidVpnCheck, start: VpnStartupFailure?): Throwable? {
    if (check != AndroidVpnCheck.ENGINE_READY || start?.step != VpnStartupStep.PHYSICAL_NETWORK ||
        start.failure.code != TransportCode.NO_PHYSICAL_NETWORK
    ) return null
    val window = start.network?.window ?: return null
    return AndroidVpnStartupNetworkWindowEvidence(
        "firstDefault=${window.first.default.name} firstPolicy=${window.first.policy.name} " +
            "firstCandidate=${window.first.candidateClass.name} firstReference=${window.first.reference.name} " +
            "lastDefault=${window.last.default.name} lastPolicy=${window.last.policy.name} " +
            "lastCandidate=${window.last.candidateClass.name} lastReference=${window.last.reference.name} " +
            "defaultRelation=${window.defaultRelation.name} observedCandidatesRelation=${window.observedCandidatesRelation.name}",
    )
}

private class AndroidVpnStartupNetworkWindowEvidence(message: String) : Exception(message, null, false, false)
