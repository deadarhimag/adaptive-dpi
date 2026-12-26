package org.adaptivedpi.android.engine.dns

/**
 * Метка одного подтверждённого эффективного DNS-контекста. Внешний владелец создаёт
 * новый объект при смене выбранной сети, эпохи выбора или значимой ревизии контекста.
 * Неподтверждённый контекст обозначается null.
 */
internal class EffectiveDnsContext

/**
 * Один запуск собственной разрешённой проверки, один вопрос и один контекст сети.
 * Метка создаётся заново при повторе. Окно и время ответа используют одни монотонные часы.
 * Идентификаторы резолверов берутся из одного доверенного каталога.
 */
internal class DnsProbe(
    val expectedResolverId: String?,
    val responseWindowMillis: LongRange,
    val contextAtIssue: EffectiveDnsContext?,
)

/** Доверенное свидетельство об обмене, обозначенном [probe]. */
internal data class DnsResolverWitness(val probe: DnsProbe, val resolverId: String)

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
 * Свидетельство создаётся после аутентификации обмена. Адрес, DNS-флаги
 * и ошибка проверки сертификата такого подтверждения не дают.
 */
internal data class DnsProbeReply(
    val probe: DnsProbe,
    val receivedAtMillis: Long,
    val contextAtCompletion: EffectiveDnsContext?,
    val resolverWitness: DnsResolverWitness? = null,
    val answer: DnsAnswer? = null,
)

/**
 * Независимый эталон контролируемого вопроса: на указанное окно известны ответ,
 * все допустимые вариации и ожидаемые исходы по доверенно установленной политике.
 * Совпадение с ответом или допустимой вариацией само по себе не указывает на действие политики.
 * Согласие произвольных резолверов и полученный EDE не формируют такой эталон.
 */
internal data class ControlledDnsReference(
    val probe: DnsProbe,
    val context: EffectiveDnsContext,
    val validWindowMillis: LongRange,
    val expectedAnswer: DnsAnswer.Content,
    val allowedVariants: Set<DnsAnswer.Content> = emptySet(),
    val knownPolicy: KnownDnsPolicy? = null,
)

/**
 * Доверенная политика для этой пробы и наблюдаемого сетевого пути.
 * null у resolverId означает, что применимость установлена для пути независимо от резолвера.
 * Для политики конкретного резолвера дополнительно нужна аутентификация его ID в этом обмене.
 */
internal data class KnownDnsPolicy(val answers: Set<DnsAnswer>, val resolverId: String? = null) {
    init {
        require(resolverId == null || resolverId.isNotBlank())
    }
}

internal sealed interface DnsResolverIdentity {
    data object InsufficientEvidence : DnsResolverIdentity
    data class ExpectedAuthenticated(val resolverId: String) : DnsResolverIdentity
    data class DifferentAuthenticated(val resolverId: String) : DnsResolverIdentity
    data class AuthenticatedWithoutExpectation(val resolverId: String) : DnsResolverIdentity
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
    currentContext: EffectiveDnsContext?,
): DnsCrossCheck {
    if (currentContext == null || probe.contextAtIssue !== currentContext ||
        reply == null || reply.probe !== probe || reply.contextAtCompletion !== currentContext ||
        reply.receivedAtMillis !in probe.responseWindowMillis
    ) {
        return DnsCrossCheck(DnsResolverIdentity.InsufficientEvidence, DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE)
    }

    val expectedId = probe.expectedResolverId
    val actualId = reply.resolverWitness
        ?.takeIf { it.probe === probe }
        ?.resolverId
        ?.takeUnless(String::isBlank)
    val resolver = when {
        actualId == null -> DnsResolverIdentity.InsufficientEvidence
        expectedId.isNullOrBlank() -> DnsResolverIdentity.AuthenticatedWithoutExpectation(actualId)
        actualId == expectedId -> DnsResolverIdentity.ExpectedAuthenticated(actualId)
        else -> DnsResolverIdentity.DifferentAuthenticated(actualId)
    }
    val answer = reply.answer
    val integrity = if (answer != null && reference != null &&
        reference.probe === probe && reference.context === currentContext &&
        reply.receivedAtMillis in reference.validWindowMillis
    ) {
        reference.evaluateAnswer(answer, actualId)
    } else {
        DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE
    }
    return DnsCrossCheck(resolver, integrity)
}

private fun ControlledDnsReference.evaluateAnswer(answer: DnsAnswer, actualId: String?): DnsAnswerIntegrity {
    if (answer == expectedAnswer) return DnsAnswerIntegrity.MATCHES_REFERENCE
    if (answer in allowedVariants) return DnsAnswerIntegrity.ALLOWED_VARIATION

    val policy = knownPolicy
    if (policy != null && answer in policy.answers) {
        if (policy.resolverId == null || policy.resolverId == actualId) {
            return DnsAnswerIntegrity.CONSISTENT_WITH_KNOWN_POLICY
        }
        if (actualId == null) return DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE
    }
    if (answer == DnsAnswer.Refused) return DnsAnswerIntegrity.INSUFFICIENT_EVIDENCE
    return DnsAnswerIntegrity.CONTRADICTS_CONTROLLED_REFERENCE
}
