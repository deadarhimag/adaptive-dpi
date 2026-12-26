package org.adaptivedpi.android.ui

import androidx.appcompat.app.AppCompatDelegate
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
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
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.res.stringResource
import androidx.core.app.LocaleManagerCompat
import androidx.core.os.LocaleListCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import org.adaptivedpi.android.R
import org.adaptivedpi.android.designsystem.ListRowItem
import org.adaptivedpi.android.designsystem.SettingsRadioRow
import org.adaptivedpi.android.designsystem.SettingsThumbnail
import org.adaptivedpi.android.designsystem.Spacing
import java.util.Locale

private fun LocaleListCompat.languages(): List<Locale> = List(size()) { checkNotNull(get(it)) }

@Composable
internal fun LanguageSetting(
    blocked: Boolean,
    onFollowPhoneLanguage: (() -> Unit)?,
    phoneLocale: Locale?,
) {
    val context = LocalContext.current
    val configuration = LocalConfiguration.current
    val options = remember(context) { languageOptions(context) }
    val system = phoneLocale ?: remember(context, configuration, options) {
        primaryPhoneLocale(LocaleManagerCompat.getSystemLocales(context).get(0), options.map { it.locale.language }.toSet())
    }
    var requested by remember(configuration) { mutableStateOf(AppCompatDelegate.getApplicationLocales().languages()) }
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) {
        requested = AppCompatDelegate.getApplicationLocales().languages()
    }
    val selected = matchLanguage(options, requested)
    val effectiveSystem = options.first { it.locale.language == system.language }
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
                            if (onFollowPhoneLanguage != null) onFollowPhoneLanguage()
                            else AppCompatDelegate.setApplicationLocales(LocaleListCompat.getEmptyLocaleList())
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
    val image = flag ?: if (option == null) R.drawable.ic_language_phone else R.drawable.ic_language_globe
    SettingsThumbnail(painterResource(image), framed = flag != null)
}
