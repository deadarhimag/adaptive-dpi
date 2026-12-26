package org.adaptivedpi.android.ui

import android.content.Context
import androidx.annotation.DrawableRes
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.core.os.LocaleListCompat
import org.adaptivedpi.android.R
import org.xmlpull.v1.XmlPullParser
import java.util.Locale

internal data class LanguageOption(val locale: Locale, @param:DrawableRes val flag: Int?) {
    val label: String = locale.getDisplayName(locale).replaceFirstChar { it.titlecase(locale) }
}

private val languageFlags = mapOf(
    "ru" to R.drawable.ic_language_flag_ru,
    "en" to R.drawable.ic_language_flag_gb,
    "es" to R.drawable.ic_language_flag_es,
    "de" to R.drawable.ic_language_flag_de,
)
internal const val FALLBACK_LANGUAGE = "en"

internal fun languageOptions(context: Context): List<LanguageOption> =
    context.resources.getXml(R.xml.app_locales).use { parser ->
        buildList {
            while (parser.next() != XmlPullParser.END_DOCUMENT) {
                if (parser.eventType == XmlPullParser.START_TAG && parser.name == "locale") {
                    val tag = checkNotNull(parser.getAttributeValue("http://schemas.android.com/apk/res/android", "name"))
                    val locale = Locale.forLanguageTag(tag)
                    add(LanguageOption(locale, languageFlags[locale.language]))
                }
            }
        }
    }

internal fun matchLanguage(options: List<LanguageOption>, preferences: List<Locale>): LanguageOption? {
    for (preference in preferences) {
        options.firstOrNull { it.locale == preference }?.let { return it }
        options.firstOrNull { LocaleListCompat.matchesLanguageAndScript(it.locale, preference) }?.let { return it }
    }
    return null
}

/** Регион берётся у подходящего предпочтения Android, независимо от изображения флага. */
@Composable
internal fun languageFormatLocale(): Locale {
    val context = LocalContext.current
    val configuration = LocalConfiguration.current
    val options = remember(context) { languageOptions(context) }
    return remember(options, configuration) {
        val locales = configuration.locales
        (0 until locales.size()).firstNotNullOfOrNull { index ->
            val locale = locales[index]
            locale.takeIf { matchLanguage(options, listOf(locale)) != null }
        } ?: Locale.forLanguageTag(FALLBACK_LANGUAGE)
    }
}
