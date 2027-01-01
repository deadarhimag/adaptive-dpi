package org.adaptivedpi.android

import org.adaptivedpi.android.vpn.TransportSnapshot
import java.util.UUID

internal const val SESSION_REPORT_LIMIT = 64 * 1024

internal fun echoConnectionReleased(
    sessionId: UUID,
    baseline: TransportSnapshot,
    observed: TransportSnapshot?,
): Boolean =
    baseline.sessionId == sessionId && baseline.running && !baseline.finalized &&
        baseline.connections == 0 && baseline.openedTcp == baseline.closedTcp &&
        observed?.sessionId == sessionId && observed.running && !observed.finalized &&
        observed.connections == 0 &&
        observed.openedTcp - baseline.openedTcp == 1L &&
        observed.closedTcp - baseline.closedTcp == 1L

internal fun verifyHostedSessionReport(raw: ByteArray, sessionId: UUID) {
    fun requireEvidence(confirmed: Boolean) {
        check(confirmed) { "VPN session report evidence was not confirmed" }
    }

    requireEvidence(raw.isNotEmpty() && raw.size <= SESSION_REPORT_LIMIT
        && raw.last() == '\n'.code.toByte()
        && raw.all { it == '\n'.code.toByte() || it in 32..126 })
    val lines = raw.toString(Charsets.US_ASCII).dropLast(1).split('\n')
    requireEvidence(lines.first() == "adaptive-dpi-vpn-session/2")
    val fields = mutableMapOf<String, String>()
    val fieldName = Regex("[A-Za-z][A-Za-z0-9.]*")
    for (line in lines.drop(1)) {
        val pair = line.split('=', limit = 2)
        requireEvidence(pair.size == 2 && fieldName.matches(pair[0]) && pair[0] !in fields)
        fields[pair[0]] = pair[1]
    }
    val expected = mapOf(
        "sessionId" to sessionId.toString(),
        "stageGaps" to "none",
        "terminal.status" to "OBSERVED",
        "terminal.state" to "Idle",
        "terminal.userStopAccepted" to "true",
        "terminal.tunInstalled" to "true",
        "terminal.tunClosed" to "true",
        "terminal.failure" to "none_reported",
        "terminal.cleanupIssue" to "false",
        "terminal.openCloseBalanced" to "true",
        "terminal.nativeFinalRead" to "true",
        "terminal.running" to "false",
        "terminal.finalized" to "true",
        "terminal.active" to "0",
    )
    requireEvidence(expected.all { (key, value) -> fields[key] == value })
    for (phase in listOf("baseline", "afterEcho")) {
        requireEvidence(fields["$phase.status"] == "OBSERVED" &&
            fields["$phase.running"] == "true" && fields["$phase.finalized"] == "false" &&
            fields["$phase.active"] == "0")
    }

    fun number(key: String): Long {
        val value = fields[key]?.toLongOrNull()
        check(value != null && value >= 0 && value.toString() == fields[key]) {
            "Expected an exact nonnegative session counter"
        }
        return value
    }

    val service = number("baseline.serviceStartedElapsedNanos")
    val ready = number("baseline.engineReadyElapsedNanos")
    val baselineRequest = number("baseline.requestedElapsedNanos")
    val baseline = number("baseline.sampleStartedElapsedNanos")
    val afterRequest = number("afterEcho.requestedElapsedNanos")
    val after = number("afterEcho.sampleStartedElapsedNanos")
    val shutdown = number("terminal.shutdownStartedElapsedNanos")
    val completion = number("terminal.completedElapsedNanos")
    requireEvidence(0 < service && service <= ready && ready <= baselineRequest &&
        baselineRequest < baseline && baseline < afterRequest && afterRequest < after &&
        after < shutdown && shutdown <= completion)
    requireEvidence(number("afterEcho.serviceStartedElapsedNanos") == service &&
        number("afterEcho.engineReadyElapsedNanos") == ready)

    val changes = mapOf(
        "payloadBytesSent" to 5L, "payloadBytesReceived" to 5L,
        "tcpOpened" to 1L, "tcpClosed" to 1L, "udpOpened" to 0L, "udpClosed" to 0L,
    )
    requireEvidence(changes.all { (field, delta) ->
        number("afterEcho.$field") - number("baseline.$field") == delta
    })
    for (field in listOf("tunPacketsSent", "tunPacketsReceived")) {
        requireEvidence(number("afterEcho.$field") > number("baseline.$field"))
    }
    for (protocol in listOf("tcp", "udp")) {
        val opened = protocol + "Opened"
        val closed = protocol + "Closed"
        requireEvidence(number("baseline.$opened") == number("baseline.$closed") &&
            number("terminal.$opened") == number("afterEcho.$opened") &&
            number("terminal.$closed") == number("afterEcho.$closed"))
    }
}
