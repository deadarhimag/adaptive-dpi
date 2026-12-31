package org.adaptivedpi.android

import androidx.core.app.LocaleManagerCompat
import androidx.core.os.LocaleListCompat
import androidx.test.platform.app.InstrumentationRegistry
import org.adaptivedpi.android.ui.PhoneLanguageResources
import org.adaptivedpi.android.ui.withResourceLocale
import org.junit.Assert.assertEquals
import org.junit.Test
import java.util.Locale

class PhoneLanguageResourcesInstrumentedTest {
    @Test
    fun primaryLocaleSelectsRealResourcesWithoutSettingAnAppOverride() {
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        val systemBefore = LocaleManagerCompat.getSystemLocales(context)
        val overrideBefore = LocaleManagerCompat.getApplicationLocales(context)
        var preferences = LocaleListCompat.forLanguageTags("fr-FR,de-DE,es-ES")
        val phone = PhoneLanguageResources(context) { preferences }

        fun assertResources(tag: String, label: String) {
            val expected = Locale.forLanguageTag(tag)
            assertEquals(expected, phone.locale.value)
            assertEquals(1, phone.resources.configuration.locales.size())
            assertEquals(expected, phone.resources.configuration.locales[0])
            assertEquals(label, phone.resources.getString(R.string.settings))
            assertEquals(label, context.withResourceLocale(phone.locale.value).getString(R.string.settings))
        }

        assertResources("en", "Settings")
        preferences = LocaleListCompat.forLanguageTags("de-AT,fr-FR")
        phone.refresh()
        assertResources("de-AT", "Einstellungen")
        preferences = LocaleListCompat.forLanguageTags("fr-FR,de-AT")
        phone.refresh()
        assertResources("en", "Settings")
        assertEquals(systemBefore, LocaleManagerCompat.getSystemLocales(context))
        assertEquals(overrideBefore, LocaleManagerCompat.getApplicationLocales(context))
    }
}
