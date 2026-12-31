package org.adaptivedpi.android.ui

import androidx.appcompat.app.AppCompatDelegate
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Icon
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import androidx.core.os.LocaleListCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import org.adaptivedpi.android.R
import org.adaptivedpi.android.designsystem.ListRowItem
import org.adaptivedpi.android.designsystem.Spacing
import java.util.Locale

@Composable
internal fun LanguageSetting(phoneLocale: Locale, onFollowPhoneLanguage: () -> Unit) {
    val context = LocalContext.current
    val options = remember(context) { languageOptions(context) }
    var requested by remember { mutableStateOf(AppCompatDelegate.getApplicationLocales()) }
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) {
        requested = AppCompatDelegate.getApplicationLocales()
    }
    val selected = matchLanguage(options, List(requested.size()) { checkNotNull(requested[it]) })
    val phoneLabel = options.first { it.locale.language == phoneLocale.language }.label
    val title = stringResource(R.string.settings_language)
    var open by rememberSaveable { mutableStateOf(false) }
    ListRowItem(
        title = title,
        subtitle = selected?.label ?: stringResource(R.string.language_system_current, phoneLabel),
        onClick = { open = true },
    )
    if (open) {
        AlertDialog(
            onDismissRequest = { open = false },
            title = { Text(title) },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState()).selectableGroup()) {
                    LanguageChoice(stringResource(R.string.language_system), requested.isEmpty, null) {
                        open = false
                        if (!requested.isEmpty) {
                            onFollowPhoneLanguage()
                            requested = AppCompatDelegate.getApplicationLocales()
                        }
                    }
                    for (option in options) {
                        LanguageChoice(option.label, selected == option, option) {
                            open = false
                            if (selected != option) {
                                AppCompatDelegate.setApplicationLocales(LocaleListCompat.create(option.locale))
                                requested = AppCompatDelegate.getApplicationLocales()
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
private fun LanguageChoice(label: String, selected: Boolean, option: LanguageOption?, onClick: () -> Unit) {
    Row(
        modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp)
            .selectable(selected, role = Role.RadioButton, onClick = onClick),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Spacing.md),
    ) {
        RadioButton(selected = selected, onClick = null)
        LanguageMark(option)
        Text(label)
    }
}

@Composable
private fun LanguageMark(option: LanguageOption?) {
    Icon(
        painterResource(option?.flag ?: R.drawable.ic_language_phone),
        contentDescription = null,
        modifier = Modifier.size(24.dp),
        tint = Color.Unspecified,
    )
}