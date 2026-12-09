package research.platform

import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

private val target = ResourceKey(1)
private val other = ResourceKey(2)
private val app = AppKey(1)
private val otherApp = AppKey(2)

private fun state(snapshots: Int = 3, limit: Int = 3) =
    PlatformState(PreparedCatalog(1, setOf(target)), UserPolicy(true), limit, snapshots)

private fun open(s: PlatformState, slot: Int): Lease =
    checkNotNull(s.admit(slot, s.status().networkEpoch)).also { check(s.activate(it)) }

private fun release(s: PlatformState, lease: Lease) {
    check(s.beginClose(lease))
    check(s.confirmReleased(lease))
}

private val cases = linkedMapOf<String, () -> Unit>(
    "prepared-inputs-are-copied" to {
        val rules = mutableSetOf(target)
        val exceptions = mutableSetOf(other)
        val catalog = PreparedCatalog(1, rules)
        val policy = UserPolicy(true, appExceptions = mapOf(app to exceptions))
        rules.clear()
        exceptions.clear()
        check(catalog.match(target) == CatalogMatch.CONFIRMED_BLOCK)
        check(policy.decide(app, other, CatalogMatch.CONFIRMED_BLOCK) == FilterDecision.ALLOW)
    },
    "settings-and-exceptions" to {
        val enabled = UserPolicy(true, mapOf(otherApp to FilterOverride.DISABLED),
            setOf(other), mapOf(app to setOf(target)))
        check(enabled.decide(null, target, CatalogMatch.CONFIRMED_BLOCK) == FilterDecision.LOCAL_BLOCK)
        check(enabled.decide(app, target, CatalogMatch.CONFIRMED_BLOCK) == FilterDecision.ALLOW)
        check(enabled.decide(null, other, CatalogMatch.CONFIRMED_BLOCK) == FilterDecision.ALLOW)
        check(enabled.decide(otherApp, target, CatalogMatch.CONFIRMED_BLOCK) == FilterDecision.ALLOW)
        check(enabled.decide(null, null, CatalogMatch.CONFIRMED_BLOCK) == FilterDecision.ALLOW)
        check(enabled.decide(null, target, CatalogMatch.UNKNOWN_OR_AMBIGUOUS) == FilterDecision.ALLOW)
        check(UserPolicy(false).decide(app, target, CatalogMatch.CONFIRMED_BLOCK) == FilterDecision.ALLOW)
    },
    "catalog-and-policy-snapshot" to {
        val s = state()
        val original = open(s, 1)
        check(s.publishCatalog(0, PreparedCatalog(2, setOf(other))) == Publication.APPLIED)
        check(s.publishPolicy(1, UserPolicy(true, globalExceptions = setOf(other))) == Publication.APPLIED)
        val current = open(s, 2)
        check(s.decide(original, null, target) == FilterDecision.LOCAL_BLOCK)
        check(s.decide(original, null, other) == FilterDecision.ALLOW)
        check(s.decide(current, null, target) == FilterDecision.ALLOW)
        check(s.decide(current, null, other) == FilterDecision.ALLOW)
    },
    "stale-publication-preserves-active" to {
        val s = state()
        check(s.publishPolicy(0, UserPolicy(false)) == Publication.APPLIED)
        val before = s.status()
        check(s.publishCatalog(0, PreparedCatalog(2, setOf(other))) == Publication.STALE)
        check(s.publishPolicy(0, UserPolicy(true)) == Publication.STALE)
        check(s.status() == before)
        check(s.decide(open(s, 0), null, target) == FilterDecision.ALLOW)
    },
    "restore-does-not-reset-watermark-or-policy" to {
        val s = state()
        check(s.restorePrevious(0) == Publication.NO_FALLBACK)
        check(s.publishCatalog(0, PreparedCatalog(3, setOf(other))) == Publication.APPLIED)
        check(s.publishPolicy(1, UserPolicy(true, globalExceptions = setOf(target))) == Publication.APPLIED)
        check(s.restorePrevious(2) == Publication.APPLIED)
        check(s.status().catalogVersion == 1L && s.status().highWater == 3L)
        check(s.decide(open(s, 0), null, target) == FilterDecision.ALLOW)
        check(s.publishCatalog(3, PreparedCatalog(2, setOf(other))) == Publication.VERSION_REJECTED)
        check(s.publishCatalog(3, PreparedCatalog(4, setOf(other))) == Publication.APPLIED)
    },
    "snapshot-budget-and-confirmation" to {
        val s = state(snapshots = 2)
        val first = open(s, 0)
        check(s.publishCatalog(0, PreparedCatalog(2, setOf(other))) == Publication.APPLIED)
        val next = open(s, 1)
        check(s.beginClose(first))
        check(s.publishPolicy(1, UserPolicy(false)) == Publication.APPLIED)
        val before = s.status()
        check(s.publishCatalog(2, PreparedCatalog(3, emptySet())) == Publication.BUDGET_EXCEEDED)
        check(s.restorePrevious(2) == Publication.BUDGET_EXCEEDED)
        check(s.status() == before)
        check(s.confirmReleased(first))
        check(s.publishCatalog(2, PreparedCatalog(3, emptySet())) == Publication.APPLIED)
        check(s.decide(next, null, other) == FilterDecision.ALLOW)
    },
    "pinned-lease-across-publication" to {
        val s = state()
        val previous = open(s, 1)
        val pool = Executors.newSingleThreadExecutor()
        val entered = CountDownLatch(1)
        val proceed = CountDownLatch(1)
        try {
            val result = pool.submit<FilterDecision?> {
                entered.countDown()
                check(proceed.await(5, TimeUnit.SECONDS))
                s.decide(previous, null, target)
            }
            check(entered.await(5, TimeUnit.SECONDS))
            check(s.publishCatalog(0, PreparedCatalog(2, setOf(other))) == Publication.APPLIED)
            check(s.decide(open(s, 2), null, target) == FilterDecision.ALLOW)
            proceed.countDown()
            check(result.get(5, TimeUnit.SECONDS) == FilterDecision.LOCAL_BLOCK)
        } finally {
            proceed.countDown()
            pool.shutdownNow()
            check(pool.awaitTermination(5, TimeUnit.SECONDS))
        }
    },
    "concurrent-writers-only-one-applies" to {
        val s = state()
        val pool = Executors.newFixedThreadPool(2)
        val ready = CountDownLatch(2)
        val go = CountDownLatch(1)
        try {
            val jobs = (2L..3L).map { version ->
                pool.submit<Publication> {
                    ready.countDown()
                    check(go.await(5, TimeUnit.SECONDS))
                    s.publishCatalog(0, PreparedCatalog(version, setOf(ResourceKey(version.toInt()))))
                }
            }
            check(ready.await(5, TimeUnit.SECONDS))
            go.countDown()
            val outcomes = jobs.map { it.get(5, TimeUnit.SECONDS) }
            check(outcomes.toSet() == setOf(Publication.APPLIED, Publication.STALE))
            val winner = outcomes.indexOf(Publication.APPLIED) + 2L
            check(s.status().catalogVersion == winner && s.status().highWater == winner && s.status().generation == 1L)
            check(s.decide(open(s, 0), null, ResourceKey(winner.toInt())) == FilterDecision.LOCAL_BLOCK)
        } finally {
            go.countDown()
            pool.shutdownNow()
            check(pool.awaitTermination(5, TimeUnit.SECONDS))
        }
    },
    "exact-owner-and-reuse" to {
        val s = state(limit = 1)
        val own = open(s, 0)
        check(!s.beginClose(open(state(), 0)))
        check(!s.confirmReleased(own))
        check(s.beginClose(own))
        check(s.decide(own, null, target) == null)
        check(s.admit(1, 0) == null)
        check(s.confirmReleased(own))
        val next = open(s, 0)
        check(!s.beginClose(own) && !s.confirmReleased(own))
        check(s.decide(next, null, target) == FilterDecision.LOCAL_BLOCK)
    },
    "cancel-during-preparation" to {
        val s = state(limit = 1)
        val lease = checkNotNull(s.admit(0, 0))
        check(s.decide(lease, null, target) == null)
        check(s.beginClose(lease))
        check(!s.activate(lease))
        check(s.admit(1, 0) == null)
        check(s.confirmReleased(lease))
        release(s, open(s, 0))
        check(s.status().occupied == 0)
    },
    "network-change-retires-old-lease" to {
        val s = state(limit = 1)
        val old = open(s, 0)
        check(s.changeNetwork() == 1L)
        check(s.decide(old, null, target) == null)
        check(s.admit(1, 0) == null && s.admit(1, 1) == null)
        check(s.confirmReleased(old))
        check(s.admit(0, 0) == null)
        check(s.decide(open(s, 0), null, target) == FilterDecision.LOCAL_BLOCK)
    },
    "rotation-overlap-and-revocation" to {
        val watermark = TrustedWatermark(7, 2)
        val oldKey = AuthenticatedCatalog(8, 11)
        val nextKey = AuthenticatedCatalog(8, 12)
        val overlap = CatalogAdmissionPolicy(2, setOf(11, 12))
        check(overlap.evaluate(oldKey, watermark) == UpdateAdmission.ELIGIBLE)
        check(overlap.evaluate(nextKey, watermark) == UpdateAdmission.ELIGIBLE)
        val current = CatalogAdmissionPolicy(3, setOf(12))
        check(current.evaluate(oldKey, TrustedWatermark(7, 3)) == UpdateAdmission.KEY_REJECTED)
        check(current.evaluate(nextKey, TrustedWatermark(7, 3)) == UpdateAdmission.ELIGIBLE)
        check(overlap.evaluate(oldKey, TrustedWatermark(7, 3)) == UpdateAdmission.STALE_TRUST)
    },
    "trusted-remote-floor-after-local-restore" to {
        val local = state()
        check(local.publishCatalog(0, PreparedCatalog(5, setOf(other))) == Publication.APPLIED)
        check(local.restorePrevious(1) == Publication.APPLIED)
        check(local.status().catalogVersion == 1L)
        val current = CatalogAdmissionPolicy(3, setOf(11))
        val trusted = TrustedWatermark(5, 3)
        check(current.evaluate(AuthenticatedCatalog(4, 11), trusted) == UpdateAdmission.DOWNGRADE)
        check(current.evaluate(AuthenticatedCatalog(5, 11), trusted) == UpdateAdmission.DOWNGRADE)
        check(current.evaluate(AuthenticatedCatalog(6, 11), trusted) == UpdateAdmission.ELIGIBLE)
        check(current.evaluate(AuthenticatedCatalog(6, 11), null) == UpdateAdmission.TRUST_UNAVAILABLE)
        check(current.evaluate(AuthenticatedCatalog(6, 11), TrustedWatermark(0, 3)) == UpdateAdmission.TRUST_UNAVAILABLE)
        val reinstated = TrustedWatermark(5, 3)
        check(current.evaluate(AuthenticatedCatalog(5, 11), reinstated) == UpdateAdmission.DOWNGRADE)
        check(current.evaluate(AuthenticatedCatalog(6, 11), reinstated) == UpdateAdmission.ELIGIBLE)
        check(CatalogAdmissionPolicy(2, setOf(11)).evaluate(AuthenticatedCatalog(9, 11), reinstated)
            == UpdateAdmission.STALE_TRUST)
        check(local.decide(open(local, 0), null, target) == FilterDecision.LOCAL_BLOCK)
    },
    "catalog-activation-rechecks-trust-and-floor" to {
        val prepared = AuthenticatedCatalog(8, 11)
        val overlap = CatalogAdmissionPolicy(2, setOf(11, 12))
        val latest = CatalogAdmissionPolicy(3, setOf(12))
        check(overlap.evaluate(prepared, TrustedWatermark(7, 2)) == UpdateAdmission.ELIGIBLE)
        check(recheckCatalogActivation(prepared, latest, TrustedWatermark(7, 3), false) == UpdateAdmission.KEY_REJECTED)
        check(recheckCatalogActivation(prepared, overlap, TrustedWatermark(8, 2), false) == UpdateAdmission.DOWNGRADE)
        check(recheckCatalogActivation(prepared, null, TrustedWatermark(7, 2), false) == UpdateAdmission.TRUST_UNAVAILABLE)
        check(recheckCatalogActivation(prepared, overlap, TrustedWatermark(7, 2), true) == null)
        check(recheckCatalogActivation(prepared, overlap, TrustedWatermark(7, 2), false) == UpdateAdmission.ELIGIBLE)
    },
    "policy-change-invalidates-pending-decisions" to {
        val s = state()
        val lease = open(s, 0)
        val original = checkNotNull(s.prepareDecision(lease, app, target))
        check(original.outcome == FilterDecision.LOCAL_BLOCK)
        val updates = listOf(
            UserPolicy(false), UserPolicy(true, mapOf(app to FilterOverride.DISABLED)),
            UserPolicy(true, appExceptions = mapOf(app to setOf(target))),
            UserPolicy(true, disabledCategories = setOf(CatalogCategory.ADS)),
            UserPolicy(true, globalExceptions = setOf(target)),
        )
        var old = original
        for ((index, policy) in updates.withIndex()) {
            check(s.publishPolicy(index.toLong(), policy) == Publication.APPLIED)
            check(s.applyDecision(old) == null)
            old = checkNotNull(s.prepareDecision(lease, app, target))
            check(old.outcome == FilterDecision.ALLOW)
        }
        check(s.applyDecision(old) == AppliedPolicy(FilterDecision.ALLOW, null))
        check(s.applyDecision(old) == null)
    },
    "apply-fences-owner-and-keeps-local-refusal-local" to {
        val s = state()
        val old = open(s, 0)
        val pending = checkNotNull(s.prepareDecision(old, app, target))
        val current = checkNotNull(s.prepareDecision(old, app, target))
        check(s.applyDecision(pending) == null)
        val applied = checkNotNull(s.applyDecision(current))
        val passiveEvents = mutableListOf<DiagnosticKind>()
        var activeCalls = 0
        fun consume(kind: DiagnosticKind) = when (analysisDisposition(kind)) {
            AnalysisDisposition.LOCAL_ONLY -> { passiveEvents.add(kind); Unit }
            AnalysisDisposition.NEEDS_NETWORK_EVIDENCE -> { activeCalls++; Unit }
            AnalysisDisposition.IGNORE -> Unit
        }
        applied.diagnostic?.let(::consume)
        check(passiveEvents == listOf(DiagnosticKind.LOCAL_POLICY) && activeCalls == 0)
        consume(DiagnosticKind.NETWORK_FAILURE)
        check(activeCalls == 1)
        val cancelled = checkNotNull(s.prepareDecision(old, app, target))
        release(s, old)
        check(s.applyDecision(cancelled) == null)
        val renewed = open(s, 0)
        val fromOldNetwork = checkNotNull(s.prepareDecision(renewed, app, target))
        s.changeNetwork()
        check(s.applyDecision(fromOldNetwork) == null)
    },
    "offer-is-bounded-and-typed" to {
        val events = DiagnosticQueue(2)
        check(events.offer(DiagnosticKind.LOCAL_POLICY) == OfferResult.ACCEPTED)
        check(events.offer(DiagnosticKind.CANCELLED) == OfferResult.ACCEPTED)
        check(events.offer(DiagnosticKind.NETWORK_FAILURE) == OfferResult.FULL)
        check(events.poll() == DiagnosticKind.LOCAL_POLICY)
        check(events.offer(DiagnosticKind.UNKNOWN) == OfferResult.ACCEPTED)
        check(events.poll() == DiagnosticKind.CANCELLED)
        check(events.poll() == DiagnosticKind.UNKNOWN && events.poll() == null)
    },
    "consumer-stall-and-failure-are-outside-producer" to {
        val events = DiagnosticQueue(1)
        val pool = Executors.newSingleThreadExecutor()
        val inConsumer = CountDownLatch(1)
        val proceed = CountDownLatch(1)
        check(events.offer(DiagnosticKind.UNKNOWN) == OfferResult.ACCEPTED)
        try {
            val result = pool.submit<Throwable?> {
                runCatching {
                    check(events.poll() == DiagnosticKind.UNKNOWN)
                    inConsumer.countDown()
                    check(proceed.await(5, TimeUnit.SECONDS))
                    error("controlled failure")
                }.exceptionOrNull()
            }
            check(inConsumer.await(5, TimeUnit.SECONDS))
            val s = state()
            check(events.offer(DiagnosticKind.LOCAL_POLICY) == OfferResult.ACCEPTED)
            check(events.offer(DiagnosticKind.NETWORK_FAILURE) == OfferResult.FULL)
            check(s.decide(open(s, 0), null, target) == FilterDecision.LOCAL_BLOCK)
            proceed.countDown()
            check(result.get(5, TimeUnit.SECONDS)?.message == "controlled failure")
            check(events.poll() == DiagnosticKind.LOCAL_POLICY)
        } finally {
            proceed.countDown()
            pool.shutdownNow()
            check(pool.awaitTermination(5, TimeUnit.SECONDS))
        }
    },
)

fun main() {
    cases.forEach { (name, exercise) ->
        try {
            exercise()
        } catch (failure: Throwable) {
            println("CASE\t$name\tfail")
            throw failure
        }
        println("CASE\t$name\tpass")
    }
}
