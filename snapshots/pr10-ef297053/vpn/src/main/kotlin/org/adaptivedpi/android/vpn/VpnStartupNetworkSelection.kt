package org.adaptivedpi.android.vpn

import org.adaptivedpi.android.vpn.diagnostics.KnownFlag

internal fun allowsVpnStartupFallback(alwaysOn: KnownFlag, lockdown: KnownFlag): Boolean =
    alwaysOn == KnownFlag.No && lockdown == KnownFlag.No

/** Выбирает единственную проверенную физическую сеть при default VPN. */
internal fun <N : Any> selectPhysicalBehindVpn(
    vpnDefault: N,
    visible: Iterable<N>,
    isPhysical: (N) -> Boolean?,
    currentDefault: () -> N?,
    observe: (VpnFallbackCandidate) -> Unit = {},
): N? {
    fun reject(reason: VpnFallbackCandidate): N? {
        observe(reason)
        return null
    }

    var candidate: N? = null
    for (network in visible) {
        if (network == vpnDefault) continue
        when (isPhysical(network)) {
            null -> return reject(VpnFallbackCandidate.CAPABILITIES_UNAVAILABLE)
            false -> Unit
            true -> {
                if (candidate != null && candidate != network) return reject(VpnFallbackCandidate.MULTIPLE)
                candidate = network
            }
        }
    }
    val selected = candidate ?: return reject(VpnFallbackCandidate.NONE)
    if (isPhysical(selected) != true) return reject(VpnFallbackCandidate.LOST)
    if (currentDefault() != vpnDefault) return reject(VpnFallbackCandidate.DEFAULT_CHANGED_OR_POLICY)
    observe(VpnFallbackCandidate.SELECTED)
    return selected
}

/** После establish собственная VPN-сеть может получить новый Android Network. */
internal fun <N : Any> isVpnStartupFallbackCurrent(
    originalVpn: N,
    selected: N,
    currentDefault: N?,
    established: Boolean,
    physicalStillAvailable: () -> Boolean,
    ownUnmanagedVpn: (N) -> Boolean,
    unmanagedPolicy: () -> Boolean,
): Boolean {
    val current = currentDefault ?: return false
    if (!physicalStillAvailable()) return false
    if (!established && current != originalVpn) return false
    if (established && current == selected) return unmanagedPolicy()
    return ownUnmanagedVpn(current)
}

// Operation-local read-back. Network identities never enter VpnStartupNetworkEvidence.
internal class StartupNetworkRead<N : Any>(
    val default: N?,
    private val type: VpnDefaultNetworkState,
    private val policy: VpnFallbackPolicy,
    private val candidateClass: VpnFallbackCandidate,
    val observedCandidates: Set<N>,
) {
    fun point(reference: N?): VpnStartupNetworkPoint {
        val relation = when {
            reference == null -> VpnStartupReferenceRelation.NOT_CAPTURED
            reference in observedCandidates -> VpnStartupReferenceRelation.OBSERVED
            candidateClass in completeCandidateScans -> VpnStartupReferenceRelation.NOT_PRESENT
            else -> VpnStartupReferenceRelation.UNAVAILABLE
        }
        return VpnStartupNetworkPoint(type, policy, candidateClass, relation)
    }
}

private val completeCandidateScans = setOf(
    VpnFallbackCandidate.NONE, VpnFallbackCandidate.LOST,
    VpnFallbackCandidate.DEFAULT_CHANGED_OR_POLICY, VpnFallbackCandidate.SELECTED,
)

internal fun <N : Any> startupNetworkWindow(
    first: StartupNetworkRead<N>,
    last: StartupNetworkRead<N>,
    reference: N?,
): VpnStartupNetworkWindow {
    val defaultRelation = when {
        first === last || first.default == null || last.default == null -> VpnStartupReadRelation.UNAVAILABLE
        first.default == last.default -> VpnStartupReadRelation.SAME_OBSERVED
        else -> VpnStartupReadRelation.DIFFERENT
    }
    val firstCandidates = first.observedCandidates
    val lastCandidates = last.observedCandidates
    val observedRelation = when {
        first === last || firstCandidates.isEmpty() || lastCandidates.isEmpty() -> VpnStartupReadRelation.UNAVAILABLE
        firstCandidates == lastCandidates -> VpnStartupReadRelation.SAME_OBSERVED
        firstCandidates.any(lastCandidates::contains) -> VpnStartupReadRelation.OVERLAP
        else -> VpnStartupReadRelation.DIFFERENT
    }
    return VpnStartupNetworkWindow(first.point(reference), last.point(reference), defaultRelation, observedRelation)
}

internal enum class ActiveFallbackPolicy { NOT_APPLICABLE, ALLOWED, DENIED, UNKNOWN }

internal fun activeFallbackPolicy(alwaysOn: KnownFlag, lockdown: KnownFlag): ActiveFallbackPolicy =
    when {
        allowsVpnStartupFallback(alwaysOn, lockdown) -> ActiveFallbackPolicy.ALLOWED
        alwaysOn == KnownFlag.Yes || lockdown == KnownFlag.Yes -> ActiveFallbackPolicy.DENIED
        else -> ActiveFallbackPolicy.UNKNOWN
    }

internal fun activeNetworkStopDecision(
    selectedAvailability: VpnSelectedAvailability,
    otherPhysicalDefault: Boolean,
    fallbackPolicy: ActiveFallbackPolicy,
    consistentRead: Boolean,
): VpnNetworkStopTrigger? = when {
    !consistentRead -> if (fallbackPolicy == ActiveFallbackPolicy.NOT_APPLICABLE) null
        else VpnNetworkStopTrigger.FALLBACK_UNVERIFIED
    selectedAvailability == VpnSelectedAvailability.LOST -> VpnNetworkStopTrigger.SELECTED_LOST
    otherPhysicalDefault -> VpnNetworkStopTrigger.DEFAULT_CHANGED
    fallbackPolicy == ActiveFallbackPolicy.DENIED -> VpnNetworkStopTrigger.FALLBACK_DENIED
    fallbackPolicy == ActiveFallbackPolicy.UNKNOWN ||
        fallbackPolicy == ActiveFallbackPolicy.ALLOWED && selectedAvailability == VpnSelectedAvailability.UNKNOWN ->
        VpnNetworkStopTrigger.FALLBACK_UNVERIFIED
    else -> null
}
