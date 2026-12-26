package org.adaptivedpi.android.engine.dns

import org.junit.Assert.assertEquals
import org.junit.Test

class DnsCrossCheckTest {
    private val probe = DnsProbe("configured-resolver", 100L..200L)
    private val expected = DnsAnswer.Records(setOf("A 192.0.2.1"))
    private val variant = DnsAnswer.Records(setOf("A 192.0.2.2"))
    private val reference = ControlledDnsReference(
        probe,
        120L..180L,
        expected,
        allowedVariants = setOf(variant),
        knownPolicyAnswers = setOf(DnsAnswer.Refused),
    )

    @Test
    fun resolverIdentityAndAnswerIntegrityAreIndependent() {
        assertEquals(
            DnsCrossCheck(DnsResolverIdentity.DIFFERENT_AUTHENTICATED, DnsAnswerIntegrity.MATCHES_REFERENCE),
            assessDnsCrossCheck(probe, DnsProbeReply(probe, 150, "another-resolver", expected), reference),
        )
        assertEquals(
            DnsCrossCheck(
                DnsResolverIdentity.EXPECTED_AUTHENTICATED,
                DnsAnswerIntegrity.CONTRADICTS_CONTROLLED_REFERENCE,
            ),
            assessDnsCrossCheck(
                probe,
                DnsProbeReply(probe, 150, "configured-resolver", DnsAnswer.NameDoesNotExist),
                reference,
            ),
        )
    }

    @Test
    fun variantsAndKnownPolicyHaveSeparateVerdicts() {
        val cases = mapOf(
            variant to DnsAnswerIntegrity.ALLOWED_VARIATION,
            DnsAnswer.Refused to DnsAnswerIntegrity.CONSISTENT_WITH_KNOWN_POLICY,
            DnsAnswer.NoData to DnsAnswerIntegrity.CONTRADICTS_CONTROLLED_REFERENCE,
        )
        cases.forEach { (answer, integrity) ->
            assertEquals(
                DnsCrossCheck(DnsResolverIdentity.INSUFFICIENT_EVIDENCE, integrity),
                assessDnsCrossCheck(probe, DnsProbeReply(probe, 150, answer = answer), reference),
            )
        }
    }

    @Test
    fun incompleteOrUncontrolledEvidenceDoesNotBecomeAContradiction() {
        assertEquals(
            DnsCrossCheck(DnsResolverIdentity.INSUFFICIENT_EVIDENCE, DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE),
            assessDnsCrossCheck(probe, null, reference),
        )
        assertEquals(
            DnsCrossCheck(DnsResolverIdentity.EXPECTED_AUTHENTICATED, DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE),
            assessDnsCrossCheck(probe, DnsProbeReply(probe, 150, "configured-resolver"), reference),
        )
        assertEquals(
            DnsCrossCheck(DnsResolverIdentity.INSUFFICIENT_EVIDENCE, DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE),
            assessDnsCrossCheck(probe, DnsProbeReply(probe, 150, answer = variant), reference = null),
        )
        assertEquals(
            DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE,
            assessDnsCrossCheck(
                probe,
                DnsProbeReply(probe, 150, answer = DnsAnswer.Refused),
                reference.copy(knownPolicyAnswers = emptySet()),
            ).answer,
        )
    }

    @Test
    fun staleOrCrossProbeDataCannotBeCompared() {
        val other = DnsProbe(probe.expectedResolverId, probe.responseWindowMillis)
        val reply = DnsProbeReply(probe, 150, "configured-resolver", expected)
        assertEquals(
            DnsCrossCheck(DnsResolverIdentity.INSUFFICIENT_EVIDENCE, DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE),
            assessDnsCrossCheck(probe, reply.copy(probe = other), reference),
        )
        assertEquals(
            DnsCrossCheck(DnsResolverIdentity.INSUFFICIENT_EVIDENCE, DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE),
            assessDnsCrossCheck(probe, reply.copy(receivedAtMillis = 201), reference),
        )
        listOf(reference.copy(probe = other), reference.copy(validWindowMillis = 100L..149L)).forEach {
            assertEquals(
                DnsCrossCheck(DnsResolverIdentity.EXPECTED_AUTHENTICATED, DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE),
                assessDnsCrossCheck(probe, reply, it),
            )
        }
    }
}
