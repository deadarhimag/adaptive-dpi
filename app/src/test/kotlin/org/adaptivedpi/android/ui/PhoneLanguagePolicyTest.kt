package org.adaptivedpi.android.ui

import org.junit.Assert.assertEquals
import org.junit.Test
import java.util.Locale

class PhoneLanguagePolicyTest {
    private val supported = setOf("ru", "en", "es", "de")

    @Test
    fun unsupportedPrimarySkipsSupportedSecondaryLanguages() {
        assertEquals(Locale.ENGLISH, fromPhone("fr-FR", "de-DE", "es-ES"))
        assertEquals(Locale.ENGLISH, fromPhone("fr-FR", "ru-RU"))
        assertEquals(Locale.ENGLISH, fromPhone("ja-JP", "fr-FR"))
        assertEquals(Locale.ENGLISH, fromPhone())
    }

    @Test
    fun supportedPrimaryKeepsItsRegionAndFollowsChanges() {
        assertEquals(Locale.forLanguageTag("de-AT"), fromPhone("de-AT", "fr-FR"))
        assertEquals(Locale.ENGLISH, fromPhone("fr-FR", "de-AT"))
        assertEquals(Locale.forLanguageTag("es-MX"), fromPhone("es-MX", "de-DE"))
        assertEquals(Locale.forLanguageTag("en-GB"), fromPhone("en-GB", "ru-RU"))
        assertEquals(Locale.forLanguageTag("ru-RU"), fromPhone("ru-RU", "es-ES"))
    }

    private fun fromPhone(vararg tags: String): Locale =
        primaryPhoneLocale(tags.firstOrNull()?.let(Locale::forLanguageTag), supported)
}
