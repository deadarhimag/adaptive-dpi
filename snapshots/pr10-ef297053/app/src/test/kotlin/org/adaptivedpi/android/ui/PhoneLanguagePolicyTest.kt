package org.adaptivedpi.android.ui

import org.junit.Assert.assertEquals
import org.adaptivedpi.android.testing.JvmMethodJournal
import org.junit.Rule
import org.junit.Test
import java.util.Locale

class PhoneLanguagePolicyTest {
    @get:Rule(order = Int.MIN_VALUE) val methodJournal = JvmMethodJournal.forApp()

    private val supported = setOf("ru", "en", "es", "de")

    @Test
    fun unsupportedPrimarySkipsSupportedSecondaryLanguages() {
        methodJournal.verify("locale-fr-fr-de-de-es-es") {
            assertEquals("phone locale order: fr-FR, de-DE, es-ES", Locale.ENGLISH, fromPhone("fr-FR", "de-DE", "es-ES"))
        }
        methodJournal.verify("locale-fr-fr-ru-ru") {
            assertEquals("phone locale order: fr-FR, ru-RU", Locale.ENGLISH, fromPhone("fr-FR", "ru-RU"))
        }
        methodJournal.verify("locale-ja-jp-fr-fr") {
            assertEquals("phone locale order: ja-JP, fr-FR", Locale.ENGLISH, fromPhone("ja-JP", "fr-FR"))
        }
        methodJournal.verify("locale-empty") {
            assertEquals("phone locale order: empty", Locale.ENGLISH, fromPhone())
        }
    }

    @Test
    fun supportedPrimaryKeepsItsRegionAndFollowsChanges() {
        methodJournal.verify("locale-de-at-fr-fr") {
            assertEquals("phone locale order: de-AT, fr-FR", Locale.forLanguageTag("de-AT"), fromPhone("de-AT", "fr-FR"))
        }
        methodJournal.verify("locale-fr-fr-de-at") {
            assertEquals("phone locale order: fr-FR, de-AT", Locale.ENGLISH, fromPhone("fr-FR", "de-AT"))
        }
        methodJournal.verify("locale-es-mx-de-de") {
            assertEquals("phone locale order: es-MX, de-DE", Locale.forLanguageTag("es-MX"), fromPhone("es-MX", "de-DE"))
        }
        methodJournal.verify("locale-en-gb-ru-ru") {
            assertEquals("phone locale order: en-GB, ru-RU", Locale.forLanguageTag("en-GB"), fromPhone("en-GB", "ru-RU"))
        }
        methodJournal.verify("locale-ru-ru-es-es") {
            assertEquals("phone locale order: ru-RU, es-ES", Locale.forLanguageTag("ru-RU"), fromPhone("ru-RU", "es-ES"))
        }
    }

    private fun fromPhone(vararg tags: String): Locale =
        primaryPhoneLocale(tags.firstOrNull()?.let(Locale::forLanguageTag), supported)
}
