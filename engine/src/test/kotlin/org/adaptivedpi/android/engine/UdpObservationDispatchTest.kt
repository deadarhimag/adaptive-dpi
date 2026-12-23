package org.adaptivedpi.android.engine

import org.adaptivedpi.android.engine.flow.FlowObserver
import org.adaptivedpi.android.engine.flow.FlowPipeline
import org.adaptivedpi.android.engine.flow.UdpEnd
import org.adaptivedpi.android.engine.flow.UdpRecord
import org.junit.Assert.assertEquals
import org.junit.Test

class UdpObservationDispatchTest {
    @Test
    fun delegatedObserverReceivesUdpOutcomeExactlyOnce() {
        val outcomes = mutableListOf<UdpRecord>()
        val observer = object : FlowObserver by FlowObserver.None {
            override fun onUdp(association: UdpRecord) {
                outcomes.add(association)
            }
        }
        val pipeline = FlowPipeline(observer, { throw it })
        val record = UdpRecord(443, 1, 8, UdpEnd.CANCELLED)
        pipeline.udpEnded(record, pipeline.observationEpoch())
        assertEquals(listOf(record), outcomes)
    }
}
