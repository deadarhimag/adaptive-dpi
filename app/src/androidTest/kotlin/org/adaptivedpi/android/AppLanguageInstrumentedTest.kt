package org.adaptivedpi.android

import android.content.Context
import androidx.appcompat.app.AppCompatDelegate
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isDialog
import androidx.compose.ui.test.isSelected
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.core.app.LocaleManagerCompat
import androidx.core.os.LocaleListCompat
import org.adaptivedpi.android.ui.primaryPhoneLocale
import org.adaptivedpi.android.ui.withResourceLocale
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import java.util.Locale

class AppLanguageInstrumentedTest {
    @get:Rule val compose = createAndroidComposeRule<MainActivity>()

    @Test
    fun languageChoiceSurvivesRecreationAndCanReturnToPhoneWithoutResettingAppearance() {
        val app = compose.activity.application as AdaptiveDpiApplication
        val settings = app.getSharedPreferences("settings", Context.MODE_PRIVATE)
        val original = app.settings.appearance.value.value.mode
        val initiallyAbsent = listOf("theme", "appearance_palette", "appearance_black_in_dark")
            .filterNot(settings::contains)
        val originalTheme = settings.getString("theme", null)
        check(originalTheme == null || originalTheme == original.name)
        val originalLocales = compose.runOnIdle { AppCompatDelegate.getApplicationLocales() }
        val systemLocales = LocaleManagerCompat.getSystemLocales(app)
        val phoneLocale = primaryPhoneLocale(systemLocales[0], setOf("ru", "en", "es", "de"))
        val chosenTheme = if (originalTheme == "Dark") "Light" else "Dark"
        val chosenThemeId = if (chosenTheme == "Dark") R.string.theme_dark else R.string.theme_light
        val chosenLocale = if (phoneLocale.language == "de") Locale.forLanguageTag("es") else Locale.GERMAN
        val chosenLabel = chosenLocale.getDisplayName(chosenLocale).replaceFirstChar { it.titlecase(chosenLocale) }
        val phoneLanguageTitle = app.withResourceLocale(phoneLocale).getString(R.string.settings_language)
        val chosenLanguageTitle = app.withResourceLocale(chosenLocale).getString(R.string.settings_language)

        try {
            setLocales(LocaleListCompat.getEmptyLocaleList())
            compose.waitUntil(10_000) {
                compose.activity.resources.configuration.locales[0] == phoneLocale &&
                    LocaleManagerCompat.getApplicationLocales(app).isEmpty
            }
            compose.onNode(hasText(string(R.string.settings)) and hasClickAction()).performClick()
            compose.onNode(hasText(string(chosenThemeId)) and hasClickAction()).performScrollTo().performClick()
            compose.waitUntil(5_000) {
                settings.getString("theme", null) == chosenTheme && !app.settings.appearance.value.saving
            }

            openLanguagePicker(phoneLanguageTitle)
            compose.onNode(option(string(R.string.language_system)) and isSelected()).assertIsDisplayed()
            compose.onNode(option(chosenLabel)).performScrollTo().performClick()
            awaitLanguage(app, chosenLocale.language, chosenLanguageTitle)
            assertEquals(chosenTheme, settings.getString("theme", null))

            compose.activityRule.scenario.recreate()
            awaitLanguage(app, chosenLocale.language, chosenLanguageTitle)
            compose.onNode(hasText(string(chosenThemeId)) and isSelected()).performScrollTo().assertIsDisplayed()

            openLanguagePicker(chosenLanguageTitle)
            compose.onNode(option(chosenLabel) and isSelected()).performScrollTo().assertIsDisplayed()
            compose.onNode(option(string(R.string.language_system))).performScrollTo().performClick()
            compose.waitUntil(10_000) {
                compose.activity.resources.configuration.locales[0] == phoneLocale &&
                    LocaleManagerCompat.getApplicationLocales(app).isEmpty
            }
            compose.onNode(hasText(phoneLanguageTitle) and hasClickAction()).performScrollTo().assertIsDisplayed()
            compose.onNode(hasText(string(chosenThemeId)) and isSelected()).performScrollTo().assertIsDisplayed()
            assertEquals(systemLocales.toLanguageTags(), LocaleManagerCompat.getSystemLocales(app).toLanguageTags())
            assertEquals(chosenTheme, settings.getString("theme", null))
        } finally {
            try {
                setLocales(originalLocales)
                compose.waitUntil(10_000) {
                    LocaleManagerCompat.getApplicationLocales(app).toLanguageTags() == originalLocales.toLanguageTags()
                }
            } finally {
                compose.runOnIdle { app.settings.saveTheme(original) }
                compose.waitUntil(5_000) { !app.settings.appearance.value.saving }
                if (initiallyAbsent.isNotEmpty()) {
                    val editor = settings.edit()
                    initiallyAbsent.forEach(editor::remove)
                    assertTrue(editor.commit())
                }
                compose.activityRule.scenario.recreate()
            }
        }
    }

    private fun setLocales(locales: LocaleListCompat) = compose.runOnIdle {
        AppCompatDelegate.setApplicationLocales(locales)
    }

    private fun string(id: Int) = compose.activity.getString(id)

    private fun option(label: String) = hasText(label) and hasClickAction() and hasAnyAncestor(isDialog())

    private fun openLanguagePicker(title: String) {
        compose.onNode(hasText(title) and hasClickAction()).performScrollTo().performClick()
    }

    private fun awaitLanguage(app: Context, language: String, title: String) {
        compose.waitUntil(10_000) {
            compose.activity.resources.configuration.locales[0].language == language &&
                LocaleManagerCompat.getApplicationLocales(app).toLanguageTags() == language
        }
        compose.onNode(hasText(title) and hasClickAction()).performScrollTo().assertIsDisplayed()
    }
}
