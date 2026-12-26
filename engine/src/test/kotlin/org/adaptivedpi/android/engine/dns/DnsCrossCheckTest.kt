package org.adaptivedpi.android.engine.dns

import org.junit.Assert.assertEquals
import org.junit.Test

class DnsCrossCheckTest {
    private val stableContext = EffectiveDnsContext()
    private val probe = DnsProbe("configured-resolver", 100L..200L, stableContext)
    private val expected = DnsAnswer.Records(setOf("A 192.0.2.1"))
    private val variant = DnsAnswer.Records(setOf("A 192.0.2.2"))
    private val reference = ControlledDnsReference(
        probe,
        stableContext,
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
            assessStable(probe, DnsProbeReply(probe, 150, stableContext, witness("another-resolver"), expected), reference),
        )
        assertEquals(
            DnsCrossCheck(
                DnsResolverIdentity.ExpectedAuthenticated("configured-resolver"),
                DnsAnswerIntegrity.CONTRADICTS_CONTROLLED_REFERENCE,
            ),
            assessStable(
                probe,
                DnsProbeReply(probe, 150, stableContext, witness("configured-resolver"), DnsAnswer.NameDoesNotExist),
                reference,
            ),
        )
        val noExpectation = DnsProbe(null, 100L..200L, stableContext)
        assertEquals(
            DnsResolverIdentity.AuthenticatedWithoutExpectation("another-resolver"),
            assessStable(
                noExpectation,
                DnsProbeReply(noExpectation, 150, stableContext, DnsResolverWitness(noExpectation, "another-resolver")),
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
                assessStable(probe, DnsProbeReply(probe, 150, stableContext, answer = answer), reference),
            )
        }
    }

    @Test
    fun resolverPolicyRequiresIdentityThatActuallyApplies() {
        val scopedReference = reference.copy(
            knownPolicy = KnownDnsPolicy(setOf(DnsAnswer.NoData), resolverId = "configured-resolver"),
        )
        val partial = DnsProbeReply(probe, 150, stableContext, answer = DnsAnswer.NoData)
        val cases = mapOf(
            null to DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE,
            "configured-resolver" to DnsAnswerIntegrity.CONSISTENT_WITH_KNOWN_POLICY,
            "another-resolver" to DnsAnswerIntegrity.CONTRADICTS_CONTROLLED_REFERENCE,
        )
        cases.forEach { (resolverId, integrity) ->
            assertEquals(
                integrity,
                assessStable(probe, partial.copy(resolverWitness = resolverId?.let(::witness)), scopedReference).answer,
            )
        }
    }

    @Test
    fun incompleteOrUncontrolledEvidenceDoesNotBecomeAContradiction() {
        assertEquals(
            DnsCrossCheck(DnsResolverIdentity.InsufficientEvidence, DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE),
            assessStable(probe, null, reference),
        )
        assertEquals(
            DnsCrossCheck(
                DnsResolverIdentity.ExpectedAuthenticated("configured-resolver"),
                DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE,
            ),
            assessStable(probe, DnsProbeReply(probe, 150, stableContext, witness("configured-resolver")), reference),
        )
        assertEquals(
            DnsCrossCheck(DnsResolverIdentity.InsufficientEvidence, DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE),
            assessStable(probe, DnsProbeReply(probe, 150, stableContext, answer = variant), reference = null),
        )
        assertEquals(
            DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE,
            assessStable(
                probe,
                DnsProbeReply(probe, 150, stableContext, answer = DnsAnswer.Refused),
                reference.copy(knownPolicy = null),
            ).answer,
        )
    }

    @Test
    fun staleOrCrossProbeDataCannotBeCompared() {
        val other = DnsProbe(probe.expectedResolverId, probe.responseWindowMillis, stableContext)
        val reply = DnsProbeReply(probe, 150, stableContext, witness("configured-resolver"), expected)
        assertEquals(
            DnsCrossCheck(DnsResolverIdentity.InsufficientEvidence, DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE),
            assessStable(probe, reply.copy(probe = other), reference),
        )
        assertEquals(
            DnsCrossCheck(DnsResolverIdentity.InsufficientEvidence, DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE),
            assessStable(probe, reply.copy(receivedAtMillis = 201), reference),
        )
        listOf(reference.copy(probe = other), reference.copy(validWindowMillis = 100L..149L)).forEach {
            assertEquals(
                DnsCrossCheck(
                    DnsResolverIdentity.ExpectedAuthenticated("configured-resolver"),
                    DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE,
                ),
                assessStable(probe, reply, it),
            )
        }
    }

    @Test
    fun otherAttemptWitnessDoesNotInvalidateCurrentAnswer() {
        val other = DnsProbe(probe.expectedResolverId, probe.responseWindowMillis, stableContext)
        val reply = DnsProbeReply(probe, 150, stableContext, DnsResolverWitness(other, "another-resolver"), expected)

        assertEquals(
            DnsCrossCheck(DnsResolverIdentity.InsufficientEvidence, DnsAnswerIntegrity.MATCHES_REFERENCE),
            assessStable(probe, reply, reference),
        )
        assertEquals(
            DnsCrossCheck(
                DnsResolverIdentity.DifferentAuthenticated("another-resolver"),
                DnsAnswerIntegrity.MATCHES_REFERENCE,
            ),
            assessStable(probe, reply.copy(resolverWitness = witness("another-resolver")), reference),
        )
    }

    @Test
    fun changedRecordsNeedAReferenceButDoNotNeedResolverIdentity() {
        val changed = DnsAnswer.Records(setOf("A 192.0.2.3"))
        val reply = DnsProbeReply(probe, 150, stableContext, answer = changed)
        val witnessedReply = reply.copy(resolverWitness = witness("another-resolver"))
        val otherResolver = DnsResolverIdentity.DifferentAuthenticated("another-resolver")

        assertEquals(
            DnsCrossCheck(DnsResolverIdentity.InsufficientEvidence, DnsAnswerIntegrity.CONTRADICTS_CONTROLLED_REFERENCE),
            assessStable(probe, reply, reference),
        )
        assertEquals(
            DnsCrossCheck(otherResolver, DnsAnswerIntegrity.CONTRADICTS_CONTROLLED_REFERENCE),
            assessStable(probe, witnessedReply, reference),
        )
        assertEquals(
            DnsCrossCheck(otherResolver, DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE),
            assessStable(probe, witnessedReply, null),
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
            assessStable(
                probe,
                DnsProbeReply(probe, 150, stableContext, witness("configured-resolver"), absent),
                reference.copy(expectedAnswer = absent),
            ),
        )
        val existingReference = reference.copy(expectedAnswer = noData)
        assertEquals(
            DnsAnswerIntegrity.MATCHES_REFERENCE,
            assessStable(probe, DnsProbeReply(probe, 150, stableContext, answer = noData), existingReference).answer,
        )
        assertEquals(
            DnsAnswerIntegrity.CONTRADICTS_CONTROLLED_REFERENCE,
            assessStable(probe, DnsProbeReply(probe, 150, stableContext, answer = absent), existingReference).answer,
        )
        assertEquals(
            DnsCrossCheck(DnsResolverIdentity.InsufficientEvidence, DnsAnswerIntegrity.CONTRADICTS_CONTROLLED_REFERENCE),
            assessStable(probe, DnsProbeReply(probe, 150, stableContext, answer = absent), reference),
        )
    }

    @Test
    fun differentResolversCanReturnDifferentAllowedAnswers() {
        val firstReply = DnsProbeReply(probe, 150, stableContext, witness("configured-resolver"), expected)
        val second = DnsProbe("other-resolver", probe.responseWindowMillis, stableContext)
        val secondReply = DnsProbeReply(second, 150, stableContext, answer = variant)

        assertEquals(
            DnsCrossCheck(
                DnsResolverIdentity.ExpectedAuthenticated("configured-resolver"),
                DnsAnswerIntegrity.MATCHES_REFERENCE,
            ),
            assessStable(probe, firstReply, reference),
        )
        assertEquals(
            DnsCrossCheck(DnsResolverIdentity.InsufficientEvidence, DnsAnswerIntegrity.ALLOWED_VARIATION),
            assessStable(second, secondReply, reference.copy(probe = second)),
        )
    }

    @Test
    fun resolverAgreementDoesNotReplaceAnIndependentReference() {
        val changed = DnsAnswer.Records(setOf("A 203.0.113.70"))
        val unknown = DnsCrossCheck(DnsResolverIdentity.InsufficientEvidence, DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE)
        val contradiction = unknown.copy(answer = DnsAnswerIntegrity.CONTRADICTS_CONTROLLED_REFERENCE)

        for (target in listOf("r-a", "r-b", "r-c")) {
            val attempt = DnsProbe(target, probe.responseWindowMillis, stableContext)
            val reply = DnsProbeReply(attempt, 150, stableContext, answer = changed)
            assertEquals(contradiction, assessStable(attempt, reply, reference.copy(probe = attempt)))
            assertEquals(unknown, assessStable(attempt, reply, null))
        }
        val different = DnsProbe("r-d", probe.responseWindowMillis, stableContext)
        assertEquals(unknown, assessStable(different, DnsProbeReply(different, 150, stableContext, answer = expected), null))
    }

    @Test
    fun qualifiedContextMustRemainCurrentThroughReplyAndReference() {
        val oldContext = EffectiveDnsContext()
        val oldProbe = DnsProbe("configured-resolver", 100L..200L, oldContext)
        val oldReference = ControlledDnsReference(oldProbe, oldContext, 120L..180L, expected)
        val resolver = DnsResolverIdentity.ExpectedAuthenticated("configured-resolver")
        val unknown = DnsCrossCheck(DnsResolverIdentity.InsufficientEvidence, DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE)

        val oldWitness = DnsResolverWitness(oldProbe, "configured-resolver")
        for (answer in listOf(expected, DnsAnswer.NoData)) {
            val oldReply = DnsProbeReply(oldProbe, 150, oldContext, oldWitness, answer)
            assertEquals(unknown, assessDnsCrossCheck(oldProbe, oldReply, oldReference, stableContext))
            assertEquals(
                unknown,
                assessDnsCrossCheck(oldProbe, oldReply.copy(contextAtCompletion = stableContext), oldReference, stableContext),
            )
        }

        val pendingProbe = DnsProbe("configured-resolver", 100L..200L, contextAtIssue = null)
        val pendingReply = DnsProbeReply(
            pendingProbe, 150, stableContext, DnsResolverWitness(pendingProbe, "configured-resolver"), expected,
        )
        assertEquals(
            unknown,
            assessDnsCrossCheck(pendingProbe, pendingReply, reference.copy(probe = pendingProbe), stableContext),
        )

        val fresh = DnsProbeReply(probe, 150, stableContext, witness("configured-resolver"), expected)
        assertEquals(DnsCrossCheck(resolver, DnsAnswerIntegrity.MATCHES_REFERENCE),
            assessDnsCrossCheck(probe, fresh, reference, stableContext))
        assertEquals(unknown, assessDnsCrossCheck(probe, fresh, reference, currentContext = null))
        for (context in listOf(oldContext, null)) {
            val staleReply = fresh.copy(contextAtCompletion = context)
            assertEquals(unknown, assessDnsCrossCheck(probe, staleReply, reference, stableContext))
        }
        val staleReference = reference.copy(context = oldContext)
        for (answer in listOf(expected, DnsAnswer.NoData)) {
            assertEquals(
                DnsCrossCheck(resolver, DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE),
                assessDnsCrossCheck(probe, fresh.copy(answer = answer), staleReference, stableContext),
            )
        }
    }

    private fun assessStable(probe: DnsProbe, reply: DnsProbeReply?, reference: ControlledDnsReference?) =
        assessDnsCrossCheck(probe, reply, reference, stableContext)

    private fun witness(resolverId: String) = DnsResolverWitness(probe, resolverId)
}
