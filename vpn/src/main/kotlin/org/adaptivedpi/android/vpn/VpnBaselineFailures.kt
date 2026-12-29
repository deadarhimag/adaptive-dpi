package org.adaptivedpi.android.vpn

import org.adaptivedpi.android.engine.TransportCategory
import org.adaptivedpi.android.engine.TransportCode
import org.adaptivedpi.android.engine.TransportFailure
import org.adaptivedpi.android.engine.TransportOperation
import org.adaptivedpi.android.engine.TransportProtocol
import org.adaptivedpi.android.engine.TransportSubsystem
import java.util.EnumMap
import java.util.UUID

enum class VpnBaselineFailureStatus { ACCOUNTED, PARTIAL, OVERFLOW, CLEARED, UNAVAILABLE }

private data class VpnBaselineFailureKey(
    val subsystem: TransportSubsystem?,
    val operation: TransportOperation?,
    val protocol: TransportProtocol?,
    val category: TransportCategory,
    val code: TransportCode?,
    val errno: Int?,
)

class VpnBaselineFailureRow internal constructor(
    val subsystem: String?,
    val operation: String?,
    val protocol: String?,
    val category: String,
    val code: String?,
    val errno: Int?,
    val events: Long,
)

class VpnBaselineFailures internal constructor(
    val sessionId: UUID,
    val status: VpnBaselineFailureStatus,
    val recordedErrors: Long?,
    val knownNativeDetailLoss: Long?,
    val localDetailLoss: Long?,
    val rows: List<VpnBaselineFailureRow>,
)

/** Вызывается только под countsLock владельца сеанса. */
internal class VpnBaselineFailureAccounting(private val sessionId: UUID, private val initialVersion: Long?) {
    private val details = LinkedHashMap<VpnBaselineFailureKey, Long>()
    private val nativeByCategory = EnumMap<TransportCategory, Long>(TransportCategory::class.java)
    private var cleared = false
    private var finished = false
    private var observed = 0L
    private var nativeLoss = 0L
    private var localLoss = 0L
    private var overflow = false

    fun record(failure: TransportFailure, count: Long, version: Long) {
        if (!account(count, version)) return
        val site = failure.site
        val key = VpnBaselineFailureKey(
            site.subsystem, site.operation, site.protocol, failure.category,
            failure.code.takeUnless { it == TransportCode.UNKNOWN }, failure.errno,
        )
        val previous = details[key]
        if (previous != null || details.size < DETAIL_LIMIT) {
            details[key] = (previous ?: 0L) + count
        } else {
            localLoss += count
        }
    }

    fun recordNativeLoss(category: TransportCategory, count: Long, version: Long) {
        if (!account(count, version)) return
        nativeLoss += count
        nativeByCategory[category] = (nativeByCategory[category] ?: 0L) + count
    }

    private fun discardDetails() {
        details.clear()
        nativeByCategory.clear()
    }

    fun finish() {
        finished = true
        discardDetails()
    }

    fun invalidate(version: Long) {
        if (!cleared && initialVersion != null && initialVersion != version) {
            cleared = true
            discardDetails()
        }
    }

    private fun account(count: Long, version: Long): Boolean {
        invalidate(version)
        if (count <= 0 || count > Long.MAX_VALUE - observed) overflow = true
        if (!overflow) observed += count
        return !overflow && !cleared && !finished && initialVersion != null
    }

    fun snapshot(total: Long, version: Long): VpnBaselineFailures {
        invalidate(version)
        val validTotal = total.takeIf { !overflow && it == observed }
        val status = when {
            cleared -> VpnBaselineFailureStatus.CLEARED
            validTotal == null -> VpnBaselineFailureStatus.OVERFLOW
            finished || initialVersion == null -> VpnBaselineFailureStatus.UNAVAILABLE
            nativeLoss != 0L || localLoss != 0L -> VpnBaselineFailureStatus.PARTIAL
            else -> VpnBaselineFailureStatus.ACCOUNTED
        }
        val hasRows = status == VpnBaselineFailureStatus.ACCOUNTED || status == VpnBaselineFailureStatus.PARTIAL
        val rows = if (hasRows) buildList {
            details.forEach { (key, count) -> add(VpnBaselineFailureRow(key.subsystem?.name, key.operation?.name, key.protocol?.name, key.category.name,
                    key.code?.name, key.errno, count)) }
            nativeByCategory.forEach { (category, count) ->
                add(VpnBaselineFailureRow(null, null, null, category.name, null, null, count))
            }
        } else emptyList()
        return VpnBaselineFailures(sessionId, status, validTotal, nativeLoss.takeIf { hasRows }, localLoss.takeIf { hasRows }, rows)
    }

    private companion object {
        const val DETAIL_LIMIT = 64
    }
}
