package org.adaptivedpi.android.engine.dns

/**
 * Один запуск собственной разрешённой проверки, один вопрос и один контекст сети.
 * Метка создаётся заново при повторе. Окно и время ответа используют одни монотонные часы.
 * Идентификаторы резолверов берутся из одного доверенного каталога.
 */
internal class DnsProbe(
    val expectedResolverId: String?,
    val responseWindowMillis: LongRange,
)

internal sealed interface DnsAnswer {
    sealed interface Content : DnsAnswer

    // Нормализованные относящиеся к вопросу записи и цепочка CNAME, без TTL и порядка записей.
    data class Records(val records: Set<String>) : Content {
        init {
            require(records.isNotEmpty())
        }
    }

    data object NameDoesNotExist : Content
    data object NoData : Content
    data object Refused : DnsAnswer
}

/**
 * Только полный корректный ответ на запрос этой пробы. При тайм-ауте, усечении или потере
 * корреляции ответ не передаётся. При SERVFAIL доказуемое содержание отсутствует.
 * ID резолвера заполняется после аутентификации именно этого обмена. Адрес, DNS-флаги
 * и ошибка проверки сертификата такого подтверждения не дают.
 */
internal data class DnsProbeReply(
    val probe: DnsProbe,
    val receivedAtMillis: Long,
    val authenticatedResolverId: String? = null,
    val answer: DnsAnswer? = null,
)

/**
 * Независимый эталон контролируемого вопроса: на указанное окно известны ответ,
 * все допустимые вариации и ожидаемые исходы по доверенно установленной политике.
 * Согласие произвольных резолверов и полученный EDE не формируют такой эталон.
 */
internal data class ControlledDnsReference(
    val probe: DnsProbe,
    val validWindowMillis: LongRange,
    val expectedAnswer: DnsAnswer.Content,
    val allowedVariants: Set<DnsAnswer.Content> = emptySet(),
    val knownPolicyAnswers: Set<DnsAnswer> = emptySet(),
)

internal enum class DnsResolverIdentity {
    INSUFFICIENT_EVIDENCE,
    EXPECTED_AUTHENTICATED,
    DIFFERENT_AUTHENTICATED,
}

internal enum class DnsAnswerIntegrity {
    INSUFFICIENT_EVIDENCE,
    MATCHES_REFERENCE,
    ALLOWED_VARIATION,
    CONSISTENT_WITH_KNOWN_POLICY,
    CONTRADICTS_CONTROLLED_REFERENCE,
}

/**
 * Оценки независимы и применимы только к этой пробе. Противоречие эталону и другой
 * удостоверенный резолвер сами по себе не устанавливают место или причину изменения.
 * Совпадение с эталоном не гарантирует целостность других обменов.
 */
internal data class DnsCrossCheck(
    val resolver: DnsResolverIdentity,
    val answer: DnsAnswerIntegrity,
)

internal fun assessDnsCrossCheck(
    probe: DnsProbe,
    reply: DnsProbeReply?,
    reference: ControlledDnsReference?,
): DnsCrossCheck {
    if (reply == null || reply.probe !== probe || reply.receivedAtMillis !in probe.responseWindowMillis) {
        return DnsCrossCheck(DnsResolverIdentity.INSUFFICIENT_EVIDENCE, DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE)
    }

    val expectedId = probe.expectedResolverId
    val actualId = reply.authenticatedResolverId
    val resolver = when {
        expectedId.isNullOrBlank() || actualId.isNullOrBlank() -> DnsResolverIdentity.INSUFFICIENT_EVIDENCE
        actualId == expectedId -> DnsResolverIdentity.EXPECTED_AUTHENTICATED
        else -> DnsResolverIdentity.DIFFERENT_AUTHENTICATED
    }
    val answer = reply.answer
    val integrity = when {
        answer == null || reference == null ||
            reference.probe !== probe || reply.receivedAtMillis !in reference.validWindowMillis ->
            DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE
        answer == reference.expectedAnswer -> DnsAnswerIntegrity.MATCHES_REFERENCE
        answer in reference.allowedVariants -> DnsAnswerIntegrity.ALLOWED_VARIATION
        answer in reference.knownPolicyAnswers -> DnsAnswerIntegrity.CONSISTENT_WITH_KNOWN_POLICY
        answer == DnsAnswer.Refused -> DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE
        else -> DnsAnswerIntegrity.CONTRADICTS_CONTROLLED_REFERENCE
    }
    return DnsCrossCheck(resolver, integrity)
}
