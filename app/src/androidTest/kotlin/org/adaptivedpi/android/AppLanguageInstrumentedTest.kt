package org.adaptivedpi.android

import android.content.Context
import android.content.res.Configuration
import android.os.Build
import android.os.LocaleList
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
import kotlinx.coroutines.Job
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.adaptivedpi.android.designsystem.Appearance
import org.adaptivedpi.android.designsystem.Palette
import org.adaptivedpi.android.designsystem.ThemeMode
import org.adaptivedpi.android.ui.languageOptions
import org.adaptivedpi.android.ui.primaryPhoneLocale
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test
import java.util.UUID

class AppLanguageInstrumentedTest {
    @get:Rule val compose = createAndroidComposeRule<MainActivity>()

    @Test
    fun languageChoiceSurvivesRecreationAndCanReturnToPhoneWithoutResettingAppearance() {
        val app = compose.activity.application as AdaptiveDpiApplication
        val stored = app.getSharedPreferences(AppSettings.FILE_NAME, Context.MODE_PRIVATE)
        val initialAppearance = app.settings.appearance.value
        check(!initialAppearance.readFailed && !initialAppearance.saving)
        val originalAppearance = initialAppearance.value
        val expectedKeys = mapOf(
            THEME_KEY to originalAppearance.mode.name,
            "appearance_palette" to originalAppearance.palette.id,
            "appearance_black_in_dark" to originalAppearance.blackInDark,
        )
        val originalKeys = stored.all.filterKeys { it in expectedKeys }
        // Не изменяем неожиданное значение, которое AppSettings при записи мог бы нормализовать.
        check(originalKeys.all { (key, value) -> expectedKeys[key] == value })
        val originalLocales = compose.runOnIdle { AppCompatDelegate.getApplicationLocales() }
        awaitStoredAppLocales(app, originalLocales.toLanguageTags())
        val systemLocales = LocaleManagerCompat.getSystemLocales(app)
        val phoneLocales = systemLocales.toLanguageTags()
        val phoneLocale = primaryPhoneLocale(systemLocales.get(0), languageOptions(app).map { it.locale.language }.toSet())
        val chosenTheme = if (originalAppearance.mode == ThemeMode.Dark) ThemeMode.Light else ThemeMode.Dark

        try {
            setTheme(app, chosenTheme)
            val expectedAppearance = app.settings.appearance.value.value
            assertEquals(chosenTheme, expectedAppearance.mode)
            assertEquals(chosenTheme.name, stored.all[THEME_KEY])

            setAppLocales(LocaleListCompat.getEmptyLocaleList())
            awaitStoredAppLocales(app, "")
            compose.onNode(hasText(string(R.string.settings)) and hasClickAction()).performClick()
            val phoneLanguageLabel = localizedLabel(app, phoneLocale.toLanguageTag())
            waitForSettingsLanguage(phoneLanguageLabel)
            assertEquals(phoneLocale, compose.activity.resources.configuration.locales[0])
            val phoneLanguage = string(R.string.language_system)
            val option = if (phoneLanguageLabel == localizedLabel(app, "de")) {
                "es" to "Español"
            } else {
                "de" to "Deutsch"
            }
            val selectedLanguageLabel = localizedLabel(app, option.first)
            openLanguagePicker(phoneLanguageLabel)
            compose.onNode(languageOption(phoneLanguage) and isSelected()).performScrollTo().assertIsDisplayed()
            compose.onNode(languageOption(option.second)).performScrollTo().performClick()

            waitForSettingsLanguage(selectedLanguageLabel)
            assertAppLocales(option.first)
            awaitStoredAppLocales(app, option.first)
            assertEquals(option.first, compose.activity.resources.configuration.locales[0].language)
            assertEquals(expectedAppearance, app.settings.appearance.value.value)
            assertEquals(chosenTheme.name, stored.all[THEME_KEY])

            compose.activityRule.scenario.recreate()
            waitForSettingsLanguage(selectedLanguageLabel)
            assertAppLocales(option.first)
            assertEquals(option.first, compose.activity.resources.configuration.locales[0].language)
            assertEquals(expectedAppearance, app.settings.appearance.value.value)
            assertEquals(chosenTheme.name, stored.all[THEME_KEY])

            openLanguagePicker(selectedLanguageLabel)
            compose.onNode(languageOption(option.second) and isSelected()).performScrollTo().assertIsDisplayed()
            compose.onNode(languageOption(string(R.string.language_system))).performScrollTo().performClick()
            waitForSettingsLanguage(phoneLanguageLabel)
            assertEquals(phoneLocale, compose.activity.resources.configuration.locales[0])
            assertAppLocales("")
            awaitStoredAppLocales(app, "")
            assertEquals(phoneLocales, LocaleManagerCompat.getSystemLocales(app).toLanguageTags())
            assertEquals(expectedAppearance, app.settings.appearance.value.value)
            assertEquals(chosenTheme.name, stored.all[THEME_KEY])

            compose.onNode(hasText(string(R.string.settings_appearance)) and hasClickAction())
                .performScrollTo().performClick()
            val themeLabel = if (chosenTheme == ThemeMode.Dark) R.string.theme_dark else R.string.theme_light
            compose.onNode(hasText(string(themeLabel)) and isSelected()).performScrollTo().assertIsDisplayed()
        } finally {
            try {
                setAppLocales(originalLocales)
                awaitStoredAppLocales(app, originalLocales.toLanguageTags())
            } finally {
                if (app.settings.appearance.value.value.palette != originalAppearance.palette) {
                    awaitAppearanceWrite { app.settings.savePalette(originalAppearance.palette) }
                }
                if (app.settings.appearance.value.value.blackInDark != originalAppearance.blackInDark) {
                    awaitAppearanceWrite { app.settings.saveBlackInDark(originalAppearance.blackInDark) }
                }
                // Запись режима также восстанавливает все канонические поля на диске.
                setTheme(app, originalAppearance.mode)
                val absentKeys = expectedKeys.keys - originalKeys.keys
                if (absentKeys.isNotEmpty()) {
                    val editor = stored.edit()
                    absentKeys.forEach(editor::remove)
                    assertTrue(editor.commit())
                }
                assertEquals(originalAppearance, app.settings.appearance.value.value)
                assertEquals(originalKeys, stored.all.filterKeys { it in expectedKeys })
            }
        }
    }

