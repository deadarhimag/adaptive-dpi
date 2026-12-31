package org.adaptivedpi.android

import androidx.activity.compose.setContent
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasScrollToIndexAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isDialog
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToIndex
import org.adaptivedpi.android.designsystem.AdaptiveDpiTheme
import org.adaptivedpi.android.designsystem.ThemeMode
import org.adaptivedpi.android.ui.VpnEventJournal
import org.adaptivedpi.android.vpn.diagnostics.VpnEventHistoryState
import org.adaptivedpi.android.vpn.diagnostics.VpnEventType
import org.junit.Rule
import org.junit.Test

class VpnJournalUiInstrumentedTest {
    @get:Rule val compose = createAndroidComposeRule<MainActivity>()

    @Test
    fun opensTheSelectedJournalEventBeyondTheFirstViewport() {
        val targetIndex = 21
        val entries = List(48) { index ->
            val type = if (index == targetIndex) VpnEventType.Started else VpnEventType.Stopped
            VpnJournalFixture.event(index, type)
        }
        val target = entries[targetIndex]
        compose.runOnUiThread {
            compose.activity.setContent {
                AdaptiveDpiTheme(ThemeMode.System) {
                    VpnEventJournal(VpnEventHistoryState(loaded = true, entries = entries)) {
                        error("The journal must not be cleared by opening an event")
                    }
                }
            }
        }

        val row = compose.onNode(hasText(target.type.description) and hasClickAction())
        row.assertDoesNotExist()
        compose.onNode(hasScrollToIndexAction()).performScrollToIndex(targetIndex)
        row.assertIsDisplayed().performClick()

        val inDialog = hasAnyAncestor(isDialog())
        compose.onNode(inDialog and hasText(target.id.toString(), substring = true)).assertIsDisplayed()
        compose.onNode(inDialog and hasText(entries[targetIndex - 1].id.toString(), substring = true)).assertDoesNotExist()
        val close = compose.activity.getString(R.string.diagnostic_close)
        compose.onNode(inDialog and hasText(close) and hasClickAction()).performClick()
        compose.onNode(isDialog()).assertDoesNotExist()
        row.assertIsDisplayed()
    }
}
