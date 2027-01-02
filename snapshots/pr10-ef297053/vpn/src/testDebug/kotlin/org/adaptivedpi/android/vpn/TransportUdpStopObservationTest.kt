package org.adaptivedpi.android.vpn

import org.junit.Rule
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class TransportUdpStopObservationTest {
    @get:Rule(order = Int.MIN_VALUE)
    internal val evidence = VpnTestEvidence()

    private val flowStop = TransportTestHooks.UdpReceiveFailure(
        "CANCELLED", "FLOW_CANCELLED", null, VpnState.Stopping, VpnState.Stopping,
    )

    @Test
    fun acceptsEachStopOrdering() {
        assertTrue(flowStop.isStopCancellation())
        assertTrue(flowStop.copy(code = "SESSION_CANCELLED").isStopCancellation())
    }

    @Test
    fun rejectsNaturalFlowCloseBeforeStopAndNativeExitWithoutControllerStop() {
        assertFalse(flowStop.copy(transportState = VpnState.EngineRunning).isStopCancellation())
        assertFalse(flowStop.copy(controllerState = VpnState.EngineRunning).isStopCancellation())
    }

    @Test
    fun rejectsTimeoutPeerRefusalAndUnrelatedCancellation() {
        assertFalse(flowStop.copy(category = "TIMEOUT", code = "TIMEOUT").isStopCancellation())
        assertFalse(flowStop.copy(category = "REFUSED", code = "PORT_UNREACHABLE").isStopCancellation())
        assertFalse(flowStop.copy(code = "NETWORK_CANCELLED").isStopCancellation())
    }
}
