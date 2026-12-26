package org.adaptivedpi.android.ui

import androidx.annotation.StringRes
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.compositionLocalOf
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.Role
import org.adaptivedpi.android.AppSettings
import org.adaptivedpi.android.AppearanceState
import org.adaptivedpi.android.R
import org.adaptivedpi.android.designsystem.Palette
import org.adaptivedpi.android.designsystem.SettingsRadioRow
import org.adaptivedpi.android.designsystem.Spacing
import org.adaptivedpi.android.designsystem.ThemeMode

internal data class AppearanceUi(val state: AppearanceState, val settings: AppSettings)

internal val LocalAppearance = compositionLocalOf<AppearanceUi?> { null }

@Composable
internal fun AppearanceControls(mode: ThemeMode, onModeChange: (ThemeMode) -> Unit) {
    val ui = LocalAppearance.current
    val state = ui?.state
    Column(verticalArrangement = Arrangement.spacedBy(Spacing.md)) {
        if (ui != null && ui.state.readFailed) {
            Text(
                stringResource(R.string.appearance_read_error),
                color = MaterialTheme.colorScheme.error,
            )
            TextButton(onClick = { ui.settings.retryAppearanceRead() }) {
                Text(stringResource(R.string.appearance_retry))
            }
            return@Column
        }
        Text(stringResource(R.string.theme), style = MaterialTheme.typography.titleMedium)
        Column(Modifier.selectableGroup()) {
            for (choice in ThemeMode.entries) {
                SettingsRadioRow(selected = choice == mode, onClick = { onModeChange(choice) }) {
                    Text(stringResource(choice.label()))
                }
            }
        }
        if (ui != null) {
            val appearance = ui.state.value
            Text(stringResource(R.string.appearance_palette), style = MaterialTheme.typography.titleMedium)
            Column(Modifier.selectableGroup()) {
                for (palette in Palette.entries) {
                    SettingsRadioRow(
                        selected = palette == appearance.palette,
                        onClick = { ui.settings.savePalette(palette) },
                    ) {
                        Text(stringResource(palette.label()))
                    }
                }
            }
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .heightIn(min = Spacing.touchTarget)
                    .toggleable(
                        value = appearance.blackInDark,
                        role = Role.Switch,
                        onValueChange = { ui.settings.saveBlackInDark(it) },
                    ),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Spacing.md),
            ) {
                Text(stringResource(R.string.appearance_black), Modifier.weight(1f))
                Switch(checked = appearance.blackInDark, onCheckedChange = null)
            }
        }
        if (state?.writeFailed == true) {
            Text(
                stringResource(R.string.appearance_write_error),
                color = MaterialTheme.colorScheme.error,
            )
        } else if (state?.saving == true) {
            Text(
                stringResource(R.string.appearance_saving),
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

@Composable
internal fun appearanceSummary(mode: ThemeMode): String {
    val modeLabel = stringResource(mode.label())
    val state = LocalAppearance.current?.state ?: return modeLabel
    if (state.readFailed) return stringResource(R.string.appearance_read_summary)
    val paletteLabel = stringResource(state.value.palette.label())
    val summary = stringResource(R.string.appearance_summary, modeLabel, paletteLabel)
    return if (state.value.blackInDark) stringResource(R.string.appearance_summary_black, summary) else summary
}

@StringRes
private fun ThemeMode.label(): Int = when (this) {
    ThemeMode.System -> R.string.theme_system
    ThemeMode.Light -> R.string.theme_light
    ThemeMode.Dark -> R.string.theme_dark
}

@StringRes
private fun Palette.label(): Int = when (this) {
    Palette.Classic -> R.string.palette_classic
    Palette.Ocean -> R.string.palette_ocean
    Palette.Lavender -> R.string.palette_lavender
    Palette.Graphite -> R.string.palette_graphite
    Palette.Amber -> R.string.palette_amber
}
