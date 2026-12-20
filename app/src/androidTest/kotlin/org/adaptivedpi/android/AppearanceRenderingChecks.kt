package org.adaptivedpi.android

import android.content.res.Configuration
import androidx.activity.compose.setContent
import androidx.compose.material3.ColorScheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.test.junit4.AndroidComposeTestRule
import org.adaptivedpi.android.designsystem.AdaptiveDpiTheme
import org.adaptivedpi.android.designsystem.Appearance
import org.adaptivedpi.android.designsystem.Palette
import org.adaptivedpi.android.designsystem.StatusColors
import org.adaptivedpi.android.designsystem.ThemeMode
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals

internal object AppearanceRenderingChecks {
    // Вызывать после остальных проверок, поскольку Activity отображает тестовую композицию.
    fun verify(compose: AndroidComposeTestRule<*, MainActivity>) {
        paletteAndBlackBackgroundFollowTheEffectiveLighting(compose)
    }

    private fun paletteAndBlackBackgroundFollowTheEffectiveLighting(
        compose: AndroidComposeTestRule<*, MainActivity>,
    ) {
        val appearance = mutableStateOf(Appearance(ThemeMode.System, Palette.Ocean, true))
        val systemNight = mutableStateOf(false)
        lateinit var scheme: ColorScheme
        lateinit var statusColors: StatusColors
        compose.runOnUiThread {
            compose.activity.setContent {
                val configuration = Configuration(LocalConfiguration.current)
                val nightFlag = if (systemNight.value) Configuration.UI_MODE_NIGHT_YES else Configuration.UI_MODE_NIGHT_NO
                configuration.uiMode = (configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK.inv()) or nightFlag
                CompositionLocalProvider(LocalConfiguration provides configuration) {
                    AdaptiveDpiTheme(appearance.value) {
                        val colors = MaterialTheme.colorScheme
                        val status = AdaptiveDpiTheme.statusColors
                        SideEffect {
                            scheme = colors
                            statusColors = status
                        }
                    }
                }
            }
        }
        compose.runOnIdle {
            assertEquals(Color(0xFFF4F9FF), scheme.surface)
            assertEquals(Color(0xFF075BA8), scheme.primary)
            systemNight.value = true
        }
        compose.runOnIdle {
            assertEquals(Color.Black, scheme.surface)
            assertEquals(Color(0xFF92CBFF), scheme.primary)
            assertEquals(Color(0xFF192C42), scheme.surfaceContainerHigh)
            appearance.value = appearance.value.copy(palette = Palette.Amber)
        }
        compose.runOnIdle {
            assertEquals(Color.Black, scheme.background)
            assertEquals(Color(0xFFFFAA76), scheme.primary)
            assertEquals(Color(0xFF8FD9A3), statusColors.working)
            assertEquals(Color(0xFFEBC15B), statusColors.fixing)
            assertNotEquals(scheme.primary, statusColors.fixing)
            appearance.value = appearance.value.copy(blackInDark = false)
        }
        compose.runOnIdle {
            assertEquals(Color(0xFF1E150F), scheme.surface)
            assertEquals(Color(0xFFFFAA76), scheme.primary)
            appearance.value = appearance.value.copy(mode = ThemeMode.Light, blackInDark = true)
        }
        compose.runOnIdle {
            assertEquals(Color(0xFFFFF8F2), scheme.surface)
            assertEquals(Color(0xFF943908), scheme.primary)
        }
    }
}
