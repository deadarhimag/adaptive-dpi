package org.adaptivedpi.android

import android.app.Activity
import android.app.Instrumentation
import android.content.Context
import android.content.Intent
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasAnyDescendant
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isDialog
import androidx.compose.ui.test.isEnabled
import androidx.compose.ui.test.isSelected
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.lifecycle.ViewModelProvider
import androidx.test.platform.app.InstrumentationRegistry
import org.adaptivedpi.android.designsystem.AdaptiveDpiTheme
import org.adaptivedpi.android.designsystem.ThemeMode
import org.adaptivedpi.android.ui.AboutScreen
import org.adaptivedpi.android.ui.DiagnosticHistory
import org.adaptivedpi.android.ui.VpnSwitchDialog
import org.adaptivedpi.android.vpn.VpnController
import org.adaptivedpi.android.vpn.VpnState
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticCode
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticErrorReportSnapshot
import org.adaptivedpi.android.vpn.diagnostics.VpnDiagnostics
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import java.io.File
import java.util.UUID
import java.util.concurrent.ConcurrentLinkedQueue

class BuildAndDiagnosticsUiTest {
    @get:Rule val compose = createAndroidComposeRule<MainActivity>()

    @Test
    fun uiTracksTheRunningServiceAndReturnsToIdleAfterStop() {
        try {
            compose.onNodeWithText(string(R.string.vpn_start)).performScrollTo().performClick()
            compose.waitUntil(timeoutMillis = 10_000) { VpnController.state.value == VpnState.TestSessionRunning }
            compose.onNodeWithText(string(R.string.vpn_test_session_running)).assertIsDisplayed()
            compose.onNodeWithText(string(R.string.vpn_stop)).performClick()
            compose.waitUntil(timeoutMillis = 10_000) { VpnController.state.value == VpnState.Idle }
            compose.onNodeWithText(string(R.string.vpn_idle)).assertIsDisplayed()
        } finally {
            compose.runOnIdle { VpnController.stop() }
        }
    }

