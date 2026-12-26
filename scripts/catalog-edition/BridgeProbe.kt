import java.util.Base64
import org.adaptivedpi.android.engine.domain.DomainAction
import org.adaptivedpi.android.engine.domain.DomainCatalogEdition
import org.adaptivedpi.android.engine.domain.DomainCatalogEvidence
import org.adaptivedpi.android.engine.domain.DomainCatalogNotice
import org.adaptivedpi.android.engine.domain.DomainCatalogRowLink
import org.adaptivedpi.android.engine.domain.DomainCatalogSource
import org.adaptivedpi.android.engine.domain.DomainCategory
import org.adaptivedpi.android.engine.domain.DomainInputProfile
import org.adaptivedpi.android.engine.domain.DomainRule
import org.adaptivedpi.android.engine.domain.DomainScope

private fun nullableText(): String? = readln().takeUnless { it == "-" }
    ?.let { Base64.getDecoder().decode(it).toString(Charsets.UTF_8) }
private fun text(): String = checkNotNull(nullableText())
private fun emit(value: String?) {
    println(value?.let { Base64.getEncoder().encodeToString(it.toByteArray(Charsets.UTF_8)) } ?: "-")
}

fun main() {
    val version = readln().toLong()
    val rules = List(readln().toInt()) {
        DomainRule(text(), DomainScope.valueOf(text()), DomainAction.valueOf(text()), DomainCategory.valueOf(text()))
    }
    val source = DomainCatalogSource(text(), text(), text(), text(), text())
    val edition = text()
    val checkedOn = text()
    val notices = List(readln().toInt()) { DomainCatalogNotice(text(), text(), nullableText(), text()) }
    val rowLinks = List(readln().toInt()) {
        DomainCatalogRowLink(
            readln().toInt(), text(), MutableList(readln().toInt()) { text() },
            List(readln().toInt()) { DomainCatalogEvidence(text(), text(), nullableText()) },
        )
    }
    check(readlnOrNull() == null)
    // Профиль относится только к принятой выборке, доверенное имя запроса здесь не создаётся.
    val suffixes = rules.map { it.domain.substringAfter('.') }.toSet()
    val topLevel = suffixes.map { it.substringAfterLast('.') }.toSet()
    val profile = checkNotNull(DomainInputProfile.create(suffixes, topLevel, suffixes))
    val active = checkNotNull(DomainCatalogEdition.load(
        profile, version, rules, source, edition, checkedOn, notices, rowLinks, enabled = false,
    ))
    // Выход строится только из активного значения, включая поколение внутри фильтра.
    println(active.snapshot.catalogVersion)
    with(active.source) { listOf(kind, revision, tree, jsonSha256, rulesSha256).forEach(::emit) }
    emit(active.edition)
    emit(active.checkedOn)
    println(active.notices.size)
    for (notice in active.notices) {
        with(notice) { listOf(id, url, documentationLicense, scope).forEach(::emit) }
    }
    println(active.ruleSources.size)
    for ((domain, link) in active.ruleSources) {
        emit(domain)
        println(link.row)
        emit(link.rowSha256)
        println(link.sourcePolicyIds.size)
        link.sourcePolicyIds.forEach(::emit)
        println(link.evidence.size)
        for (item in link.evidence) {
            with(item) { listOf(url, locator, lastUpdated).forEach(::emit) }
        }
    }
}
