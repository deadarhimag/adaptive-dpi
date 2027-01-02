package org.adaptivedpi.android.vpn

import org.junit.Rule
import org.junit.Assert.assertEquals
import org.junit.Test

class VpnAvailabilityTest {
    @get:Rule(order = Int.MIN_VALUE)
    internal val evidence = VpnTestEvidence()

    @Test
    fun missingNetworkInformationDoesNotProveAnotherVpnOrARestriction() {
        assertEquals(VpnAvailability.Unknown, classifyVpnAvailability(VpnState.Idle, null, false, false))
        assertEquals(VpnAvailability.NoVisibleVpn, classifyVpnAvailability(VpnState.Idle, false, false, false))
        assertEquals(VpnAvailability.OtherVpn, classifyVpnAvailability(VpnState.Idle, true, false, false))
    }

    @Test
    fun ownSessionOrItsTeardownNeverLooksLikeAnotherVpn() {
        for (state in listOf(VpnState.TestSessionRunning, VpnState.TransportStarting, VpnState.EngineRunning)) {
            val actual = classifyVpnAvailability(state, null, false, false)
            evidence.assertObserved(
                "classify-active-vpn-state", mapOf("availability" to VpnAvailability.OwnVpn.ordinal),
                mapOf("availability" to actual.ordinal),
            ) { mapOf("vpnState" to state.ordinal) }
        }
        for (state in listOf(VpnState.Starting, VpnState.Stopping, VpnState.AwaitingConsent)) {
            val actual = classifyVpnAvailability(state, true, false, false)
            evidence.assertObserved(
                "classify-transitioning-vpn-state", mapOf("availability" to VpnAvailability.Unknown.ordinal),
                mapOf("availability" to actual.ordinal),
            ) { mapOf("vpnState" to state.ordinal) }
        }
        assertEquals(VpnAvailability.Unknown, classifyVpnAvailability(VpnState.Idle, true, true, false))
    }

    @Test
    fun aKnownRestrictionTakesPriorityOverAnObservedVpn() {
        assertEquals(VpnAvailability.Restricted, classifyVpnAvailability(VpnState.Idle, true, false, true))
        assertEquals(VpnAvailability.Restricted, classifyVpnAvailability(VpnState.ConsentDenied, null, false, true))
    }
}
