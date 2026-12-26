package org.adaptivedpi.android

import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.requiredWidth
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp
import org.adaptivedpi.android.designsystem.AdaptiveDataPanel
import org.adaptivedpi.android.designsystem.AdaptiveDpiTheme
import org.adaptivedpi.android.designsystem.AdaptivePanel
import org.adaptivedpi.android.designsystem.ThemeMode
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test

class DataPanelWidthTest {
    @get:Rule
    val compose = createAndroidComposeRule<MainActivity>()

    @Test
    fun dataPanelWidensTextOnPhoneAndKeepsWideAndStandardPanels() {
        val profiles = listOf(
            Profile("Pixel 7", 364, 1f, 340),
            Profile("Узкое окно", 296, 1f, 272),
            Profile("Крупный текст", 364, 2f, 340),
            Profile("Широкое окно", 552, 1f, 512),
            Profile("Широкое окно, две колонки", 396, 1f, 356),
        ) + listOf(Profile("До перехода", 379, 1f, 355)) +
            (380..396).map { width -> Profile("Переход $width dp", width, 1f, 356) } +
            Profile("После перехода", 397, 1f, 357)
        val current = mutableStateOf(profiles.first())
        val layouts = mutableMapOf<Pair<Profile, Boolean>, TextLayoutResult>()
        compose.runOnUiThread {
            compose.activity.setContent {
                val profile = current.value
                // Один dp соответствует одному px для точной проверки границ.
                CompositionLocalProvider(LocalDensity provides Density(1f, profile.fontScale)) {
                    AdaptiveDpiTheme(ThemeMode.Light) {
                        key(profile) {
                            Box(Modifier.requiredWidth(profile.panelWidth.dp)) {
                                AdaptivePanel {
                                    Text(
                                        VALUE,
                                        Modifier.fillMaxWidth(),
                                        style = MaterialTheme.typography.bodyLarge,
                                        onTextLayout = { layouts[profile to false] = it },
                                    )
                                }
                                AdaptiveDataPanel {
                                    Text(
                                        VALUE,
                                        Modifier.fillMaxWidth(),
                                        style = MaterialTheme.typography.bodyLarge,
                                        onTextLayout = { layouts[profile to true] = it },
                                    )
                                }
                            }
                        }
                    }
                }
            }
        }
        for (profile in profiles) {
            compose.runOnIdle { current.value = profile }
            compose.runOnIdle {
                val standard = layouts.getValue(profile to false)
                val data = layouts.getValue(profile to true)
                assertEquals(profile.name, profile.panelWidth - 40, standard.size.width)
                assertEquals(profile.name, profile.expectedWidth, data.size.width)
                assertEquals(profile.name, standard.layoutInput.style, data.layoutInput.style)
                assertEquals(profile.name, VALUE, data.layoutInput.text.text)
                assertFalse(profile.name, data.hasVisualOverflow)
                assertTrue(profile.name, data.lineCount <= standard.lineCount)
            }
        }
    }

    private data class Profile(val name: String, val panelWidth: Int, val fontScale: Float, val expectedWidth: Int)

    private companion object {
        const val VALUE = "Пакеты TUN 123456789 / 987654321. Байты прямого тракта 12345678901 / 98765432109. " +
            "Соединения 123456. Ошибки 0."
    }
}