    @Test
    fun localeRecreationAndDarkThemePreserveUnknownPaletteInIsolatedSettings() {
        val app = compose.activity.application
        val name = "appearance-language-test-${UUID.randomUUID()}"
        val stored = app.getSharedPreferences(name, Context.MODE_PRIVATE)
        val paletteKey = "appearance_palette"
        val originalLocales = compose.runOnIdle { AppCompatDelegate.getApplicationLocales() }
        try {
            assertTrue(stored.edit().putString(THEME_KEY, "Light").putString(paletteKey, "future").commit())
            // Отдельный владелец оформления, который переживает пересоздание Activity в том же процессе.
            val owner = compose.runOnIdle { AppSettings(stored) {} }
            assertEquals(Appearance(ThemeMode.Light, Palette.Classic), owner.appearance.value.value)

            setAppLocales(LocaleListCompat.forLanguageTags("en"))
            awaitStoredAppLocales(app, "en")
            compose.waitUntil(timeoutMillis = 10_000) {
                compose.activity.resources.configuration.locales[0].language == "en"
            }
            val before = compose.activity
            setAppLocales(LocaleListCompat.forLanguageTags("de"))
            awaitStoredAppLocales(app, "de")
            compose.waitUntil(timeoutMillis = 10_000) {
                compose.activity !== before && compose.activity.resources.configuration.locales[0].language == "de"
            }
            assertEquals("Light", stored.getString(THEME_KEY, null))
            assertEquals("future", stored.getString(paletteKey, null))

            awaitAppearanceWrite { owner.saveTheme(ThemeMode.Dark) }
            assertFalse(owner.appearance.value.writeFailed)
            assertEquals("Dark", stored.getString(THEME_KEY, null))
            assertEquals("future", stored.getString(paletteKey, null))
            assertAppLocales("de")
            val reopened = compose.runOnIdle { AppSettings(stored) {} }
            assertEquals(Appearance(ThemeMode.Dark, Palette.Classic), reopened.appearance.value.value)
        } finally {
            try {
                setAppLocales(originalLocales)
                awaitStoredAppLocales(app, originalLocales.toLanguageTags())
            } finally {
                app.deleteSharedPreferences(name)
            }
        }
    }