    @Test
    fun diagnosticsShowsExportAndVpnHistoryWithoutScrollingPastTheStatus() {
        // Нижняя панель навигации не прокручивается.
        compose.onNodeWithText(string(R.string.diagnostics)).performClick()
        val export = string(R.string.diagnostic_export_all)
        val action = hasText(export) and isEnabled()
        compose.waitUntil(timeoutMillis = 5_000) { compose.onAllNodes(action).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText(export).assertIsDisplayed()
        compose.onNodeWithText(string(R.string.vpn_journal_title)).assertIsDisplayed()

        compose.onNodeWithText(export).performClick()
        compose.onNodeWithText(string(R.string.diagnostic_preview)).assertIsDisplayed()
        compose.onNodeWithText(string(R.string.diagnostic_save)).assertIsDisplayed()
        compose.onNodeWithText(string(R.string.diagnostic_share)).assertIsDisplayed()
        compose.onNodeWithText(string(R.string.cancel)).performClick()
        compose.onNodeWithText(string(R.string.diagnostic_preview)).assertDoesNotExist()
        compose.onNodeWithText(string(R.string.diagnostic_history)).performScrollTo().assertIsDisplayed()
        assertErrorHistoryReadStates()
    }

    private fun assertErrorHistoryReadStates() {
        val history = mutableStateOf(DiagnosticErrorReportSnapshot())
        val previous = VpnDiagnostics.events.value.map { it.id }.toSet()
        VpnDiagnostics.record(DiagnosticCode.SaveFailed)
        compose.waitUntil(timeoutMillis = 5_000) {
            VpnDiagnostics.events.value.any { it.id !in previous && it.code == DiagnosticCode.SaveFailed }
        }
        val event = VpnDiagnostics.events.value.first { it.id !in previous && it.code == DiagnosticCode.SaveFailed }
        var opened: java.util.UUID? = null
        try {
            compose.runOnUiThread {
                compose.activity.setContent {
                    AdaptiveDpiTheme(ThemeMode.System) {
                        DiagnosticHistory(history.value) { opened = it.id }
                    }
                }
            }
            val loading = compose.onNodeWithText(string(R.string.diagnostic_history_loading))
            val empty = compose.onNodeWithText(string(R.string.diagnostic_empty))
            val readError = compose.onNodeWithText(string(R.string.diagnostic_history_read_error))
            val partial = compose.onNodeWithText(string(R.string.diagnostic_history_partial))
            loading.assertIsDisplayed()
            empty.assertDoesNotExist()
            compose.runOnIdle { history.value = DiagnosticErrorReportSnapshot(historyRead = false) }
            readError.assertIsDisplayed()
            empty.assertDoesNotExist()
            compose.runOnIdle {
                history.value = DiagnosticErrorReportSnapshot(listOf(event), unreadableRecords = 1, historyRead = true)
            }
            partial.assertIsDisplayed()
            readError.assertDoesNotExist()
            val row = compose.onNode(hasText(string(R.string.diagnostic_code_save_failed)) and hasClickAction())
            row.performClick()
            compose.runOnIdle {
                assertEquals(event.id, opened)
                history.value = DiagnosticErrorReportSnapshot(listOf(event), historyRead = true)
            }
            partial.assertDoesNotExist()
            row.assertIsDisplayed()
            compose.runOnIdle { history.value = DiagnosticErrorReportSnapshot(historyRead = true) }
            empty.assertIsDisplayed()
            row.assertDoesNotExist()
        } finally {
            VpnDiagnostics.acknowledge(event.id)
        }
    }

    @Test
    fun individualErrorUsesTheSameExportActionsAndReturnsToItsReportOnCancel() {
        val previous = VpnDiagnostics.events.value.map { it.id }.toSet()
        val reportDialog = isDialog() and hasAnyDescendant(hasText(string(R.string.diagnostic_code_save_failed)))
        val inReport = hasAnyAncestor(reportDialog)
        val exportDialog = isDialog() and
            hasAnyDescendant(hasText(string(R.string.diagnostic_export_error)) and !hasClickAction())
        val inExport = hasAnyAncestor(exportDialog)
        val technical = inReport and
            hasText(string(R.string.diagnostic_technical)) and hasClickAction() and isEnabled()
        var eventId: UUID? = null
        var newerEventId: UUID? = null
        VpnDiagnostics.record(DiagnosticCode.SaveFailed)
        try {
            // Публикация события может опережать появление диалога в семантике Compose.
            compose.waitUntil(timeoutMillis = 5_000) {
                val event = VpnDiagnostics.events.value.firstOrNull {
                    it.id !in previous && it.code == DiagnosticCode.SaveFailed
                } ?: return@waitUntil false
                eventId = event.id
                compose.onAllNodes(technical).fetchSemanticsNodes().size == 1
            }
            val originalId = checkNotNull(eventId)
            val originalReport = hasText(originalId.toString(), substring = true)
            compose.onNode(technical).performClick()
            compose.onNode(inReport and originalReport).assertExists()
            compose.onNode(inReport and hasText(string(R.string.diagnostic_export_error)) and hasClickAction())
                .performScrollTo().performClick()
            compose.onNode(inExport and hasText(string(R.string.diagnostic_save))).assertIsDisplayed()
            compose.onNode(inExport and hasText(string(R.string.diagnostic_share))).assertIsDisplayed()

            val beforeNewEvent = VpnDiagnostics.events.value.map { it.id }.toSet()
            VpnDiagnostics.record(DiagnosticCode.ShareFailed)
            compose.waitUntil(timeoutMillis = 5_000) {
                val entries = VpnDiagnostics.errorHistory.value.entries
                val newer = entries.firstOrNull {
                    it.id !in beforeNewEvent && it.code == DiagnosticCode.ShareFailed && !it.acknowledged
                } ?: return@waitUntil false
                newerEventId = newer.id
                entries.indexOfFirst { it.id == originalId && !it.acknowledged } > entries.indexOf(newer)
            }
            val newerReport = hasText(checkNotNull(newerEventId).toString(), substring = true)
            // MainActivity собирает именно errorHistory. Дожидаемся обработки обновления перед Cancel.
            compose.waitForIdle()
            compose.onNode(inExport and hasText(string(R.string.cancel))).performClick()
            compose.onNode(inReport and hasText(string(R.string.diagnostic_preview))).assertExists()
            compose.onNode(inReport and originalReport).assertExists()
            compose.onNode(hasAnyAncestor(isDialog()) and newerReport).assertDoesNotExist()
        } finally {
            val recorded = listOfNotNull(eventId, newerEventId)
            recorded.forEach(VpnDiagnostics::acknowledge)
            compose.waitUntil(timeoutMillis = 5_000) {
                VpnDiagnostics.events.value.none { it.id in recorded && !it.acknowledged }
            }
        }
    }

    @Test
    fun transportExportOffersSaveShareAndCancelFromOneButton() {
        // Нижняя панель навигации не прокручивается.
        compose.onNodeWithText(string(R.string.diagnostics)).performClick()
        val label = hasText(string(R.string.transport_export)) and hasClickAction()
        val export = compose.onNode(label)
        val title = hasText(string(R.string.transport_export)) and !hasClickAction()
        val transportDialog = isDialog() and hasAnyDescendant(title)
        val withinDialog = hasAnyAncestor(transportDialog)
        val dialogTitle = title and withinDialog
        val saveAction = hasText(string(R.string.diagnostic_save)) and withinDialog and hasClickAction()
        val shareAction = hasText(string(R.string.diagnostic_share)) and withinDialog and hasClickAction()
        val cancelAction = hasText(string(R.string.cancel)) and withinDialog and hasClickAction()
        fun awaitExportDialog() {
            compose.waitUntil(timeoutMillis = 5_000) {
                compose.onAllNodes(dialogTitle).fetchSemanticsNodes().size == 1 &&
                    compose.onAllNodes(saveAction and isEnabled()).fetchSemanticsNodes().size == 1 &&
                    compose.onAllNodes(shareAction and isEnabled()).fetchSemanticsNodes().size == 1 &&
                    compose.onAllNodes(cancelAction and isEnabled()).fetchSemanticsNodes().size == 1
            }
        }
        compose.waitUntil(timeoutMillis = 5_000) {
            compose.onAllNodes(label and isEnabled()).fetchSemanticsNodes().size == 1
        }
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val launches = ConcurrentLinkedQueue<Intent>()
        val monitor = object : Instrumentation.ActivityMonitor() {
            override fun onStartActivity(intent: Intent): Instrumentation.ActivityResult? {
                if (intent.action != Intent.ACTION_CREATE_DOCUMENT && intent.action != Intent.ACTION_CHOOSER) return null
                launches.add(Intent(intent))
                return Instrumentation.ActivityResult(Activity.RESULT_CANCELED, null)
            }
        }
        val cache = File(compose.activity.cacheDir, "diagnostic-reports")
        val existingFiles = cache.list().orEmpty().toSet()
        val owner = compose.runOnIdle {
            ViewModelProvider(compose.activity)[DiagnosticSnapshotPreparation::class.java]
        }
        instrumentation.addMonitor(monitor)
        try {
            export.performScrollTo().performClick()
            awaitExportDialog()
            compose.onNode(dialogTitle).assertIsDisplayed()
            compose.onNode(saveAction).assertIsDisplayed()
            compose.onNode(shareAction).assertIsDisplayed()
            compose.onNode(cancelAction).performClick()
            compose.onNode(saveAction).assertDoesNotExist()
            assertTrue(launches.isEmpty())
            assertTrue(cache.list().orEmpty().all { it in existingFiles })

            export.performClick()
            awaitExportDialog()
            compose.onNode(saveAction).performClick()
            compose.waitUntil(timeoutMillis = 5_000) { launches.isNotEmpty() }
            val save = launches.remove()
            assertEquals(Intent.ACTION_CREATE_DOCUMENT, save.action)
            assertEquals("text/plain", save.type)
            assertEquals(DiagnosticExports.TRANSPORT_FILE_NAME, save.getStringExtra(Intent.EXTRA_TITLE))
            compose.onNode(saveAction).assertDoesNotExist()
            compose.waitUntil(timeoutMillis = 5_000) { compose.runOnIdle { !owner.busy } }

            export.performClick()
            awaitExportDialog()
            compose.onNode(shareAction).performClick()
            compose.waitUntil(timeoutMillis = 5_000) { launches.isNotEmpty() }
            val share = launches.remove()
            assertEquals(Intent.ACTION_CHOOSER, share.action)
            assertEquals("content", checkNotNull(share.clipData).getItemAt(0).uri.scheme)
            compose.onNode(shareAction).assertDoesNotExist()
        } finally {
            instrumentation.removeMonitor(monitor)
        }
    }

    @Test
    fun aboutShowsBuildNumberAndPackagedCommit() {
        compose.onNodeWithText(string(R.string.settings)).performClick()
        compose.onNodeWithText(string(R.string.about_title)).performScrollTo().performClick()

        val activity = compose.activity
        @Suppress("DEPRECATION")
        val info = activity.packageManager.getPackageInfo(activity.packageName, 0)
        val revision = string(R.string.build_git_revision)
        val expectedCommit = if (revision == "unknown") string(R.string.about_unknown) else revision.take(12)
        val build = string(R.string.build_number)
        val expectedBuild = if (build == "local") {
            activity.getString(R.string.about_local_build, info.longVersionCode.toString())
        } else {
            activity.getString(R.string.about_build, build)
        }

        compose.onNodeWithText(activity.getString(R.string.about_version, info.versionName)).assertIsDisplayed()
        compose.onNodeWithText(expectedBuild).assertIsDisplayed()
        compose.onNodeWithText(activity.getString(R.string.about_git_commit, expectedCommit)).assertIsDisplayed()

        assertPackagedLwipNotice()
        assertMissingNativeNotice()
    }

    @Test
    fun bottomNavigationOpensSectionsAndKeepsSettingsSelectedInsideItsSubscreens() {
        compose.onNodeWithText(string(R.string.vpn_start)).assertExists()
        compose.onNodeWithText(string(R.string.diagnostics)).performClick()
        compose.onNode(hasText(string(R.string.diagnostics)) and isSelected()).assertExists()
        compose.onNodeWithText(string(R.string.diagnostic_export_all)).assertExists()

        compose.onNodeWithText(string(R.string.settings)).performClick()
        compose.onNodeWithText(string(R.string.theme)).assertExists()
        val beforeCancel = DiagnosticExports.epoch
        compose.onNodeWithText(string(R.string.logs_clear)).performScrollTo().performClick()
        compose.onNodeWithText(string(R.string.logs_clear_title)).assertIsDisplayed()
        compose.onNodeWithText(string(R.string.cancel)).performClick()
        compose.onNodeWithText(string(R.string.logs_clear_title)).assertDoesNotExist()
        assertEquals(beforeCancel, DiagnosticExports.epoch)
        compose.onNodeWithText(string(R.string.about_title)).performScrollTo().performClick()
        compose.onNodeWithText(string(R.string.about_licenses)).assertExists()
        compose.onNode(hasText(string(R.string.settings)) and isSelected()).assertExists()

        compose.onNodeWithText(string(R.string.nav_home)).performClick()
        compose.onNode(hasText(string(R.string.nav_home)) and isSelected()).assertExists()
        compose.onNodeWithText(string(R.string.vpn_start)).assertExists()
    }

    private fun assertPackagedLwipNotice() {
        val expected = compose.activity.assets.open("native-licenses/lwip.txt")
            .bufferedReader(Charsets.UTF_8).use { it.readText() }
        assertTrue(expected.isNotBlank())
        compose.onNode(hasText("lwIP") and hasClickAction()).performScrollTo().performClick()
        assertNoticeDisplayed(expected)
        compose.onNodeWithText(string(R.string.diagnostic_close)).performClick()
        compose.onNodeWithText(expected).assertDoesNotExist()
    }

    private fun assertMissingNativeNotice() {
        val assets = compose.activity.assets
        compose.runOnIdle {
            compose.activity.setContent {
                AdaptiveDpiTheme(ThemeMode.System) {
                    Column(Modifier.verticalScroll(rememberScrollState())) {
                        AboutScreen(openNotice = { assets.open("native-licenses/l03-test-missing.txt") })
                    }
                }
            }
        }
        compose.onNode(hasText("lwIP") and hasClickAction()).performScrollTo().performClick()
        assertNoticeDisplayed(string(R.string.about_notice_unavailable))
    }

    private fun assertNoticeDisplayed(expected: String) {
        val text = hasText(expected)
        compose.waitUntil(timeoutMillis = 5_000) {
            compose.onAllNodes(text).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNode(text).assertIsDisplayed()
    }

    @Test
    fun appearanceSettingsPreserveUnknownFieldsAndRestoreFailedWrites() {
        AppearanceSettingsChecks.verify(compose.activity.applicationContext)
    }

    @Test
    fun themeChoiceIsAppliedImmediatelyAndStored() {
        val app = compose.activity.application as AdaptiveDpiApplication
        val stored = app.getSharedPreferences(AppSettings.FILE_NAME, Context.MODE_PRIVATE)
        val original = app.settings.appearance.value.value.mode
        val initiallyAbsent = listOf("theme", "appearance_palette", "appearance_black_in_dark")
            .filterNot(stored::contains)
        check(!stored.contains("theme") || stored.all["theme"] == original.name)
        try {
            compose.onNodeWithText(string(R.string.settings)).performClick()
            compose.onNodeWithText(string(R.string.theme_dark)).performScrollTo().performClick()
            compose.waitUntil(timeoutMillis = 5_000) { stored.getString("theme", null) == "Dark" }
            compose.onNode(hasText(string(R.string.theme_dark)) and isSelected()).assertExists()

            compose.onNodeWithText(string(R.string.theme_light)).performScrollTo().performClick()
            compose.waitUntil(timeoutMillis = 5_000) { stored.getString("theme", null) == "Light" }
            compose.onNode(hasText(string(R.string.theme_light)) and isSelected()).assertExists()
        } finally {
            compose.runOnIdle { app.settings.saveTheme(original) }
            compose.waitUntil(5_000) { !app.settings.appearance.value.saving }
            if (initiallyAbsent.isNotEmpty()) {
                val editor = stored.edit()
                initiallyAbsent.forEach(editor::remove)
                org.junit.Assert.assertTrue(editor.commit())
            }
        }
    }

    @Test
    fun anotherVpnDialogOffersThreeIndependentActions() {
        val actions = mutableListOf<String>()
        compose.runOnUiThread {
            compose.activity.setContent {
                AdaptiveDpiTheme(ThemeMode.System) {
                    VpnSwitchDialog(
                        restricted = false,
                        onSwitch = { actions += "switch" },
                        onVpnSettings = { actions += "settings" },
                        onDismiss = { actions += "cancel" },
                    )
                }
            }
        }
        compose.onNodeWithText(string(R.string.vpn_switch_title)).assertIsDisplayed()
        compose.onNodeWithText(string(R.string.vpn_switch_cancel)).performClick()
        compose.onNodeWithText(string(R.string.vpn_switch_settings)).performClick()
        compose.onNodeWithText(string(R.string.vpn_switch_confirm)).performClick()
        compose.runOnIdle { org.junit.Assert.assertEquals(listOf("cancel", "settings", "switch"), actions) }
    }

    @Test
    fun configurationRestrictionOffersSettingsWithoutSwitching() {
        compose.runOnUiThread {
            compose.activity.setContent {
                AdaptiveDpiTheme(ThemeMode.System) {
                    VpnSwitchDialog(
                        restricted = true,
                        onSwitch = { error("VPN ограничен системой") },
                        onVpnSettings = {},
                        onDismiss = {},
                    )
                }
            }
        }
        compose.onNodeWithText(string(R.string.vpn_switch_restricted_title)).assertIsDisplayed()
        compose.onNodeWithText(string(R.string.vpn_switch_settings)).assertIsDisplayed()
        compose.onNodeWithText(string(R.string.vpn_switch_confirm)).assertDoesNotExist()
    }

    private fun string(id: Int): String = compose.activity.getString(id)
}
