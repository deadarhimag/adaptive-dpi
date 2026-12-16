package org.adaptivedpi.android

import android.app.Activity
import android.app.Instrumentation
import android.content.Context
import android.content.Intent
import android.content.SharedPreferences
import android.os.Process
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isEnabled
import androidx.compose.ui.test.isSelected
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.test.platform.app.InstrumentationRegistry
import kotlinx.coroutines.runBlocking
import org.adaptivedpi.android.designsystem.AdaptiveDpiTheme
import org.adaptivedpi.android.designsystem.ThemeMode
import org.adaptivedpi.android.ui.DiagnosticHistory
import org.adaptivedpi.android.ui.VpnEventJournal
import org.adaptivedpi.android.ui.VpnSwitchDialog
import org.adaptivedpi.android.vpn.VpnController
import org.adaptivedpi.android.vpn.VpnState
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticCode
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticHistorySnapshot
import org.adaptivedpi.android.vpn.diagnostics.VpnDiagnostics
import org.adaptivedpi.android.vpn.diagnostics.VpnEventHistoryState
import org.adaptivedpi.android.vpn.diagnostics.VpnEventType
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import java.io.File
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
        compose.onNodeWithText(string(R.string.vpn_journal_show_summary)).performScrollTo().performClick()
        compose.onNodeWithText(string(R.string.vpn_journal_hide_summary)).assertIsDisplayed().performClick()

        compose.onNodeWithText(export).performScrollTo().performClick()
        compose.onNodeWithText(string(R.string.diagnostic_preview)).assertIsDisplayed()
        compose.onNodeWithText(string(R.string.diagnostic_save)).assertIsDisplayed()
        compose.onNodeWithText(string(R.string.diagnostic_share)).assertIsDisplayed()
        compose.onNodeWithText(string(R.string.cancel)).performClick()
        compose.onNodeWithText(string(R.string.diagnostic_preview)).assertDoesNotExist()
        compose.onNodeWithText(string(R.string.diagnostic_history)).performScrollTo().assertIsDisplayed()
    }

    @Test
    fun vpnJournalSummarySeparatesMeasuredPartialAndUnknownInBothThemes() {
        val history = mutableStateOf(VpnEventHistoryState(droppedCritical = 1))
        val errors = mutableStateOf(DiagnosticHistorySnapshot())
        val previousErrors = VpnDiagnostics.history.value.entries.map { it.id }.toSet()
        VpnDiagnostics.recordAsync(DiagnosticCode.VpnCleanupDelayed)
        compose.waitUntil(timeoutMillis = 5_000) {
            VpnDiagnostics.history.value.entries.any { it.id !in previousErrors && it.code == DiagnosticCode.VpnCleanupDelayed }
        }
        val savedError = VpnDiagnostics.history.value.entries.first {
            it.id !in previousErrors && it.code == DiagnosticCode.VpnCleanupDelayed
        }
        val mode = mutableStateOf(ThemeMode.Light)
        val empty = VpnEventHistoryState(loaded = true)
        val entries = listOf(
            VpnJournalFixture.event(VpnEventType.PermissionGranted),
            VpnJournalFixture.event(VpnEventType.Stopped),
            VpnJournalFixture.event(VpnEventType.SystemRevoked),
            VpnJournalFixture.event(VpnEventType.StartError),
        )
        val incomplete = listOf(
            empty.copy(storageError = true),
            empty.copy(droppedInformational = 1),
            empty.copy(droppedCritical = 1),
            empty.copy(unreadableRecords = 1),
        )
        val show = string(R.string.vpn_journal_show_summary)
        val hide = string(R.string.vpn_journal_hide_summary)
        val partial = string(R.string.vpn_journal_summary_partial)
        val unknown = string(R.string.vpn_journal_summary_unknown)
        val zero = compose.activity.getString(R.string.vpn_journal_summary_total, 0)
        val four = compose.activity.getString(R.string.vpn_journal_summary_total, 4)
        val info = compose.activity.getString(R.string.vpn_journal_summary_info, 2)
        val warning = compose.activity.getString(R.string.vpn_journal_summary_warning, 1)
        val error = compose.activity.getString(R.string.vpn_journal_summary_error, 1)

        compose.runOnUiThread {
            compose.activity.setContent {
                AdaptiveDpiTheme(mode.value) {
                    Column(Modifier.verticalScroll(rememberScrollState())) {
                        VpnEventJournal(history.value, onClear = {})
                        DiagnosticHistory(errors.value) {}
                    }
                }
            }
        }

        for (theme in listOf(ThemeMode.Light, ThemeMode.Dark)) {
            compose.runOnIdle {
                mode.value = theme
                history.value = VpnEventHistoryState(droppedCritical = 1)
                errors.value = DiagnosticHistorySnapshot()
            }
            val unknownErrors = string(R.string.diagnostic_history_incomplete)
            val emptyErrors = string(R.string.diagnostic_empty)
            compose.onNodeWithText(unknownErrors).assertExists()
            compose.onNodeWithText(emptyErrors).assertDoesNotExist()
            compose.runOnIdle { errors.value = DiagnosticHistorySnapshot(loaded = true) }
            compose.onNodeWithText(emptyErrors).assertExists()
            compose.onNodeWithText(unknownErrors).assertDoesNotExist()
            compose.runOnIdle {
                errors.value = DiagnosticHistorySnapshot(listOf(savedError), loaded = true, unreadableRecords = 1)
            }
            compose.onNodeWithText(unknownErrors).assertExists()
            compose.onNodeWithText(savedError.code.description).assertExists()
            compose.onNodeWithText(emptyErrors).assertDoesNotExist()
            compose.onNodeWithText(string(R.string.vpn_journal_loading)).assertIsDisplayed()
            compose.onNodeWithText(show).assertDoesNotExist()
            compose.onNodeWithText(zero).assertDoesNotExist()

            compose.runOnIdle { history.value = empty }
            compose.onNodeWithText(show).performScrollTo().performClick()
            compose.onNodeWithText(string(R.string.vpn_journal_summary_scope)).assertIsDisplayed()
            compose.onNodeWithText(zero).assertExists()
            compose.onNodeWithText(partial).assertDoesNotExist()
            compose.onNodeWithText(unknown).assertDoesNotExist()

            compose.runOnIdle { history.value = empty.copy(entries = entries) }
            for (count in listOf(four, info, warning, error)) {
                compose.onNodeWithText(count).assertExists()
            }

            val allLevels = string(R.string.vpn_journal_filter_all)
            val warningLevel = string(R.string.vpn_journal_filter_warning)
            val errorLevel = string(R.string.vpn_journal_filter_error)
            val noMatch = string(R.string.vpn_journal_filter_empty)
            val visibleCount = compose.activity.getString(R.string.vpn_journal_filter_count, 1, 4)
            val warningEvent = VpnEventType.SystemRevoked.description
            val errorEvent = VpnEventType.StartError.description
            compose.onNodeWithText(warningLevel).performScrollTo().performClick()
            compose.onNode(hasText(warningLevel) and isSelected()).assertExists()
            compose.onNodeWithText(visibleCount).assertExists()
            compose.onNodeWithText(four).assertExists()
            compose.onNodeWithText(errorEvent).assertDoesNotExist()
            compose.onNodeWithText(warningEvent).performScrollTo().performClick()
            compose.onNodeWithText(string(R.string.diagnostic_technical)).assertIsDisplayed()
            compose.onNodeWithText(string(R.string.diagnostic_close)).performClick()
            compose.onNodeWithText(errorLevel).performScrollTo().performClick()
            compose.onNode(hasText(errorLevel) and isSelected()).assertExists()
            compose.onNodeWithText(visibleCount).assertExists()
            compose.onNodeWithText(errorEvent).assertExists()
            compose.onNodeWithText(warningEvent).assertDoesNotExist()

            val infoLevel = string(R.string.vpn_journal_filter_info)
            val infoCount = compose.activity.getString(R.string.vpn_journal_filter_count, 2, 4)
            compose.onNodeWithText(infoLevel).performScrollTo().performClick()
            compose.onNode(hasText(infoLevel) and isSelected()).assertExists()
            compose.onNodeWithText(infoCount).assertExists()
            compose.onNodeWithText(VpnEventType.PermissionGranted.description).assertExists()
            compose.onNodeWithText(VpnEventType.Stopped.description).assertExists()
            compose.onNodeWithText(warningEvent).assertDoesNotExist()
            compose.onNodeWithText(errorEvent).assertDoesNotExist()
            compose.onNodeWithText(errorLevel).performScrollTo().performClick()

            compose.runOnIdle {
                history.value = empty.copy(entries = entries.dropLast(1), droppedCritical = 1)
            }
            compose.onNodeWithText(noMatch).assertExists()
            compose.onNodeWithText(partial).assertExists()
            compose.onNodeWithText(errorEvent).assertDoesNotExist()
            compose.onNodeWithText(allLevels).performScrollTo().performClick()
            compose.onNode(hasText(allLevels) and isSelected()).assertExists()
            compose.onNodeWithText(warningEvent).assertExists()
            compose.onNodeWithText(noMatch).assertDoesNotExist()

            for (snapshot in incomplete) {
                compose.runOnIdle { history.value = snapshot.copy(entries = entries) }
                compose.onNodeWithText(partial).assertExists()
                compose.onNodeWithText(four).assertExists()
                compose.onNodeWithText(unknown).assertDoesNotExist()

                compose.runOnIdle { history.value = snapshot }
                compose.onNodeWithText(unknown).assertExists()
                if (snapshot.unreadableRecords > 0) {
                    compose.onNodeWithText(string(R.string.vpn_journal_clear)).performScrollTo().assertIsDisplayed()
                }
                compose.onNodeWithText(allLevels).assertDoesNotExist()
                compose.onNodeWithText(noMatch).assertDoesNotExist()
                compose.onNodeWithText(zero).assertDoesNotExist()
                compose.onNodeWithText(four).assertDoesNotExist()
                compose.onNodeWithText(string(R.string.vpn_journal_empty)).assertDoesNotExist()
            }

            compose.onNodeWithText(hide).performScrollTo().performClick()
            compose.onNodeWithText(show).assertExists()
            compose.onNodeWithText(unknown).assertDoesNotExist()
        }
    }


    @Test
    fun individualErrorUsesTheSameExportActionsAndReturnsToItsReportOnCancel() {
        val previous = VpnDiagnostics.history.value.entries.map { it.id }.toSet()
        VpnDiagnostics.record(DiagnosticCode.SaveFailed)
        compose.waitUntil(timeoutMillis = 5_000) {
            VpnDiagnostics.history.value.entries.any { it.id !in previous && it.code == DiagnosticCode.SaveFailed }
        }
        val event = VpnDiagnostics.history.value.entries.first { it.id !in previous && it.code == DiagnosticCode.SaveFailed }
        try {
            compose.onNodeWithText(string(R.string.diagnostic_technical)).performClick()
            compose.onNodeWithText(string(R.string.diagnostic_export_error)).performScrollTo().performClick()
            compose.onNodeWithText(string(R.string.diagnostic_save)).assertIsDisplayed()
            compose.onNodeWithText(string(R.string.diagnostic_share)).assertIsDisplayed()
            compose.onNodeWithText(string(R.string.cancel)).performClick()
            compose.onNodeWithText(string(R.string.diagnostic_preview)).assertExists()
        } finally {
            VpnDiagnostics.acknowledge(event.id)
            compose.waitUntil(timeoutMillis = 5_000) {
                VpnDiagnostics.history.value.entries.none { it.id == event.id && !it.acknowledged }
            }
        }
    }

    @Test
    fun transportExportOffersSaveShareAndCancelFromOneButton() {
        // Нижняя панель навигации не прокручивается.
        compose.onNodeWithText(string(R.string.diagnostics)).performClick()
        val label = hasText(string(R.string.transport_export)) and hasClickAction()
        val export = compose.onNode(label)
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
        instrumentation.addMonitor(monitor)
        val cache = File(compose.activity.cacheDir, "diagnostic-reports")
        val existingFiles = cache.list().orEmpty().toSet()
        try {
            export.performScrollTo().performClick()
            compose.onNode(hasText(string(R.string.transport_export)) and !hasClickAction()).assertIsDisplayed()
            compose.onNodeWithText(string(R.string.diagnostic_save)).assertIsDisplayed()
            compose.onNodeWithText(string(R.string.diagnostic_share)).assertIsDisplayed()
            compose.onNodeWithText(string(R.string.cancel)).performClick()
            compose.onNodeWithText(string(R.string.diagnostic_save)).assertDoesNotExist()
            assertTrue(launches.isEmpty())
            assertTrue(cache.list().orEmpty().all { it in existingFiles })

            export.performClick()
            compose.onNodeWithText(string(R.string.diagnostic_save)).performClick()
            compose.waitUntil(timeoutMillis = 5_000) { launches.isNotEmpty() }
            val save = launches.remove()
            assertEquals(Intent.ACTION_CREATE_DOCUMENT, save.action)
            assertEquals("text/plain", save.type)
            assertEquals(DiagnosticExports.TRANSPORT_FILE_NAME, save.getStringExtra(Intent.EXTRA_TITLE))
            compose.onNodeWithText(string(R.string.diagnostic_save)).assertDoesNotExist()

            export.performClick()
            compose.onNodeWithText(string(R.string.diagnostic_share)).performClick()
            compose.waitUntil(timeoutMillis = 5_000) { launches.isNotEmpty() }
            val share = launches.remove()
            assertEquals(Intent.ACTION_CHOOSER, share.action)
            assertEquals("content", checkNotNull(share.clipData).getItemAt(0).uri.scheme)
            compose.onNodeWithText(string(R.string.diagnostic_share)).assertDoesNotExist()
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
    }

    @Test
    fun bottomNavigationOpensSectionsAndKeepsSettingsSelectedInsideItsSubscreens() {
        compose.onNodeWithText(string(R.string.vpn_start)).assertExists()
        compose.onNodeWithText(string(R.string.diagnostics)).performClick()
        compose.onNode(hasText(string(R.string.diagnostics)) and isSelected()).assertExists()
        compose.onNodeWithText(string(R.string.diagnostic_export_all)).assertExists()

        compose.onNodeWithText(string(R.string.settings)).performClick()
        compose.onNodeWithText(string(R.string.theme)).assertExists()
        compose.onNodeWithText(string(R.string.about_title)).performScrollTo().performClick()
        compose.onNodeWithText(string(R.string.about_licenses)).assertExists()
        compose.onNode(hasText(string(R.string.settings)) and isSelected()).assertExists()

        compose.onNodeWithText(string(R.string.nav_home)).performClick()
        compose.onNode(hasText(string(R.string.nav_home)) and isSelected()).assertExists()
        compose.onNodeWithText(string(R.string.vpn_start)).assertExists()
    }

    @Test
    fun themeChoiceIsAppliedImmediatelyAndStored() {
        val stored = compose.activity.getSharedPreferences("settings", Context.MODE_PRIVATE)
        val app = compose.activity.application as AdaptiveDpiApplication
        val processPhase = InstrumentationRegistry.getArguments().getString("localPersistencePhase")
        val receipt = File(app.cacheDir, "local-persistence-process")
        if (processPhase == "verify") {
            val previousPid = receipt.readText().trim().toInt()
            assertTrue(previousPid != Process.myPid())
            assertEquals("Dark", stored.all["theme"])
            assertEquals(true, stored.all["notification_requested"])
            compose.onNodeWithText(string(R.string.settings)).performClick()
            compose.onNode(hasText(string(R.string.theme_dark)) and isSelected()).assertExists()
            receipt.writeText("$previousPid ${Process.myPid()}\n")
            return
        }
        check(processPhase == null || processPhase == "seed")
        val original = app.settings.theme.value
        try {
            compose.onNodeWithText(string(R.string.settings)).performClick()
            compose.onNodeWithText(string(R.string.theme_dark)).performScrollTo().performClick()
            compose.waitUntil(timeoutMillis = 5_000) { app.settings.theme.value == ThemeMode.Dark }
            compose.onNode(hasText(string(R.string.theme_dark)) and isSelected()).assertExists()

            if (processPhase == "seed") {
                // Проверяем служебную отметку локально без запроса системного разрешения.
                val markerWrite = compose.runOnIdle { app.settings.requestNotificationsOnce {} }
                runBlocking { checkNotNull(markerWrite).join() }
                assertEquals(true, stored.all["notification_requested"])
                receipt.writeText(Process.myPid().toString())
                return
            }

            compose.activityRule.scenario.recreate()
            compose.onNode(hasText(string(R.string.theme_dark)) and isSelected()).assertExists()
            compose.onNodeWithText(string(R.string.theme_light)).performScrollTo().performClick()
            compose.waitUntil(timeoutMillis = 5_000) {
                app.settings.theme.value == ThemeMode.Light && stored.all["theme"] == "Light"
            }
            compose.onNode(hasText(string(R.string.theme_light)) and isSelected()).assertExists()
            verifySettingsStorageBoundaries(app)
        } finally {
            if (processPhase == null) {
                val restore = compose.runOnIdle { app.settings.saveTheme(original) }
                runBlocking { restore.join() }
                assertEquals(original, app.settings.theme.value)
            }
        }
    }

    private fun verifySettingsStorageBoundaries(context: Context) {
        val stored = context.getSharedPreferences("local-persistence-control", Context.MODE_PRIVATE)
        try {
            assertTrue(stored.edit().clear().commit())
            assertEquals(ThemeMode.System, AppSettings(stored, {}, {}).theme.value)
            assertTrue(stored.edit().putString("theme", "unsupported").putBoolean("notification_requested", true).commit())
            assertEquals(ThemeMode.System, AppSettings(stored, {}, {}).theme.value)
            assertTrue(stored.edit().putInt("theme", 7).commit())
            val malformed = AppSettings(stored, {}, {})
            assertEquals(ThemeMode.System, malformed.theme.value)
            compose.runOnIdle { malformed.requestNotificationsOnce { error("valid marker lost") } }
            assertEquals(7, stored.all["theme"])
            assertEquals(true, stored.all["notification_requested"])

            for (mode in ThemeMode.entries) {
                assertTrue(stored.edit().putString("theme", mode.name).commit())
                assertEquals(mode, AppSettings(stored, {}, {}).theme.value)
            }
            assertTrue(stored.edit().putString("theme", "Light").putString("notification_requested", "invalid").commit())
            val current = AppSettings(stored, {}, {})
            val latest = compose.runOnIdle {
                assertThrows(IllegalStateException::class.java) {
                    current.requestNotificationsOnce { error("launcher unavailable") }
                }
                assertEquals("invalid", stored.all["notification_requested"])
                current.requestNotificationsOnce {}
                current.requestNotificationsOnce { error("launch repeated") }
                current.saveTheme(ThemeMode.Dark)
                current.saveTheme(ThemeMode.System)
            }
            runBlocking { latest.join() }
            assertEquals(ThemeMode.System, current.theme.value)
            assertEquals("System", stored.all["theme"])
            assertEquals(true, stored.all["notification_requested"])

            val failed = java.util.concurrent.atomic.AtomicBoolean()
            val rejectNext = java.util.concurrent.atomic.AtomicBoolean(true)
            val rejecting = object : SharedPreferences by stored {
                override fun edit(): SharedPreferences.Editor {
                    val editor = stored.edit()
                    return object : SharedPreferences.Editor by editor {
                        override fun putString(key: String?, value: String?): SharedPreferences.Editor {
                            editor.putString(key, value)
                            return this
                        }

                        override fun commit(): Boolean {
                            if (!rejectNext.getAndSet(false)) return editor.commit()
                            editor.apply() // Модель обновлённой карты Android при неудачном commit.
                            return false
                        }
                    }
                }
            }
            val failing = AppSettings(rejecting, { failed.set(true) }, {})
            val failure = compose.runOnIdle {
                failing.saveTheme(ThemeMode.Dark).also { assertEquals(ThemeMode.Dark, failing.theme.value) }
            }
            runBlocking { failure.join() }
            assertTrue(failed.get())
            assertEquals(ThemeMode.System, failing.theme.value)
            assertEquals("System", stored.all["theme"])
            assertEquals(true, stored.all["notification_requested"])
            rejectNext.set(true)
            failed.set(false)
            val latestAfterFailure = compose.runOnIdle {
                failing.saveTheme(ThemeMode.Dark)
                failing.saveTheme(ThemeMode.Light)
            }
            runBlocking { latestAfterFailure.join() }
            assertEquals(ThemeMode.Light, failing.theme.value)
            assertEquals("Light", stored.all["theme"])
            assertEquals(false, failed.get())

            val inaccessible = object : SharedPreferences by stored {
                override fun getAll(): MutableMap<String, *> = throw IllegalStateException("read unavailable")
                override fun edit(): SharedPreferences.Editor = throw AssertionError("cannot edit unavailable preferences")
            }
            val failures = java.util.concurrent.atomic.AtomicInteger()
            val unreadable = AppSettings(inaccessible, { failures.incrementAndGet() }, { failures.incrementAndGet() })
            assertEquals(ThemeMode.System, unreadable.theme.value)
            val readFailure = compose.runOnIdle {
                unreadable.requestNotificationsOnce { error("unknown marker cannot permit a launch") }
                unreadable.saveTheme(ThemeMode.Dark)
            }
            runBlocking { readFailure.join() }
            assertEquals(2, failures.get())
            assertEquals(ThemeMode.System, unreadable.theme.value)
            assertEquals("Light", stored.all["theme"])
            assertEquals(true, stored.all["notification_requested"])
        } finally {
            assertTrue(stored.edit().clear().commit())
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
