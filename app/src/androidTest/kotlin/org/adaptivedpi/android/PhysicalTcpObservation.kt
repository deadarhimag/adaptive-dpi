package org.adaptivedpi.android

import org.adaptivedpi.android.vpn.TransportSnapshot

internal enum class PhysicalTcpStage {
    ROUTE, BASELINE, PAYLOAD, COUNTERS,
}

internal class PhysicalTcpObservation(private val emit: (String) -> Unit) {
    fun record(fields: () -> String) {
        runCatching { emit("PHYS_TCP ${fields()}") }
    }

    fun <T> stage(
        stage: PhysicalTcpStage,
        evidence: (T?) -> String = { "" },
        check: () -> T,
    ): T {
        record { "stage=$stage result=START" }
        val value = try {
            check()
        } catch (failure: Throwable) {
            record { "stage=$stage result=FAIL error=${failure.javaClass.simpleName} ${evidence(null)}" }
            throw failure
        }
        record { "stage=$stage result=PASS ${evidence(value)}" }
        return value
    }
}

internal fun physicalTcpSnapshot(baseline: TransportSnapshot?, snapshot: TransportSnapshot?): String {
    val relation = when {
        snapshot == null || snapshot.sessionId == null || baseline?.sessionId == null -> "unknown"
        snapshot.sessionId == baseline.sessionId -> "same"
        else -> "different"
    }
    return "generation=$relation baseline=${physicalTcpCounters(baseline)} snapshot=${physicalTcpCounters(snapshot)}"
}

private fun physicalTcpCounters(value: TransportSnapshot?): String = if (value == null) {
    "unavailable"
} else {
    "[running=${value.running},finalized=${value.finalized},tunSent=${value.tunSentPackets}," +
        "tunReceived=${value.tunReceivedPackets},sent=${value.sentBytes},received=${value.receivedBytes}," +
        "connections=${value.connections},errors=${value.errors}]"
}
