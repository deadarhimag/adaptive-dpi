package research.platform

// Метаданные выдаёт внешний проверяющий после аутентификации пакета.
// Оба состояния поступают из доверенных локальных источников, отдельно от каталога.
internal data class AuthenticatedCatalog(val version: Long, val signingKey: Int)
internal data class TrustedWatermark(val version: Long, val trustEpoch: Long)
internal enum class UpdateAdmission { ELIGIBLE, TRUST_UNAVAILABLE, STALE_TRUST, KEY_REJECTED, DOWNGRADE }

internal class CatalogAdmissionPolicy(val trustEpoch: Long, acceptedKeys: Set<Int>) {
    private val keys = acceptedKeys.toSet()

    init { require(trustEpoch > 0 && keys.isNotEmpty()) }

    // Эта проверка не заменяет повторную сверку доверенного состояния при commit.
    fun evaluate(candidate: AuthenticatedCatalog, watermark: TrustedWatermark?): UpdateAdmission {
        if (watermark == null || watermark.version <= 0 || watermark.trustEpoch <= 0) {
            return UpdateAdmission.TRUST_UNAVAILABLE
        }
        if (trustEpoch < watermark.trustEpoch) return UpdateAdmission.STALE_TRUST
        if (candidate.signingKey !in keys) return UpdateAdmission.KEY_REJECTED
        if (candidate.version <= watermark.version) return UpdateAdmission.DOWNGRADE
        return UpdateAdmission.ELIGIBLE
    }
}


// Наблюдаемый рубеж перед фиксацией. Внешняя транзакция обязана держать этот контекст актуальным.
internal fun recheckCatalogActivation(
    prepared: AuthenticatedCatalog,
    currentTrust: CatalogAdmissionPolicy?,
    currentFloor: TrustedWatermark?,
    cancelled: Boolean,
): UpdateAdmission? {
    if (cancelled) return null
    return currentTrust?.evaluate(prepared, currentFloor) ?: UpdateAdmission.TRUST_UNAVAILABLE
}
