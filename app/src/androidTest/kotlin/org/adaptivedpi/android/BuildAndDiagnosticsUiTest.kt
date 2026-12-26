package org.adaptivedpi.android

import android.app.Activity
import android.app.Instrumentation
import android.content.Context
import android.content.Intent
import androidx.activity.compose.setContent
import androidx.appcompat.app.AppCompatDelegate
import androidx.compose.foundation.ScrollState
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.requiredSize
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasScrollToIndexAction
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isDialog
import androidx.compose.ui.test.isEnabled
import androidx.compose.ui.test.isSelected
import androidx.compose.ui.test.junit4.ComposeContentTestRule
import androidx.compose.ui.test.junit4.StateRestorationTester
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performScrollToIndex
import androidx.compose.ui.test.performTextReplacement
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp
import androidx.core.os.LocaleListCompat
import androidx.test.platform.app.InstrumentationRegistry
import java.io.File
import java.util.UUID
import java.util.concurrent.ConcurrentLinkedQueue
import kotlin.coroutines.Continuation
import kotlin.coroutines.resume
import kotlin.coroutines.suspendCoroutine
import kotlinx.coroutines.runBlocking
import org.adaptivedpi.android.designsystem.AdaptiveDpiTheme
import org.adaptivedpi.android.designsystem.Palette
import org.adaptivedpi.android.designsystem.ThemeMode
import org.adaptivedpi.android.ui.AdaptiveDpiApp
import org.adaptivedpi.android.ui.PreserveScrollEnd
import org.adaptivedpi.android.ui.VpnSwitchDialog
import org.adaptivedpi.android.vpn.VpnAvailability
import org.adaptivedpi.android.vpn.VpnController
import org.adaptivedpi.android.vpn.VpnState
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticCode
import org.adaptivedpi.android.vpn.diagnostics.descriptionRes
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticEvent
import org.adaptivedpi.android.vpn.diagnostics.VpnDiagnostics
import org.adaptivedpi.android.vpn.diagnostics.VpnEventHistoryState
import org.adaptivedpi.android.vpn.diagnostics.VpnEventType
import org.adaptivedpi.android.vpn.diagnostics.VpnSnapshot
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test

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
    }

    @Test
    fun individualErrorUsesTheSameExportActionsAndReturnsToItsReportOnCancel() {
        val previous = VpnDiagnostics.events.value.map { it.id }.toSet()
        VpnDiagnostics.record(DiagnosticCode.SaveFailed)
        compose.waitUntil(timeoutMillis = 5_000) {
            VpnDiagnostics.events.value.any { it.id !in previous && it.code == DiagnosticCode.SaveFailed }
        }
        val event = VpnDiagnostics.events.value.first { it.id !in previous && it.code == DiagnosticCode.SaveFailed }
        try {
            compose.onNode(hasAnyAncestor(isDialog()) and hasText(string(R.string.diagnostic_technical)) and hasClickAction())
                .performScrollTo().performClick()
            compose.onNodeWithText(string(R.string.diagnostic_export_error)).performScrollTo().performClick()
            compose.onNodeWithText(event.report(), substring = true).assertExists()
            compose.onNodeWithText(string(R.string.diagnostic_save)).assertIsDisplayed()
            compose.onNodeWithText(string(R.string.diagnostic_share)).assertIsDisplayed()
            compose.onNodeWithText(string(R.string.cancel)).performClick()
            compose.onNodeWithText(string(R.string.diagnostic_preview)).assertExists()
        } finally {
            VpnDiagnostics.acknowledge(event.id)
            compose.waitUntil(timeoutMillis = 5_000) {
                VpnDiagnostics.events.value.none { it.id == event.id && !it.acknowledged }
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
            fun awaitPreview() {
                compose.waitUntil(timeoutMillis = 5_000) {
                    compose.onAllNodes(hasText("Журнал транспорта adaptive-dpi-android", substring = true))
                        .fetchSemanticsNodes().isNotEmpty()
                }
            }
            export.performScrollTo().performClick()
            awaitPreview()
            compose.onNode(hasText(string(R.string.transport_export)) and !hasClickAction()).assertIsDisplayed()
            compose.onNodeWithText(string(R.string.diagnostic_save)).assertIsDisplayed()
            compose.onNodeWithText(string(R.string.diagnostic_share)).assertIsDisplayed()
            compose.onNodeWithText(string(R.string.cancel)).performClick()
            compose.onNodeWithText(string(R.string.diagnostic_save)).assertDoesNotExist()
            assertTrue(launches.isEmpty())
            assertTrue(cache.list().orEmpty().all { it in existingFiles })

            export.performClick()
            awaitPreview()
            compose.onNodeWithText(string(R.string.diagnostic_save)).performClick()
            compose.waitUntil(timeoutMillis = 5_000) { launches.isNotEmpty() }
            val save = launches.remove()
            assertEquals(Intent.ACTION_CREATE_DOCUMENT, save.action)
            assertEquals("text/plain", save.type)
            assertEquals(DiagnosticExports.TRANSPORT_FILE_NAME, save.getStringExtra(Intent.EXTRA_TITLE))
            compose.onNodeWithText(string(R.string.diagnostic_save)).assertDoesNotExist()

            export.performClick()
            awaitPreview()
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
        openSettingsSection(R.string.about_title)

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
        compose.onNodeWithText(string(R.string.about_licenses)).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText(string(R.string.about_mit)).performScrollTo().assertIsDisplayed()
    }

    @Test
    fun bottomNavigationOpensSectionsAndKeepsSettingsSelectedInsideItsSubscreens() {
        compose.onNodeWithText(string(R.string.vpn_start)).assertExists()
        compose.onNodeWithText(string(R.string.diagnostics)).performClick()
        compose.onNode(hasText(string(R.string.diagnostics)) and isSelected()).assertExists()
        compose.onNodeWithText(string(R.string.diagnostic_export_all)).assertExists()

        compose.onNodeWithText(string(R.string.settings)).performClick()
        val beforeCancel = DiagnosticExports.epoch
        compose.onNodeWithText(string(R.string.logs_clear)).assertExists().performScrollTo().performClick()
        compose.onNodeWithText(string(R.string.logs_clear_title)).assertIsDisplayed()
        compose.onNodeWithText(string(R.string.logs_clear_message)).assertExists()
        compose.onNodeWithText(string(R.string.cancel)).performClick()
        compose.onNodeWithText(string(R.string.logs_clear_title)).assertDoesNotExist()
        compose.onNodeWithText(string(R.string.logs_clear)).assertExists()
        assertEquals(beforeCancel, DiagnosticExports.epoch)
        for (title in settingsSections) {
            openSettingsSection(title)
            assertSettingsSection(title)
            compose.activityRule.scenario.recreate()
            assertSettingsSection(title)

            compose.onNodeWithText(string(R.string.back_to_settings)).performScrollTo().performClick()
            assertSettingsMenu()
            openSettingsSection(title)
            pressBack()
            assertSettingsMenu()
        }

        compose.onNodeWithText(string(R.string.back_to_home)).performScrollTo().performClick()
        compose.onNode(hasText(string(R.string.nav_home)) and isSelected()).assertExists()
        compose.onNodeWithText(string(R.string.vpn_start)).assertExists()

        compose.onNodeWithText(string(R.string.settings)).performClick()
        assertSettingsMenu()
        pressBack()
        try {
            compose.onNode(hasText(string(R.string.nav_home)) and isSelected()).assertExists()
        } catch (failure: IllegalStateException) {
            val state = runCatching { compose.activityRule.scenario.state }.getOrNull()
            throw AssertionError("Settings Back did not expose Home semantics. ActivityScenario state: $state", failure)
        }
        compose.onNodeWithText(string(R.string.vpn_start)).assertExists()

        compose.onNodeWithText(string(R.string.settings)).performClick()
        openSettingsSection(R.string.about_title)
        compose.onNodeWithText(string(R.string.about_licenses)).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText(string(R.string.nav_home)).performClick()
        compose.onNode(hasText(string(R.string.nav_home)) and isSelected()).assertIsDisplayed()
        compose.onNodeWithText(string(R.string.vpn_start)).assertExists()

        verifySettingsWithLargeFontAndDiagnosticRequest()
        verifyRequestedDiagnosticEvent()
        verifyAdaptiveTransitions()
        verifyScrollEndAcrossResize()
    }

    @Test
    fun themeChoiceIsAppliedImmediatelyAndStored() {
        val stored = compose.activity.getSharedPreferences("settings", Context.MODE_PRIVATE)
        val app = compose.activity.application as AdaptiveDpiApplication
        val original = app.settings.theme.value
        try {
            compose.onNodeWithText(string(R.string.settings)).performClick()
            openSettingsSection(R.string.settings_appearance)
            compose.onNodeWithText(string(R.string.theme)).performScrollTo().assertIsDisplayed()
            chooseTheme(R.string.theme_dark)
            assertThemeSelected(R.string.theme_dark)
            compose.waitUntil(timeoutMillis = 5_000) {
                app.settings.theme.value == ThemeMode.Dark && stored.all["theme"] == "Dark"
            }

            // Длинный раздел прокручивается от заголовка до последнего элемента оформления.
            compose.onNodeWithText(string(R.string.appearance_palette)).performScrollTo().assertIsDisplayed()
            compose.onNode(hasText(string(R.string.appearance_black)) and hasClickAction())
                .performScrollTo().assertIsDisplayed()
            compose.activityRule.scenario.recreate()
            assertSettingsSection(R.string.settings_appearance)
            assertThemeSelected(R.string.theme_dark)
            chooseTheme(R.string.theme_light)
            assertThemeSelected(R.string.theme_light)
            compose.waitUntil(timeoutMillis = 5_000) {
                app.settings.theme.value == ThemeMode.Light && stored.all["theme"] == "Light"
            }
            compose.activityRule.scenario.recreate()
            assertSettingsSection(R.string.settings_appearance)
            assertThemeSelected(R.string.theme_light)
            pressBack()
            val appearance = app.settings.appearance.value.value
            val paletteLabel = string(
                when (appearance.palette) {
                    Palette.Classic -> R.string.palette_classic
                    Palette.Ocean -> R.string.palette_ocean
                    Palette.Lavender -> R.string.palette_lavender
                    Palette.Graphite -> R.string.palette_graphite
                    Palette.Amber -> R.string.palette_amber
                },
            )
            val lightSummary = compose.activity.getString(R.string.appearance_summary, string(R.string.theme_light), paletteLabel)
            val appearanceSummary = if (appearance.blackInDark) {
                compose.activity.getString(R.string.appearance_summary_black, lightSummary)
            } else {
                lightSummary
            }
            val expectedSummary = compose.activity.getString(R.string.settings_current_theme, appearanceSummary)
            compose.onNode(
                hasText(string(R.string.settings_appearance)) and hasClickAction() and hasText(expectedSummary),
            ).performScrollTo().assertIsDisplayed()
        } finally {
            val restore = compose.runOnIdle { app.settings.saveTheme(original) }
            runBlocking { restore.join() }
            assertEquals(original, app.settings.theme.value)
        }
        AppearanceSettingsChecks.verify(compose.activity)
        AppearanceRenderingChecks.verify(compose)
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

    private val settingsSections = listOf(
        R.string.settings_appearance,
        R.string.settings_notifications,
        R.string.developer_title,
        R.string.about_title,
    )

    private fun openSettingsSection(title: Int) {
        compose.onNode(hasText(string(title)) and hasClickAction()).performScrollTo().assertIsDisplayed().performClick()
    }

    private fun assertSettingsSection(title: Int) {
        compose.onNode(hasText(string(title)) and !hasClickAction()).performScrollTo().assertIsDisplayed()
        compose.onNode(hasText(string(R.string.settings)) and isSelected()).assertIsDisplayed()
    }

    private fun assertSettingsMenu() {
        compose.onNode(hasText(string(R.string.settings_appearance)) and hasClickAction()).assertExists()
        compose.onNode(hasText(string(R.string.settings)) and isSelected()).assertIsDisplayed()
    }

    private fun chooseTheme(label: Int) {
        compose.onNode(hasText(string(label)) and hasClickAction()).performScrollTo().assertIsDisplayed().performClick()
    }

    private fun assertThemeSelected(label: Int) {
        compose.onNode(hasText(string(label)) and isSelected() and hasClickAction()).performScrollTo().assertIsDisplayed()
    }

    private fun pressBack() {
        compose.activityRule.scenario.onActivity { it.onBackPressedDispatcher.onBackPressed() }
    }

    private fun verifySettingsWithLargeFontAndDiagnosticRequest() {
        val diagnosticRequest = mutableStateOf<UUID?>(null)
        var openedNotificationSettings = 0
        compose.runOnUiThread {
            compose.activity.setContent {
                // Масштаб меняется только внутри тестовой композиции.
                CompositionLocalProvider(LocalDensity provides Density(LocalDensity.current.density, fontScale = 2f)) {
                    SettingsTestContent(
                        request = diagnosticRequest.value,
                        onRequestHandled = { diagnosticRequest.value = null },
                        onNotificationSettings = { openedNotificationSettings++ },
                    )
                }
            }
        }

        compose.onNodeWithText(string(R.string.settings)).performClick()
        for (title in settingsSections) {
            openSettingsSection(title)
            assertSettingsSection(title)
            compose.onNodeWithText(string(R.string.back_to_settings)).performScrollTo().performClick()
        }

        openSettingsSection(R.string.settings_notifications)
        compose.onNodeWithText(string(R.string.notifications)).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText(string(R.string.diagnostic_notifications)).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText(string(R.string.open_notification_settings)).performScrollTo().performClick()
        compose.runOnIdle {
            assertEquals(1, openedNotificationSettings)
            diagnosticRequest.value = UUID(0, 1)
        }
        compose.onNode(hasText(string(R.string.diagnostics)) and isSelected()).assertIsDisplayed()
        compose.onNodeWithText(string(R.string.diagnostic_export_all)).assertExists()
        compose.onNode(isDialog()).assertDoesNotExist()
        compose.runOnIdle { assertNull(diagnosticRequest.value) }
        pressBack()
        compose.onNode(hasText(string(R.string.nav_home)) and isSelected()).assertIsDisplayed()
    }

    // Один экземпляр приложения перестраивается под новые ограничения родителя.
    // Подбор плотности не меняет настройки устройства и оставляет все элементы внутри окна теста.
    private fun verifyAdaptiveTransitions() {
        val width = mutableStateOf(320)
        val scale = mutableStateOf(2f)
        val target = VpnEventType.Started
        val history = VpnEventHistoryState(
            loaded = true,
            entries = List(48) { VpnJournalFixture.event(if (it == 21) target else VpnEventType.Stopped) },
        )
        val shown = mutableStateOf(history)
        var opened = 0
        var built = 0
        val topWindow = mutableStateOf(false)
        val reportA = listOf("Snapshot A\r\n", "Последняя строка A\n")
        val reportB = listOf("Snapshot B\n", "Последняя строка B\r\n")
        var liveReport = reportA
        val reviewedReports = mutableListOf<Pair<String, List<String>>>()
        var acceptTransportOutput = true
        var transportReads = 0
        var transportResults = 0
        var delayNextTransport = false
        var resumeTransport: Continuation<Unit>? = null
        val restoration = StateRestorationTester(object : ComposeContentTestRule by compose {
            override fun setContent(composable: @Composable () -> Unit) {
                compose.runOnUiThread { compose.activity.setContent(content = composable) }
            }
        })
        restoration.setContent {
            BoxWithConstraints(Modifier.fillMaxSize()) {
                val density = minOf(constraints.maxWidth / width.value.toFloat(), constraints.maxHeight / 720f)
                CompositionLocalProvider(LocalDensity provides Density(density, scale.value)) {
                    Box(Modifier.requiredSize(width.value.dp, 720.dp)) {
                        SettingsTestContent(
                            request = null, onRequestHandled = {},
                            onNotificationSettings = { opened++ },
                            journal = shown.value,
                            buildReport = { built++; "synthetic\n".repeat(100) },
                            activityDialogOpen = topWindow.value,
                            buildTransportReport = {
                                transportReads++
                                if (delayNextTransport) {
                                    delayNextTransport = false
                                    suspendCoroutine<Unit> { resumeTransport = it }
                                }
                                transportResults++
                                liveReport
                            },
                            onSaveTransportReport = {
                                if (acceptTransportOutput) reviewedReports += "save" to it
                                acceptTransportOutput
                            },
                            onShareTransportReport = {
                                if (acceptTransportOutput) reviewedReports += "share" to it
                                acceptTransportOutput
                            },
                        )
                        if (topWindow.value) {
                            VpnSwitchDialog(
                                restricted = true,
                                onSwitch = { error("Preview must not initiate a switch") },
                                onVpnSettings = { error("Preview must not open settings") },
                                onDismiss = { error("The test owns the upper dialog") },
                            )
                        }
                    }
                }
            }
        }
        fun resize(dp: Int, font: Float) {
            compose.runOnIdle { width.value = dp; scale.value = font }
            compose.waitForIdle()
        }
        val notificationLink = hasText(string(R.string.settings_notifications)) and hasClickAction()
        compose.onNodeWithText(string(R.string.settings)).performClick()
        compose.onNode(notificationLink).performScrollTo().assertIsDisplayed().performClick()
        compose.onNode(notificationLink).assertDoesNotExist()
        compose.onNodeWithText(string(R.string.open_notification_settings)).performScrollTo().assertIsDisplayed().performClick()
        resize(1280, 1f)
        compose.onNode(notificationLink).assertExists()
        assertSettingsSection(R.string.settings_notifications)
        openSettingsSection(R.string.developer_title)
        val field = hasText(string(R.string.vpn_transport_address)) and hasSetTextAction()
        compose.onNode(field).performScrollTo().performTextReplacement("123")
        resize(320, 2f)
        compose.onNode(field and hasText("123")).performScrollTo().assertIsDisplayed()
        compose.onNode(notificationLink).assertDoesNotExist()
        compose.runOnIdle { assertEquals(1, opened) }
        pressBack()
        assertSettingsMenu()

        compose.onNodeWithText(string(R.string.diagnostics)).performClick()
        compose.onNode(hasScrollToIndexAction()).performScrollToIndex(21)
        val row = hasText(string(target.descriptionRes)) and hasClickAction()
        compose.onNode(row).performScrollTo().assertIsDisplayed().performClick()
        compose.onNode(isDialog()).assertExists()
        resize(1280, 1f)
        compose.onNode(isDialog()).assertDoesNotExist()
        compose.onNode(row).assertIsDisplayed()
        compose.onNode(hasText(string(target.descriptionRes), substring = true) and !hasClickAction()).assertExists()
        compose.onNodeWithText(string(R.string.diagnostic_export_all)).performScrollTo().performClick()
        resize(320, 2f)
        compose.onNode(isDialog()).assertExists()
        compose.onNodeWithText(string(R.string.cancel)).performScrollTo().assertIsDisplayed().performClick()
        compose.onNode(isDialog()).assertExists()
        compose.onNodeWithText(string(R.string.diagnostic_close)).performScrollTo().performClick()
        compose.onNode(isDialog()).assertDoesNotExist()
        compose.onNode(row).assertIsDisplayed()
        compose.runOnIdle { assertEquals(1, built) }

        val transportExport = hasText(string(R.string.transport_export)) and hasClickAction()
        val inDialog = hasAnyAncestor(isDialog())
        val saveTransport = inDialog and hasText(string(R.string.diagnostic_save))
        val shareTransport = inDialog and hasText(string(R.string.diagnostic_share))
        val previewA = inDialog and hasText("Snapshot A", substring = true)
        val previewB = inDialog and hasText("Snapshot B", substring = true)

        // Завершение уже отменённого запроса не открывает второе окно и не подтверждает действие.
        compose.runOnIdle { delayNextTransport = true }
        compose.onNode(transportExport).performScrollTo().performClick()
        compose.runOnIdle {
            checkNotNull(resumeTransport)
            assertEquals(1, transportReads)
            assertEquals(0, transportResults)
        }
        compose.onNodeWithText(string(R.string.diagnostic_export_all)).performScrollTo().performClick()
        compose.onNode(inDialog and hasText(string(R.string.diagnostic_preview))).assertExists()
        compose.runOnIdle {
            checkNotNull(resumeTransport).resume(Unit)
            resumeTransport = null
        }
        compose.runOnIdle { assertEquals(1, transportResults) }
        compose.onAllNodes(isDialog()).assertCountEquals(1)
        compose.onNode(previewA).assertDoesNotExist()
        compose.onNode(previewB).assertDoesNotExist()
        compose.onNode(inDialog and hasText(string(R.string.cancel))).performScrollTo().performClick()
        compose.onNode(isDialog()).assertDoesNotExist()
        compose.runOnIdle { assertTrue(reviewedReports.isEmpty()) }

        compose.onNode(transportExport).performScrollTo().performClick()
        compose.onNode(previewA).assertExists()
        resize(1280, 1f)
        compose.onNode(previewA).assertExists()
        compose.runOnIdle {
            liveReport = reportB
            topWindow.value = true
        }
        compose.onNode(inDialog and hasText(string(R.string.vpn_switch_restricted_title))).assertExists()
        compose.onNode(previewA).assertDoesNotExist()
        compose.onNode(saveTransport).assertDoesNotExist()
        compose.runOnIdle {
            assertTrue(reviewedReports.isEmpty())
            topWindow.value = false
        }
        resize(320, 2f)
        compose.onNode(previewA).assertExists()
        compose.onNode(previewB).assertDoesNotExist()
        compose.runOnIdle { acceptTransportOutput = false }
        compose.onNode(saveTransport).performScrollTo().performClick()
        compose.onNode(previewA).assertExists()
        compose.onNode(shareTransport).performScrollTo().performClick()
        compose.onNode(previewA).assertExists()
        compose.onNode(previewB).assertDoesNotExist()
        compose.runOnIdle {
            assertTrue(reviewedReports.isEmpty())
            assertEquals(2, transportReads)
            acceptTransportOutput = true
        }
        compose.onNode(saveTransport).performScrollTo().assertIsDisplayed().performClick()
        compose.onNode(saveTransport).assertDoesNotExist()
        compose.runOnIdle { assertEquals(listOf("save" to reportA), reviewedReports) }

        // Незавершённый экранный снимок не попадает в сохранённое состояние.
        compose.onNode(transportExport).performScrollTo().performClick()
        compose.onNode(previewB).assertExists()
        restoration.emulateSavedInstanceStateRestore()
        compose.onNode(hasText(string(R.string.diagnostics)) and isSelected()).assertIsDisplayed()
        compose.onNode(isDialog()).assertDoesNotExist()
        compose.runOnIdle { assertEquals(3, transportReads) }

        compose.onNode(transportExport).performScrollTo().performClick()
        compose.onNode(previewB).assertExists()
        compose.runOnIdle { liveReport = reportA }
        compose.onNode(shareTransport).performScrollTo().assertIsDisplayed().performClick()
        compose.onNode(shareTransport).assertDoesNotExist()
        compose.runOnIdle {
            assertEquals(listOf("save" to reportA, "share" to reportB), reviewedReports)
            assertEquals(4, transportReads)
        }

        val empty = VpnEventHistoryState(loaded = true)
        val unknown = hasText(string(R.string.vpn_journal_unavailable))
        val noEvents = hasText(string(R.string.vpn_journal_empty))
        for ((size, panes) in listOf(320 to 1, 1280 to 2)) {
            resize(size, 1f)
            for (incomplete in listOf(
                empty.copy(storageError = true), empty.copy(unreadableRecords = 1),
                empty.copy(droppedInformational = 1), empty.copy(droppedCritical = 1),
            )) {
                compose.runOnIdle { shown.value = incomplete }
                compose.onAllNodes(unknown).assertCountEquals(panes)
                compose.onNode(noEvents).assertDoesNotExist()
            }
            compose.runOnIdle { shown.value = empty }
            compose.onAllNodes(noEvents).assertCountEquals(panes)
            compose.onNode(unknown).assertDoesNotExist()
        }
    }

    private fun verifyScrollEndAcrossResize() {
        val tall = mutableStateOf(false)
        lateinit var scroll: ScrollState
        compose.runOnUiThread {
            compose.activity.setContent {
                val state = rememberScrollState()
                scroll = state
                PreserveScrollEnd(state)
                Box(Modifier.fillMaxSize()) {
                    Column(Modifier.height(if (tall.value) 240.dp else 80.dp).verticalScroll(state)) {
                        Spacer(Modifier.height(180.dp))
                        Text("AD-B02")
                    }
                }
            }
        }
        compose.onNodeWithText("AD-B02").performScrollTo().assertIsDisplayed()
        compose.runOnIdle {
            assertTrue(scroll.maxValue > 0)
            assertEquals(scroll.maxValue, scroll.value)
            tall.value = true
        }
        compose.runOnIdle {
            assertEquals(0, scroll.maxValue)
            tall.value = false
        }
        compose.onNodeWithText("AD-B02").assertIsDisplayed()
        compose.runOnIdle {
            assertTrue(scroll.maxValue > 0)
            assertEquals(scroll.maxValue, scroll.value)
        }
    }

    private fun verifyRequestedDiagnosticEvent() {
        val vpn = VpnSnapshot(VpnState.Idle)
        val other = VpnJournalFixture.reviewedDiagnostic(UUID(0, 2), DiagnosticCode.SaveFailed, vpn)
        val requested = VpnJournalFixture.reviewedDiagnostic(UUID(0, 3), DiagnosticCode.ShareFailed, vpn)
        val request = mutableStateOf<UUID?>(null)
        var handledCount = 0
        val acknowledged = mutableListOf<UUID>()
        val topWindow = mutableStateOf(false)
        val restoration = StateRestorationTester(object : ComposeContentTestRule by compose {
            override fun setContent(composable: @Composable () -> Unit) {
                compose.runOnUiThread { compose.activity.setContent(content = composable) }
            }
        })
        restoration.setContent {
            SettingsTestContent(
                events = listOf(other, requested),
                request = request.value,
                onRequestHandled = {
                    handledCount++
                    request.value = null
                },
                onAcknowledge = { acknowledged += it },
                activityDialogOpen = topWindow.value,
            )
            if (topWindow.value) {
                VpnSwitchDialog(
                    restricted = true,
                    onSwitch = { error("Переход окна не запускает действие") },
                    onVpnSettings = { error("Переход окна не открывает настройки") },
                    onDismiss = { error("Окно снимается только тестом") },
                )
            }
        }

        compose.onNodeWithText(string(R.string.settings)).performClick()
        openSettingsSection(R.string.settings_notifications)
        compose.onNode(isDialog()).assertDoesNotExist()

        // Оба события просмотрены. Автоматический выбор непросмотренного не может открыть этот диалог.
        compose.runOnIdle { request.value = requested.id }
        val inDialog = hasAnyAncestor(isDialog())
        compose.onNode(inDialog and hasText(string(requested.code.descriptionRes))).assertIsDisplayed()
        compose.onNode(inDialog and hasText(string(other.code.descriptionRes))).assertDoesNotExist()
        compose.runOnIdle {
            assertNull(request.value)
            assertEquals(1, handledCount)
            assertTrue(acknowledged.isEmpty())
        }
        restoration.emulateSavedInstanceStateRestore()
        compose.onNode(inDialog and hasText(string(requested.code.descriptionRes))).assertIsDisplayed()
        compose.onNode(inDialog and hasText(string(other.code.descriptionRes))).assertDoesNotExist()
        compose.onNode(inDialog and hasText(string(R.string.diagnostic_technical))).performScrollTo().performClick()
        compose.onNode(inDialog and hasText(string(R.string.diagnostic_export_error))).performScrollTo().performClick()
        val save = inDialog and hasText(string(R.string.diagnostic_save))
        val upper = inDialog and hasText(string(R.string.vpn_switch_restricted_title))
        compose.onNode(save).assertExists()
        compose.runOnIdle { topWindow.value = true }
        compose.onNode(upper).assertIsDisplayed()
        compose.onNode(save).assertDoesNotExist()
        compose.onNode(isDialog()).assertExists()
        compose.runOnIdle {
            assertTrue(acknowledged.isEmpty())
            topWindow.value = false
        }
        compose.onNode(upper).assertDoesNotExist()
        compose.onNode(save).assertExists()
        compose.onNode(isDialog()).assertExists()
        compose.onNode(inDialog and hasText(string(R.string.cancel))).performScrollTo().performClick()
        compose.onNode(inDialog and hasText(string(R.string.diagnostic_preview))).assertExists()
        compose.runOnIdle { assertTrue(acknowledged.isEmpty()) }
        compose.onNode(inDialog and hasText(string(R.string.diagnostic_close))).performScrollTo().performClick()
        compose.onNode(isDialog()).assertDoesNotExist()

        restoration.emulateSavedInstanceStateRestore()
        compose.onNode(hasText(string(R.string.diagnostics)) and isSelected()).assertIsDisplayed()
        compose.onNode(isDialog()).assertDoesNotExist()
        compose.runOnIdle {
            assertNull(request.value)
            assertEquals(1, handledCount)
            assertEquals(listOf(requested.id), acknowledged)
        }
    }

    private fun string(id: Int): String = compose.activity.getString(id)
}

class TransportExportLocaleInstrumentedTest {
    @get:Rule val compose = createAndroidComposeRule<MainActivity>()

    @Test
    fun changingLocaleRequiresFreshTransportPreviewBeforeShare() {
        val originalLocales = compose.runOnIdle { AppCompatDelegate.getApplicationLocales() }
        val reviewed = listOf("Синтетический снимок A ✓\r\n", "Код: VpnInterrupted\n")
        val updated = listOf("Синтетический снимок B\n")
        var current = reviewed
        val shared = mutableListOf<List<String>>()
        fun selectLocales(locales: LocaleListCompat) {
            compose.activityRule.scenario.onActivity {
                AppCompatDelegate.setApplicationLocales(locales)
            }
            compose.waitForIdle()
        }
        fun openFixture() {
            val activity = compose.activity
            compose.runOnUiThread {
                activity.setContent {
                    SettingsTestContent(
                        request = null,
                        onRequestHandled = {},
                        buildTransportReport = { current },
                        onShareTransportReport = {
                            shared += it
                            true
                        },
                    )
                }
            }
            compose.onNode(hasText(string(R.string.diagnostics)) and hasClickAction()).performClick()
        }
        val inDialog = hasAnyAncestor(isDialog())
        val firstPreview = inDialog and hasText("Синтетический снимок A ✓", substring = true)
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val unexpectedOutputs = ConcurrentLinkedQueue<Intent>()
        val outputMonitor = object : Instrumentation.ActivityMonitor() {
            override fun onStartActivity(intent: Intent): Instrumentation.ActivityResult? {
                if (intent.action != Intent.ACTION_CREATE_DOCUMENT && intent.action != Intent.ACTION_CHOOSER) return null
                unexpectedOutputs.add(Intent(intent))
                return Instrumentation.ActivityResult(Activity.RESULT_CANCELED, null)
            }
        }
        instrumentation.addMonitor(outputMonitor)
        try {
            selectLocales(LocaleListCompat.forLanguageTags("en"))
            compose.waitUntil(timeoutMillis = 10_000) {
                compose.activity.resources.configuration.locales[0].language == "en"
            }
            val before = compose.activity
            val shareInEnglish = string(R.string.diagnostic_share)
            openFixture()
            compose.onNode(hasText(string(R.string.transport_export)) and hasClickAction())
                .performScrollTo().performClick()
            compose.onNode(firstPreview).assertExists()
            compose.onNode(inDialog and hasText(shareInEnglish)).assertExists()
            compose.runOnIdle { current = updated }

            selectLocales(LocaleListCompat.forLanguageTags("de"))
            compose.waitUntil(timeoutMillis = 10_000) {
                compose.activity !== before && compose.activity.resources.configuration.locales[0].language == "de"
            }
            val shareInGerman = string(R.string.diagnostic_share)
            assertTrue(shareInEnglish != shareInGerman)
            compose.onNode(firstPreview).assertDoesNotExist()
            compose.onNode(inDialog and hasText(shareInGerman)).assertDoesNotExist()
            compose.runOnIdle { assertTrue(shared.isEmpty()) }
            assertTrue("Смена языка не должна запускать экспорт", unexpectedOutputs.isEmpty())

            openFixture()
            compose.onNode(hasText(string(R.string.transport_export)) and hasClickAction())
                .performScrollTo().performClick()
            compose.onNode(inDialog and hasText("Синтетический снимок B", substring = true)).assertExists()
            compose.onNode(inDialog and hasText(shareInGerman)).performScrollTo().performClick()
            compose.runOnIdle {
                assertEquals(1, shared.size)
                assertArrayEquals(
                    updated.joinToString("").toByteArray(Charsets.UTF_8),
                    shared.single().joinToString("").toByteArray(Charsets.UTF_8),
                )
            }
            assertTrue("Тест должен использовать только синтетический Share", unexpectedOutputs.isEmpty())
        } finally {
            try {
                selectLocales(originalLocales)
                assertEquals(originalLocales, compose.runOnIdle { AppCompatDelegate.getApplicationLocales() })
            } finally {
                instrumentation.removeMonitor(outputMonitor)
            }
        }
    }

    private fun string(id: Int): String = compose.activity.getString(id)
}

@Composable
private fun SettingsTestContent(
    request: UUID?,
    onRequestHandled: () -> Unit,
    events: List<DiagnosticEvent> = emptyList(),
    onAcknowledge: (UUID) -> Unit = {},
    onNotificationSettings: () -> Unit = {},
    activityDialogOpen: Boolean = false,
    journal: VpnEventHistoryState = VpnEventHistoryState(),
    buildReport: () -> String = { error("Экспорт в этом сценарии не открывается") },
    buildTransportReport: (suspend () -> List<String>?)? = null,
    onSaveTransportReport: (List<String>) -> Boolean = { error("Нет команды сохранения журнала") },
    onShareTransportReport: (List<String>) -> Boolean = { error("Нет команды передачи журнала") },
) {
    val journalReady = buildTransportReport != null
    val emptyJournal = remember(journalReady) { VpnJournalFixture.emptyTransportJournal(journalReady) }
    AdaptiveDpiTheme(ThemeMode.System) {
        AdaptiveDpiApp(
            vpnState = VpnState.Idle,
            resourcesBlocked = false,
            cleanupDelay = null,
            vpnAvailability = VpnAvailability.NoVisibleVpn,
            themeMode = ThemeMode.System,
            diagnosticEvents = events,
            diagnosticRequest = request,
            onDiagnosticRequestHandled = onRequestHandled,
            onDiagnosticAcknowledge = onAcknowledge,
            onSaveDiagnostic = { _, _ -> error("Нет команды сохранения") },
            onShareDiagnostic = { _, _ -> error("Нет команды передачи") },
            vpnEventHistory = journal,
            clearingLogs = false,
            onClearLogs = {},
            onClearVpnEventHistory = {},
            onBuildCombinedReport = buildReport,
            onSaveCombinedReport = {},
            onShareCombinedReport = {},
            onStartVpn = { error("Запуск VPN в этом сценарии не предусмотрен") },
            onStartTransport = { error("Запуск транспорта в этом сценарии не предусмотрен") },
            onStartApplicationTransport = { error("Запуск транспорта в этом сценарии не предусмотрен") },
            transport = null,
            transportJournal = emptyJournal,
            onBuildTransportJournal = buildTransportReport ?: { error("Экспорт транспорта в этом сценарии не открывается") },
            onSaveTransportJournal = onSaveTransportReport,
            onShareTransportJournal = onShareTransportReport,
            onStopVpn = {},
            onVpnSettings = {},
            onThemeChange = {},
            onNotificationSettings = onNotificationSettings,
            activityDialogOpen = activityDialogOpen,
        )
    }
}
