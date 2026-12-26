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
        knownPolicy = KnownDnsPolicy(setOf(DnsAnswer.Refused, variant)),
    )

    @Test
    fun resolverIdentityAndAnswerIntegrityAreIndependent() {
        assertEquals(
            DnsCrossCheck(
                DnsResolverIdentity.DifferentAuthenticated("another-resolver"),
                DnsAnswerIntegrity.MATCHES_REFERENCE,
            ),
            assessDnsCrossCheck(probe, DnsProbeReply(probe, 150, witness("another-resolver"), expected), reference),
        )
        assertEquals(
            DnsCrossCheck(
                DnsResolverIdentity.ExpectedAuthenticated("configured-resolver"),
                DnsAnswerIntegrity.CONTRADICTS_CONTROLLED_REFERENCE,
            ),
            assessDnsCrossCheck(
                probe,
                DnsProbeReply(probe, 150, witness("configured-resolver"), DnsAnswer.NameDoesNotExist),
                reference,
            ),
        )
        val noExpectation = DnsProbe(null, 100L..200L)
        assertEquals(
            DnsResolverIdentity.AuthenticatedWithoutExpectation("another-resolver"),
            assessDnsCrossCheck(
                noExpectation,
                DnsProbeReply(noExpectation, 150, DnsResolverWitness(noExpectation, "another-resolver")),
                null,
            ).resolver,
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
                DnsCrossCheck(DnsResolverIdentity.InsufficientEvidence, integrity),
                assessDnsCrossCheck(probe, DnsProbeReply(probe, 150, answer = answer), reference),
            )
        }
    }

    @Test
    fun resolverPolicyRequiresIdentityThatActuallyApplies() {
        val scopedReference = reference.copy(
            knownPolicy = KnownDnsPolicy(setOf(DnsAnswer.NoData), resolverId = "configured-resolver"),
        )
        val partial = DnsProbeReply(probe, 150, answer = DnsAnswer.NoData)
        val cases = mapOf(
            null to DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE,
            "configured-resolver" to DnsAnswerIntegrity.CONSISTENT_WITH_KNOWN_POLICY,
            "another-resolver" to DnsAnswerIntegrity.CONTRADICTS_CONTROLLED_REFERENCE,
        )
        cases.forEach { (resolverId, integrity) ->
            assertEquals(
                integrity,
                assessDnsCrossCheck(probe, partial.copy(resolverWitness = resolverId?.let(::witness)), scopedReference).answer,
            )
        }
    }

    @Test
    fun incompleteOrUncontrolledEvidenceDoesNotBecomeAContradiction() {
        assertEquals(
            DnsCrossCheck(DnsResolverIdentity.InsufficientEvidence, DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE),
            assessDnsCrossCheck(probe, null, reference),
        )
        assertEquals(
            DnsCrossCheck(
                DnsResolverIdentity.ExpectedAuthenticated("configured-resolver"),
                DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE,
            ),
            assessDnsCrossCheck(probe, DnsProbeReply(probe, 150, witness("configured-resolver")), reference),
        )
        assertEquals(
            DnsCrossCheck(DnsResolverIdentity.InsufficientEvidence, DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE),
            assessDnsCrossCheck(probe, DnsProbeReply(probe, 150, answer = variant), reference = null),
        )
        assertEquals(
            DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE,
            assessDnsCrossCheck(
                probe,
                DnsProbeReply(probe, 150, answer = DnsAnswer.Refused),
                reference.copy(knownPolicy = null),
            ).answer,
        )
    }

    @Test
    fun staleOrCrossProbeDataCannotBeCompared() {
        val other = DnsProbe(probe.expectedResolverId, probe.responseWindowMillis)
        val reply = DnsProbeReply(probe, 150, witness("configured-resolver"), expected)
        assertEquals(
            DnsCrossCheck(DnsResolverIdentity.InsufficientEvidence, DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE),
            assessDnsCrossCheck(probe, reply.copy(probe = other), reference),
        )
        assertEquals(
            DnsCrossCheck(DnsResolverIdentity.InsufficientEvidence, DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE),
            assessDnsCrossCheck(probe, reply.copy(receivedAtMillis = 201), reference),
        )
        listOf(reference.copy(probe = other), reference.copy(validWindowMillis = 100L..149L)).forEach {
            assertEquals(
                DnsCrossCheck(
                    DnsResolverIdentity.ExpectedAuthenticated("configured-resolver"),
                    DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE,
                ),
                assessDnsCrossCheck(probe, reply, it),
            )
        }
    }

    @Test
    fun otherAttemptWitnessDoesNotInvalidateCurrentAnswer() {
        val other = DnsProbe(probe.expectedResolverId, probe.responseWindowMillis)
        val reply = DnsProbeReply(probe, 150, DnsResolverWitness(other, "another-resolver"), expected)

        assertEquals(
            DnsCrossCheck(DnsResolverIdentity.InsufficientEvidence, DnsAnswerIntegrity.MATCHES_REFERENCE),
            assessDnsCrossCheck(probe, reply, reference),
        )
        assertEquals(
            DnsCrossCheck(
                DnsResolverIdentity.DifferentAuthenticated("another-resolver"),
                DnsAnswerIntegrity.MATCHES_REFERENCE,
            ),
            assessDnsCrossCheck(probe, reply.copy(resolverWitness = witness("another-resolver")), reference),
        )
    }

    @Test
    fun changedRecordsNeedAReferenceButDoNotNeedResolverIdentity() {
        val changed = DnsAnswer.Records(setOf("A 192.0.2.3"))
        val reply = DnsProbeReply(probe, 150, answer = changed)
        val witnessedReply = reply.copy(resolverWitness = witness("another-resolver"))
        val otherResolver = DnsResolverIdentity.DifferentAuthenticated("another-resolver")

        assertEquals(
            DnsCrossCheck(DnsResolverIdentity.InsufficientEvidence, DnsAnswerIntegrity.CONTRADICTS_CONTROLLED_REFERENCE),
            assessDnsCrossCheck(probe, reply, reference),
        )
        assertEquals(
            DnsCrossCheck(otherResolver, DnsAnswerIntegrity.CONTRADICTS_CONTROLLED_REFERENCE),
            assessDnsCrossCheck(probe, witnessedReply, reference),
        )
        assertEquals(
            DnsCrossCheck(otherResolver, DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE),
            assessDnsCrossCheck(probe, witnessedReply, null),
        )
    }

    @Test
    fun authoritativeNameAbsenceAndNoDataAreDistinct() {
        val absent = DnsAnswer.NameDoesNotExist
        val noData = DnsAnswer.NoData

        assertEquals(
            DnsCrossCheck(
                DnsResolverIdentity.ExpectedAuthenticated("configured-resolver"),
                DnsAnswerIntegrity.MATCHES_REFERENCE,
            ),
            assessDnsCrossCheck(
                probe,
                DnsProbeReply(probe, 150, witness("configured-resolver"), absent),
                reference.copy(expectedAnswer = absent),
            ),
        )
        val existingReference = reference.copy(expectedAnswer = noData)
        assertEquals(
            DnsAnswerIntegrity.MATCHES_REFERENCE,
            assessDnsCrossCheck(probe, DnsProbeReply(probe, 150, answer = noData), existingReference).answer,
        )
        assertEquals(
            DnsAnswerIntegrity.CONTRADICTS_CONTROLLED_REFERENCE,
            assessDnsCrossCheck(probe, DnsProbeReply(probe, 150, answer = absent), existingReference).answer,
        )
        assertEquals(
            DnsCrossCheck(DnsResolverIdentity.InsufficientEvidence, DnsAnswerIntegrity.CONTRADICTS_CONTROLLED_REFERENCE),
            assessDnsCrossCheck(probe, DnsProbeReply(probe, 150, answer = absent), reference),
        )
    }

    @Test
    fun differentResolversCanReturnDifferentAllowedAnswers() {
        val firstReply = DnsProbeReply(probe, 150, witness("configured-resolver"), expected)
        val second = DnsProbe("other-resolver", probe.responseWindowMillis)
        val secondReply = DnsProbeReply(second, 150, answer = variant)

        assertEquals(
            DnsCrossCheck(
                DnsResolverIdentity.ExpectedAuthenticated("configured-resolver"),
                DnsAnswerIntegrity.MATCHES_REFERENCE,
            ),
            assessDnsCrossCheck(probe, firstReply, reference),
        )
        assertEquals(
            DnsCrossCheck(DnsResolverIdentity.InsufficientEvidence, DnsAnswerIntegrity.ALLOWED_VARIATION),
            assessDnsCrossCheck(second, secondReply, reference.copy(probe = second)),
        )
    }

    @Test
    fun resolverAgreementDoesNotReplaceAnIndependentReference() {
        val changed = DnsAnswer.Records(setOf("A 203.0.113.70"))
        val unknown = DnsCrossCheck(DnsResolverIdentity.InsufficientEvidence, DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE)
        val contradiction = unknown.copy(answer = DnsAnswerIntegrity.CONTRADICTS_CONTROLLED_REFERENCE)

        for (target in listOf("r-a", "r-b", "r-c")) {
            val attempt = DnsProbe(target, probe.responseWindowMillis)
            val reply = DnsProbeReply(attempt, 150, answer = changed)
            assertEquals(contradiction, assessDnsCrossCheck(attempt, reply, reference.copy(probe = attempt)))
            assertEquals(unknown, assessDnsCrossCheck(attempt, reply, null))
        }
        val different = DnsProbe("r-d", probe.responseWindowMillis)
        assertEquals(unknown, assessDnsCrossCheck(different, DnsProbeReply(different, 150, answer = expected), null))
    }

    private fun witness(resolverId: String) = DnsResolverWitness(probe, resolverId)
}
