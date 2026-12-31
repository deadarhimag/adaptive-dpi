package org.adaptivedpi.android

import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.requiredSize
import androidx.compose.material3.Text
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isSelected
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp
import org.adaptivedpi.android.designsystem.AdaptiveDpiTheme
import org.adaptivedpi.android.designsystem.ThemeMode
import org.adaptivedpi.android.ui.Screen
import org.adaptivedpi.android.ui.WindowFrame
import org.adaptivedpi.android.ui.useRail
import org.junit.Rule
import org.junit.Test

class AdaptiveLayoutInstrumentedTest {
    @get:Rule val compose = createAndroidComposeRule<MainActivity>()

    @Test
    fun navigationAndPaneWidthFollowWindowAndFontScale() {
        val width = mutableStateOf(380)
        val height = mutableStateOf(640)
        val scale = mutableStateOf(1f)
        compose.runOnUiThread {
            compose.activity.setContent {
                AdaptiveDpiTheme(ThemeMode.System) {
                    BoxWithConstraints(Modifier.fillMaxSize()) {
                        val density = minOf(
                            constraints.maxWidth / width.value.toFloat(),
                            constraints.maxHeight / height.value.toFloat(),
                        )
                        CompositionLocalProvider(LocalDensity provides Density(density, scale.value)) {
                            Box(Modifier.requiredSize(width.value.dp, height.value.dp)) {
                                WindowFrame(Screen.Settings, navigate = {}) { pair ->
                                    val navigation = if (useRail(width.value.dp, height.value.dp)) "rail" else "bottom"
                                    Text("$navigation / ${if (pair) "pair" else "single"}")
                                }
                            }
                        }
                    }
                }
            }
        }
        compose.onNodeWithText("bottom / single").assertIsDisplayed()
        compose.onNodeWithTag("adaptive-bottom-navigation").assertIsDisplayed()
        compose.onNodeWithTag("adaptive-rail-navigation").assertDoesNotExist()
        compose.runOnIdle { width.value = 780 }
        compose.onNodeWithText("rail / pair").assertIsDisplayed()
        compose.onNodeWithTag("adaptive-rail-navigation").assertIsDisplayed()
        compose.onNodeWithTag("adaptive-bottom-navigation").assertDoesNotExist()
        compose.runOnIdle { scale.value = 2f }
        compose.onNodeWithText("rail / single").assertIsDisplayed()
        compose.runOnIdle { width.value = 550; height.value = 430 }
        compose.onNodeWithText("rail / single").assertIsDisplayed()
        compose.onNode(hasText(compose.activity.getString(R.string.settings)) and isSelected()).assertIsDisplayed()
    }
}