    @Test
    fun clearingOverrideEqualToPhonePrimaryUsesSingleLocale() {
        assumeTrue(Build.VERSION.SDK_INT >= 33)
        val app = compose.activity.application
        val system = LocaleManagerCompat.getSystemLocales(app)
        assumeTrue(system.size() > 1)
        val primary = checkNotNull(system.get(0))
        val supported = languageOptions(app).any { it.locale.language == primary.language }
        assumeTrue(supported)
        val original = compose.runOnIdle { AppCompatDelegate.getApplicationLocales() }
        try {
            setAppLocales(LocaleListCompat.create(primary))
            awaitStoredAppLocales(app, primary.toLanguageTag())
            // Делаем явный старт в ручном режиме даже если ОС не меняла native union.
            compose.activityRule.scenario.recreate()
            val manual = compose.activity
            assertTrue(manual.resources.configuration.locales.size() > 1)
            compose.activityRule.scenario.onActivity { it.followPhoneLanguage() }
            awaitStoredAppLocales(app, "")
            compose.waitUntil(timeoutMillis = 10_000) {
                val activity = compose.activity
                activity !== manual && activity.resources.configuration.locales.size() == 1
            }
            assertEquals(primary, compose.activity.resources.configuration.locales[0])
            assertEquals(system, LocaleManagerCompat.getSystemLocales(app))
        } finally {
            setAppLocales(original)
            awaitStoredAppLocales(app, original.toLanguageTags())
        }
    }

    private fun string(id: Int): String = compose.activity.getString(id)

    private fun localizedLabel(context: Context, tags: String): String {
        val configuration = Configuration(context.resources.configuration).apply {
            setLocales(LocaleList.forLanguageTags(tags))
        }
        return context.createConfigurationContext(configuration).getString(R.string.settings_language)
    }

    private fun openLanguagePicker(title: String) {
        compose.onNode(hasText(title) and hasClickAction()).performScrollTo().performClick()
    }

    private fun languageOption(label: String) = hasText(label) and hasClickAction() and hasAnyAncestor(isDialog())

    private fun waitForSettingsLanguage(title: String) {
        val languageRow = hasText(title) and hasClickAction()
        compose.waitUntil(timeoutMillis = 10_000) {
            compose.onAllNodes(languageRow).fetchSemanticsNodes().size == 1
        }
        // Строка остаётся открытой после смены конфигурации, без повторного входа в Настройки.
        compose.onNode(languageRow).performScrollTo().assertIsDisplayed()
    }

    private fun assertAppLocales(tags: String) {
        val actual = compose.runOnIdle { AppCompatDelegate.getApplicationLocales().toLanguageTags() }
        assertEquals(tags, actual)
    }

    private fun setAppLocales(locales: LocaleListCompat) {
        compose.activityRule.scenario.onActivity { AppCompatDelegate.setApplicationLocales(locales) }
        compose.waitForIdle()
        assertAppLocales(locales.toLanguageTags())
    }

    private fun setTheme(app: AdaptiveDpiApplication, mode: ThemeMode) {
        awaitAppearanceWrite { app.settings.saveTheme(mode) }
        assertEquals(mode, app.settings.theme.value)
    }

    private fun awaitAppearanceWrite(write: () -> Job) {
        val request = compose.runOnIdle(write)
        runBlocking { withTimeout(5_000) { request.join() } }
    }

    private fun awaitStoredAppLocales(context: Context, tags: String) {
        // API 29–32 читает сохранённый список AppCompat, API 33+ — LocaleManager.
        compose.waitUntil(timeoutMillis = 10_000) {
            LocaleManagerCompat.getApplicationLocales(context).toLanguageTags() == tags
        }
    }

    private companion object {
        const val THEME_KEY = "theme"
    }
}
