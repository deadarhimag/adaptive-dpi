package research.platform

import java.util.concurrent.locks.ReentrantLock
import kotlin.concurrent.withLock

internal enum class CatalogMatch { CONFIRMED_BLOCK, UNKNOWN_OR_AMBIGUOUS }
internal enum class CatalogCategory { ADS, METRICS }
internal enum class FilterDecision { ALLOW, LOCAL_BLOCK }
internal enum class FilterOverride { INHERIT, DISABLED }

internal data class ResourceKey(val value: Int)
internal data class AppKey(val value: Int)

internal class UserPolicy(
    private val enabled: Boolean,
    overrides: Map<AppKey, FilterOverride> = emptyMap(),
    globalExceptions: Set<ResourceKey> = emptySet(),
    appExceptions: Map<AppKey, Set<ResourceKey>> = emptyMap(),
    disabledCategories: Set<CatalogCategory> = emptySet(),
) {
    private val disabledCategories = disabledCategories.toSet()
    private val overrides = overrides.toMap()
    private val globalExceptions = globalExceptions.toSet()
    private val appExceptions = appExceptions.mapValues { (_, keys) -> keys.toSet() }

    fun decide(app: AppKey?, resource: ResourceKey?, match: CatalogMatch, category: CatalogCategory = CatalogCategory.ADS): FilterDecision {
        val excepted = resource != null &&
            (resource in globalExceptions || appExceptions[app]?.contains(resource) == true)
        return if (enabled && overrides[app] != FilterOverride.DISABLED && !excepted &&
            resource != null && match == CatalogMatch.CONFIRMED_BLOCK && category !in disabledCategories
        ) FilterDecision.LOCAL_BLOCK else FilterDecision.ALLOW
    }
}

internal class PreparedCatalog(val version: Long, blocked: Set<ResourceKey>,
                               categories: Map<ResourceKey, CatalogCategory> = emptyMap()) {
    init { require(version > 0) }
    private val blocked = blocked.toSet()
    private val categories = categories.toMap()
    fun category(resource: ResourceKey?) = categories[resource] ?: CatalogCategory.ADS

    fun match(resource: ResourceKey?): CatalogMatch =
        if (resource in blocked) CatalogMatch.CONFIRMED_BLOCK else CatalogMatch.UNKNOWN_OR_AMBIGUOUS
}

internal enum class Phase { OPENING, ACTIVE, CLOSING }
internal enum class Publication { APPLIED, STALE, VERSION_REJECTED, BUDGET_EXCEEDED, NO_FALLBACK }
internal class Lease(val slot: Int, val networkEpoch: Long)
internal class PendingPolicyDecision internal constructor(
    val lease: Lease, val policyRevision: Long, val outcome: FilterDecision,
)
internal data class AppliedPolicy(val outcome: FilterDecision, val diagnostic: DiagnosticKind?)

internal enum class AnalysisDisposition { LOCAL_ONLY, NEEDS_NETWORK_EVIDENCE, IGNORE }

internal fun analysisDisposition(kind: DiagnosticKind): AnalysisDisposition = when (kind) {
    DiagnosticKind.LOCAL_POLICY -> AnalysisDisposition.LOCAL_ONLY
    DiagnosticKind.NETWORK_FAILURE -> AnalysisDisposition.NEEDS_NETWORK_EVIDENCE
    DiagnosticKind.CANCELLED, DiagnosticKind.UNKNOWN -> AnalysisDisposition.IGNORE
}

internal data class PlatformStatus(
    val generation: Long, val catalogVersion: Long, val highWater: Long,
    val networkEpoch: Long, val occupied: Int,
)

