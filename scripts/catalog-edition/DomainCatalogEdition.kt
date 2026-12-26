package org.adaptivedpi.android.engine.domain

import java.security.MessageDigest
import java.util.Collections
import java.util.Locale

data class DomainCatalogSource(
    val kind: String,
    val revision: String,
    val tree: String,
    val jsonSha256: String,
    val rulesSha256: String,
)

data class DomainCatalogNotice(
    val id: String,
    val url: String,
    val documentationLicense: String?,
    val scope: String,
)

data class DomainCatalogEvidence(val url: String, val locator: String, val lastUpdated: String?)

data class DomainCatalogRowLink(
    val row: Int,
    val rowSha256: String,
    val sourcePolicyIds: List<String>,
    val evidence: List<DomainCatalogEvidence>,
)

data class DomainCatalogRuleSource(val domain: String, val link: DomainCatalogRowLink)

/** An already prepared source edition. Loading binds provenance to a snapshot, without granting trust. */
class DomainCatalogEdition private constructor(
    val snapshot: DomainFilterSnapshot,
    val source: DomainCatalogSource,
    val edition: String,
    val checkedOn: String,
    val notices: List<DomainCatalogNotice>,
    val ruleSources: List<DomainCatalogRuleSource>,
) {
    companion object {
        fun load(
            profile: DomainInputProfile,
            catalogVersion: Long,
            rules: List<DomainRule>,
            source: DomainCatalogSource,
            edition: String,
            checkedOn: String,
            notices: List<DomainCatalogNotice>,
            rowLinks: List<DomainCatalogRowLink>,
            enabled: Boolean,
        ): DomainCatalogEdition? {
            val ruleSnapshot = rules.toList()
            val noticeSnapshot = immutableList(notices)
            val links = immutableList(rowLinks.map { link ->
                link.copy(sourcePolicyIds = immutableList(link.sourcePolicyIds), evidence = immutableList(link.evidence))
            })
            val noticeIds = noticeSnapshot.mapTo(mutableSetOf(), DomainCatalogNotice::id)
            if (catalogVersion <= 0 || edition.isBlank() || checkedOn.isBlank() || ruleSnapshot.isEmpty() ||
                noticeIds.size != noticeSnapshot.size || links.size != ruleSnapshot.size
            ) return null

            val tsv = StringBuilder()
            for ((index, rule) in ruleSnapshot.withIndex()) {
                val link = links[index]
                val category = rule.category ?: return null
                if (rule.application != null || !rule.reliable || link.row != index + 1 ||
                    link.sourcePolicyIds.isEmpty() || link.sourcePolicyIds.distinct().size != link.sourcePolicyIds.size ||
                    !noticeIds.containsAll(link.sourcePolicyIds) || link.evidence.isEmpty()
                ) return null
                val fields = listOf(rule.scope.name, rule.action.name, category.name)
                    .joinToString("\t") { it.lowercase(Locale.ROOT) }
                val row = "${rule.domain}\t$fields\n"
                if (link.rowSha256 != sha256(row)) return null
                tsv.append(row)
            }
            if (source.rulesSha256 != sha256(tsv.toString())) return null
            val snapshot = DomainFilterSnapshot.load(profile, catalogVersion, ruleSnapshot, enabled = enabled) ?: return null
            val ruleSources = ruleSnapshot.zip(links) { rule, link -> DomainCatalogRuleSource(rule.domain, link) }
            return DomainCatalogEdition(snapshot, source, edition, checkedOn, noticeSnapshot, immutableList(ruleSources))
        }
    }
}

private fun <T> immutableList(values: List<T>): List<T> = Collections.unmodifiableList(ArrayList(values))

private fun sha256(text: String): String = MessageDigest.getInstance("SHA-256")
    .digest(text.toByteArray(Charsets.UTF_8)).joinToString("") { "%02x".format(it) }
