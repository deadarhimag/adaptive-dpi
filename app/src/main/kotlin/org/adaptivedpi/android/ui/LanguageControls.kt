package org.adaptivedpi.android.ui

import android.content.Context
import androidx.annotation.DrawableRes
import androidx.appcompat.app.AppCompatDelegate
import androidx.compose.foundation.Image
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.Dp
import androidx.core.app.LocaleManagerCompat
import androidx.core.os.LocaleListCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import org.adaptivedpi.android.R
import org.adaptivedpi.android.designsystem.ListRowItem
import org.adaptivedpi.android.designsystem.Spacing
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
private const val FALLBACK_LANGUAGE = "ru"

private fun languageOptions(context: Context): List<LanguageOption> =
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

private fun LocaleListCompat.languages(): List<Locale> = List(size()) { checkNotNull(get(it)) }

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

@Composable
internal fun LanguageSetting(blocked: Boolean) {
    val context = LocalContext.current
    val configuration = LocalConfiguration.current
    val options = remember(context) { languageOptions(context) }
    val system = remember(context, configuration) { LocaleManagerCompat.getSystemLocales(context).languages() }
    var requested by remember(configuration) { mutableStateOf(AppCompatDelegate.getApplicationLocales().languages()) }
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) {
        requested = AppCompatDelegate.getApplicationLocales().languages()
    }
    val selected = matchLanguage(options, requested)
    val effectiveSystem = matchLanguage(options, system) ?: options.first { it.locale.language == FALLBACK_LANGUAGE }
    val systemLabel = stringResource(R.string.language_system_current, effectiveSystem.label)
    var open by rememberSaveable { mutableStateOf(false) }
    LaunchedEffect(blocked) { if (blocked) open = false }
    val title = stringResource(R.string.settings_language)
    ListRowItem(
        title = title,
        subtitle = selected?.label ?: systemLabel,
        leading = { LanguageMark(selected) },
        onClick = if (blocked) null else ({ open = true }),
    )
    if (open && !blocked) {
        AlertDialog(
            onDismissRequest = { open = false },
            title = { Text(title) },
            text = {
                Column(
                    Modifier.verticalScroll(rememberScrollState()).selectableGroup(),
                    verticalArrangement = Arrangement.spacedBy(Spacing.xs),
                ) {
                    LanguageChoice(stringResource(R.string.language_system), null, selected == null, effectiveSystem.label) {
                        open = false
                        if (requested.isNotEmpty()) {
                            AppCompatDelegate.setApplicationLocales(LocaleListCompat.getEmptyLocaleList())
                            requested = AppCompatDelegate.getApplicationLocales().languages()
                        }
                    }
                    for (option in options) {
                        LanguageChoice(option.label, option, selected == option) {
                            open = false
                            if (selected != option) {
                                AppCompatDelegate.setApplicationLocales(LocaleListCompat.create(option.locale))
                                requested = AppCompatDelegate.getApplicationLocales().languages()
                            }
                        }
                    }
                }
            },
            confirmButton = { TextButton(onClick = { open = false }) { Text(stringResource(R.string.cancel)) } },
        )
    }
}

@Composable
private fun LanguageChoice(
    label: String,
    option: LanguageOption?,
    selected: Boolean,
    detail: String? = null,
    onClick: () -> Unit,
) {
    SettingsRadioRow(selected, onClick, leading = { LanguageMark(option) }) {
        Text(label)
        if (detail != null) {
            Text(detail, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}

@Composable
private fun LanguageMark(option: LanguageOption?) {
    val flag = option?.flag
    if (flag == null) {
        Icon(
            painterResource(if (option == null) R.drawable.ic_language_phone else R.drawable.ic_language_globe),
            contentDescription = null,
            modifier = Modifier.size(Spacing.xxl),
            tint = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    } else {
        val shape = RoundedCornerShape(Spacing.xs)
        Image(
            painter = painterResource(flag),
            contentDescription = null,
            modifier = Modifier
                .size(width = Spacing.xxl, height = Spacing.lg)
                .clip(shape)
                .border(Dp.Hairline, MaterialTheme.colorScheme.outline, shape),
        )
    }
}
