package org.adaptivedpi.android.vpn

import org.adaptivedpi.android.vpn.diagnostics.KnownFlag
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.assertNull
import org.junit.Rule
import org.junit.Test

class VpnStartupNetworkSelectionTest {
    @get:Rule(order = Int.MIN_VALUE)
    internal val evidence = VpnTestEvidence()

    @Test
    fun rejectsPolicyChangeAfterSelectionEvenWhenDefaultHandleIsUnchanged() {
        var ownedAndUnmanaged = true
        fun valid(established: Boolean) = isVpnStartupFallbackCurrent(
            "vpn", "wifi", "vpn", established, { true }, { ownedAndUnmanaged }, { true },
        )
        assertTrue(valid(established = false))
        ownedAndUnmanaged = false
        assertFalse(valid(established = false))
        assertFalse(valid(established = true))
    }

    @Test
    fun permitsReplacementOwnVpnOnlyAfterEstablishAndRejectsManagedPhysicalDefault() {
        fun valid(current: String?, established: Boolean, physical: Boolean = true, unmanaged: Boolean = true) =
            isVpnStartupFallbackCurrent(
                "vpn", "wifi", current, established, { physical },
                { it == "vpn" || it == "new-own-vpn" }, { unmanaged },
            )
        assertFalse(valid("new-own-vpn", established = false))
        assertTrue(valid("new-own-vpn", established = true))
        assertFalse(valid("foreign-vpn", established = true))
        assertFalse(valid(null, established = true))
        assertFalse(valid("vpn", established = true, physical = false))
        assertTrue(valid("wifi", established = true))
        assertFalse(valid("wifi", established = true, unmanaged = false))
    }

    @Test
    fun reportsClosedOutcomesWithoutChangingSelection() {
        val observed = mutableListOf<VpnFallbackCandidate>()
        fun choose(available: List<String>, physical: (String) -> Boolean?, current: String): String? =
            selectPhysicalBehindVpn("vpn", available, physical, { current }, observed::add)

        assertEquals("wifi", choose(listOf("wifi"), { true }, "vpn"))
        assertNull(choose(emptyList(), { true }, "vpn"))
        assertNull(choose(listOf("wifi", "mobile"), { true }, "vpn"))
        assertNull(choose(listOf("wifi"), { null }, "vpn"))
        val samples = listOf(true, false).iterator()
        assertNull(choose(listOf("wifi"), { samples.next() }, "vpn"))
        assertNull(choose(listOf("wifi"), { true }, "other"))
        assertEquals(listOf(
            VpnFallbackCandidate.SELECTED, VpnFallbackCandidate.NONE, VpnFallbackCandidate.MULTIPLE,
            VpnFallbackCandidate.CAPABILITIES_UNAVAILABLE, VpnFallbackCandidate.LOST,
            VpnFallbackCandidate.DEFAULT_CHANGED_OR_POLICY,
        ), observed)
    }

    @Test
    fun blocksManagedOrUnknownVpnPolicy() {
        assertTrue(allowsVpnStartupFallback(KnownFlag.No, KnownFlag.No))
        for (blocked in listOf(KnownFlag.Yes, KnownFlag.Unknown)) evidence.perform(
            "reject-blocked-startup-policy-flag",
            conditions = mapOf("unknownPolicyFlag" to (blocked == KnownFlag.Unknown)),
        ) {
            assertFalse(allowsVpnStartupFallback(blocked, KnownFlag.No))
            assertFalse(allowsVpnStartupFallback(KnownFlag.No, blocked))
        }
    }

    @Test
    fun selectsOnlyTheUniquePhysicalNetworkBehindVpn() {
        val candidate = selectPhysicalBehindVpn(
            "vpn", listOf("vpn", "physical", "other-vpn"),
            isPhysical = { it == "physical" },
            currentDefault = { "vpn" },
        )
        assertEquals("physical", candidate)
    }

    @Test
    fun doesNotSelectWhenNoPhysicalNetworkExists() {
        assertNull(selectPhysicalBehindVpn("vpn", listOf("vpn", "other-vpn"), { false }, { "vpn" }))
    }

    @Test
    fun doesNotChooseBetweenPhysicalNetworksOrIgnoreUnknownCapabilities() {
        val visible = listOf("wifi", "mobile")
        assertNull(selectPhysicalBehindVpn("vpn", visible, { true }, { "vpn" }))
        assertNull(selectPhysicalBehindVpn("vpn", visible, { if (it == "wifi") true else null }, { "vpn" }))
    }

    @Test
    fun abandonsFallbackWhenCandidateDisappearsBeforeUse() {
        val capabilities = listOf(true, null).iterator()
        assertNull(selectPhysicalBehindVpn("vpn", listOf("wifi"), { capabilities.next() }, { "vpn" }))
    }

    @Test
    fun abandonsFallbackWhenDefaultChangesBeforeUse() {
        assertNull(selectPhysicalBehindVpn("vpn", listOf("wifi"), { true }, { "mobile" }))
    }

    @Test
    fun localNetworkChangeRequiresConsistentPositiveReadback() {
        val normal = ActiveFallbackPolicy.NOT_APPLICABLE
        val selected = VpnSelectedAvailability.AVAILABLE
        assertNull(activeNetworkStopDecision(selected, otherPhysicalDefault = false, normal, consistentRead = true))
        assertNull(activeNetworkStopDecision(selected, otherPhysicalDefault = true, normal, consistentRead = false))
        assertEquals(VpnNetworkStopTrigger.DEFAULT_CHANGED,
            activeNetworkStopDecision(selected, otherPhysicalDefault = true, normal, consistentRead = true))
        assertEquals(VpnNetworkStopTrigger.SELECTED_LOST,
            activeNetworkStopDecision(VpnSelectedAvailability.LOST, otherPhysicalDefault = false, normal, consistentRead = true))
        assertNull(activeNetworkStopDecision(VpnSelectedAvailability.UNKNOWN, otherPhysicalDefault = false,
            normal, consistentRead = true))
    }

    @Test
    fun activeFallbackSeparatesUnavailablePolicyFromPhysicalLossAndConfirmedDenial() {
        val selected = VpnSelectedAvailability.AVAILABLE
        assertNull(activeNetworkStopDecision(selected, false, ActiveFallbackPolicy.ALLOWED, true))
        assertEquals(VpnNetworkStopTrigger.FALLBACK_DENIED,
            activeNetworkStopDecision(selected, false, ActiveFallbackPolicy.DENIED, true))
        assertEquals(VpnNetworkStopTrigger.FALLBACK_UNVERIFIED,
            activeNetworkStopDecision(selected, false, ActiveFallbackPolicy.UNKNOWN, true))
        assertEquals(VpnNetworkStopTrigger.FALLBACK_UNVERIFIED,
            activeNetworkStopDecision(selected, true, ActiveFallbackPolicy.ALLOWED, false))
        assertEquals(VpnNetworkStopTrigger.FALLBACK_UNVERIFIED,
            activeNetworkStopDecision(VpnSelectedAvailability.UNKNOWN, false, ActiveFallbackPolicy.ALLOWED, true))
        assertEquals(ActiveFallbackPolicy.DENIED, activeFallbackPolicy(KnownFlag.Yes, KnownFlag.Unknown))
        assertEquals(ActiveFallbackPolicy.UNKNOWN, activeFallbackPolicy(KnownFlag.No, KnownFlag.Unknown))
    }
}