// Все команды сериализованы. Подготовка индекса, ввод-вывод и внешние callbacks выполняются владельцем вне замка.
internal class PlatformState(
    catalog: PreparedCatalog,
    policy: UserPolicy,
    private val flowLimit: Int,
    private val snapshotLimit: Int,
) {
    init { require(flowLimit > 0 && snapshotLimit > 0) }
    private val lock = ReentrantLock()
    private data class Snapshot(val generation: Long, val catalog: PreparedCatalog, val policy: UserPolicy)
    private data class Flow(val lease: Lease, val catalog: PreparedCatalog, var phase: Phase)
    private var current = Snapshot(0, catalog, policy)
    private var fallback: PreparedCatalog? = null
    private var highWater = catalog.version
    private var epoch = 0L
    private var policyRevision = 0L
    private val pending = mutableMapOf<Lease, PendingPolicyDecision>()
    private val flows = mutableMapOf<Int, Flow>()

    fun status(): PlatformStatus = lock.withLock {
        PlatformStatus(current.generation, current.catalog.version, highWater, epoch, flows.size)
    }

    fun publishCatalog(expected: Long, prepared: PreparedCatalog): Publication = lock.withLock {
        if (expected != current.generation) return Publication.STALE
        if (prepared.version <= highWater) return Publication.VERSION_REJECTED
        if (!roomForSnapshot()) return Publication.BUDGET_EXCEEDED
        fallback = current.catalog
        current = Snapshot(current.generation + 1, prepared, current.policy)
        highWater = prepared.version
        Publication.APPLIED
    }

    fun restorePrevious(expected: Long): Publication = lock.withLock {
        if (expected != current.generation) return Publication.STALE
        val prior = fallback ?: return Publication.NO_FALLBACK
        if (!roomForSnapshot()) return Publication.BUDGET_EXCEEDED
        fallback = null
        current = Snapshot(current.generation + 1, prior, current.policy)
        Publication.APPLIED
    }

    fun publishPolicy(expected: Long, policy: UserPolicy): Publication = lock.withLock {
        if (expected != current.generation) return Publication.STALE
        current = Snapshot(current.generation + 1, current.catalog, policy)
        policyRevision++
        pending.clear()
        Publication.APPLIED
    }

    // Считаются поколения, закреплённые за операциями, плюс будущий активный снимок.
    // Резервный каталог и bytes/ART учитываются отдельно при проектировании хранилища.
    private fun roomForSnapshot() = flows.values.map { it.catalog }.toSet().size < snapshotLimit

    fun admit(slot: Int, networkEpoch: Long): Lease? = lock.withLock {
        if (slot < 0 || networkEpoch != epoch || slot in flows || flows.size >= flowLimit) return null
        val lease = Lease(slot, networkEpoch)
        flows[slot] = Flow(lease, current.catalog, Phase.OPENING)
        lease
    }

    private fun owned(lease: Lease) = flows[lease.slot]?.takeIf { it.lease === lease }

    fun activate(lease: Lease): Boolean = lock.withLock {
        val flow = owned(lease) ?: return false
        if (flow.phase != Phase.OPENING) return false
        flow.phase = Phase.ACTIVE
        true
    }

    fun beginClose(lease: Lease): Boolean = lock.withLock {
        val flow = owned(lease) ?: return false
        if (flow.phase == Phase.CLOSING) return false
        flow.phase = Phase.CLOSING
        pending.remove(lease)
        true
    }

    fun confirmReleased(lease: Lease): Boolean = lock.withLock {
        if (owned(lease)?.phase != Phase.CLOSING) return false
        flows.remove(lease.slot)
        true
    }

    fun changeNetwork(): Long = lock.withLock {
        epoch++
        pending.clear()
        flows.values.forEach { it.phase = Phase.CLOSING }
        epoch
    }

    private fun decision(lease: Lease, app: AppKey?, resource: ResourceKey?): FilterDecision? {
        val catalog = owned(lease)?.takeIf { it.phase == Phase.ACTIVE }?.catalog ?: return null
        return current.policy.decide(app, resource, catalog.match(resource), catalog.category(resource))
    }

    fun decide(lease: Lease, app: AppKey?, resource: ResourceKey?): FilterDecision? =
        lock.withLock { decision(lease, app, resource) }

    fun prepareDecision(lease: Lease, app: AppKey?, resource: ResourceKey?): PendingPolicyDecision? = lock.withLock {
        val outcome = decision(lease, app, resource) ?: return null
        PendingPolicyDecision(lease, policyRevision, outcome).also { pending[lease] = it }
    }

    fun applyDecision(candidate: PendingPolicyDecision): AppliedPolicy? = lock.withLock {
        if (owned(candidate.lease)?.phase != Phase.ACTIVE || candidate.policyRevision != policyRevision ||
            pending[candidate.lease] !== candidate) return null
        pending.remove(candidate.lease)
        AppliedPolicy(candidate.outcome, DiagnosticKind.LOCAL_POLICY.takeIf { candidate.outcome == FilterDecision.LOCAL_BLOCK })
    }
}

internal enum class DiagnosticKind { LOCAL_POLICY, CANCELLED, NETWORK_FAILURE, UNKNOWN }
internal enum class OfferResult { ACCEPTED, FULL, BUSY }

// Передаются только коды исходов. Потребитель забирает значение и обрабатывает его за пределами очереди.
internal class DiagnosticQueue(private val capacity: Int) {
    init { require(capacity > 0) }
    private val lock = ReentrantLock()
    private val events = ArrayDeque<DiagnosticKind>(capacity)

    fun offer(kind: DiagnosticKind): OfferResult {
        if (!lock.tryLock()) return OfferResult.BUSY
        try {
            if (events.size == capacity) return OfferResult.FULL
            events.addLast(kind)
            return OfferResult.ACCEPTED
        } finally {
            lock.unlock()
        }
    }

    fun poll(): DiagnosticKind? = lock.withLock { events.removeFirstOrNull() }
}
