package org.adaptivedpi.android

import android.util.Log
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import org.adaptivedpi.android.designsystem.AdaptiveDpiTheme
import org.adaptivedpi.android.designsystem.ThemeMode
import org.adaptivedpi.android.ui.JournalPanes
import org.adaptivedpi.android.vpn.diagnostics.VpnEventHistoryState
import org.adaptivedpi.android.vpn.diagnostics.VpnEventType
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test

class VpnJournalSummaryInstrumentedTest {
    @get:Rule val compose = createAndroidComposeRule<MainActivity>()

    @Test
    fun vpnJournalSummaryUpdatesAfterLossAndRecoveryWithoutReopening() {
        val empty = VpnEventHistoryState(loaded = true)
        val shown = mutableStateOf(empty)
        val partialEntries = listOf(
            VpnJournalFixture.event(VpnEventType.PermissionGranted),
            VpnJournalFixture.event(VpnEventType.Started),
            VpnJournalFixture.event(VpnEventType.StartError),
        )
        val restoredEntries = listOf(
            VpnJournalFixture.event(VpnEventType.Stopped),
            VpnJournalFixture.event(VpnEventType.PermissionDenied),
            VpnJournalFixture.event(VpnEventType.SystemRevoked),
            VpnJournalFixture.event(VpnEventType.InterruptedSession),
        )
        assertEquals(7, (partialEntries + restoredEntries).map { it.id }.toSet().size)
        val losses = listOf(
            "storageError" to empty.copy(storageError = true),
            "unreadableRecords" to empty.copy(unreadableRecords = 1),
            "droppedInformational" to empty.copy(droppedInformational = 1),
            "droppedCritical" to empty.copy(droppedCritical = 1),
        )

        compose.runOnUiThread {
            compose.activity.setContent {
                AdaptiveDpiTheme(ThemeMode.Light) {
                    JournalPanes(pair = false, history = shown.value, onClear = {}, modalAbove = false) { journal ->
                        Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState())) { journal() }
                    }
                }
            }
        }

        val scope = string(R.string.vpn_journal_summary_scope)
        val partial = string(R.string.vpn_journal_summary_partial)
        val unknown = string(R.string.vpn_journal_summary_unknown)
        val states = listOf(scope, partial, unknown)
        val counters = listOf(
            R.string.vpn_journal_summary_total, R.string.vpn_journal_summary_info,
            R.string.vpn_journal_summary_warning, R.string.vpn_journal_summary_error,
        )
        val counterLabels = counters.map { string(it).substringBefore("%1\$d").trimEnd() }

        fun observedText(matcher: SemanticsMatcher): List<String> =
            compose.onAllNodes(matcher).fetchSemanticsNodes().flatMap { node ->
                node.config[SemanticsProperties.Text].map { it.text }
            }

        fun verifySummary(stage: String, loss: String, state: String, counts: List<Int>) {
            val observedStates = states.flatMap { observedText(hasText(it)) }
            val observedCounts = counterLabels.flatMap { observedText(hasText(it, substring = true)) }
            assertEquals("$stage/$loss", listOf(state), observedStates)
            val expectedCounts = counters.zip(counts).map { (id, n) -> compose.activity.getString(id, n) }
            assertEquals("$stage/$loss", expectedCounts, observedCounts)
            compose.onNodeWithText(string(R.string.vpn_journal_hide_summary)).assertExists()
            compose.onNodeWithText(string(R.string.vpn_journal_show_summary)).assertDoesNotExist()
            val checkedCounts = if (observedCounts.isEmpty()) "absent" else counts.joinToString("/")
            Log.i("StatReq001", "stage=$stage loss=$loss counts=$checkedCounts")
        }

        compose.onNodeWithText(string(R.string.vpn_journal_show_summary)).performScrollTo().performClick()
        verifySummary("ZERO", "none", scope, listOf(0, 0, 0, 0))

        for ((loss, snapshot) in losses) {
            compose.runOnIdle { shown.value = snapshot }
            verifySummary("UNKNOWN", loss, unknown, emptyList())
            compose.runOnIdle { shown.value = snapshot.copy(entries = partialEntries) }
            verifySummary("PARTIAL", loss, partial, listOf(3, 2, 0, 1))
            compose.runOnIdle { shown.value = empty.copy(entries = restoredEntries) }
            verifySummary("FULL", loss, scope, listOf(4, 1, 3, 0))
        }
    }

    private fun string(id: Int): String = compose.activity.getString(id)
}
