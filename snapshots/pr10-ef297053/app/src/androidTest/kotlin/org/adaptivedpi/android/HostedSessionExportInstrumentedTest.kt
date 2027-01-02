package org.adaptivedpi.android

import android.Manifest
import android.accessibilityservice.AccessibilityService
import android.app.UiAutomation
import android.content.ComponentName
import android.content.Context
import android.content.pm.PackageManager
import android.content.pm.PermissionInfo
import android.net.InetAddresses
import android.os.Build
import android.os.Bundle
import android.os.ParcelFileDescriptor
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.SemanticsNodeInteraction
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasAnyDescendant
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasScrollAction
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isDialog
import androidx.compose.ui.test.isEnabled
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextReplacement
import androidx.lifecycle.ViewModelProvider
import androidx.test.platform.app.InstrumentationRegistry
import org.adaptivedpi.android.vpn.VpnController
import org.adaptivedpi.android.vpn.VpnState
import org.adaptivedpi.android.vpn.diagnostics.VpnEventHistory
import org.adaptivedpi.android.vpn.diagnostics.VpnEventHistoryState
import org.adaptivedpi.android.vpn.diagnostics.VpnEventType
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test
import java.net.Inet4Address
import java.util.Locale
import java.time.OffsetDateTime
import java.util.UUID

class HostedSessionExportInstrumentedTest {
    @get:Rule val compose = createAndroidComposeRule<MainActivity>()

    @Test
    fun exportsOneSessionAfterEchoAndStopThroughDownloads() {
        val arguments = InstrumentationRegistry.getArguments()
        assumeTrue(arguments.getString("hostedSessionExport") == "true")
        val port = arguments.getString("sessionEchoPort")?.toIntOrNull()
        check(port != null && port in 1024..65535)
        val target = InetAddresses.parseNumericAddress(checkNotNull(arguments.getString("transportTarget")))
        check(target is Inet4Address && target.isSiteLocalAddress)
        val fixtureHost = checkNotNull(target.hostAddress)
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val application = instrumentation.targetContext
        val app = application.packageName
        val testApp = instrumentation.context.packageName
        check(testApp == "org.adaptivedpi.android.test")
        check(application.packageManager.getApplicationInfo(testApp, 0).uid != application.applicationInfo.uid) {
            "The Echo client requires an independent installed package"
        }
        check(Locale.getDefault().language == "en") { "Requires the English CI guest profile" }
        val automation = instrumentation.uiAutomation
        val ui = HostedSystemUi(automation)
        ui.enableViewIds()
        val documents = HostedDocumentsUi(ui, automation, app)
        val saved = HostedDocumentsUi.uniqueName()
        val canceled = HostedDocumentsUi.uniqueName()
        var primary: Throwable? = null
        var failureStage = "session-setup"
        fun checkpoint(stage: String) {
            failureStage = stage
            try {
                instrumentation.sendStatus(2, Bundle().apply {
                    putString("hostedSessionProgress", stage)
                })
            } catch (_: RuntimeException) {
                // A failed progress write must not change the test outcome.
            }
        }
        try {
            checkpoint("session-setup")
            val downloadsBefore = downloads(automation)
            check(VpnController.state.value == VpnState.Idle)
            click(R.string.settings)
            click(R.string.developer_title)
            visibleAction(hasSetTextAction() and hasText("com.android.chrome", substring = true))
                .performTextReplacement(testApp)
            val historyBeforeStart = VpnEventHistory.state.value
            val startNotBefore = OffsetDateTime.now()
            click(R.string.vpn_app_transport_start)
            checkpoint("vpn-consent")
            acceptHostedVpnConsentAndReturn(application, automation, ui, ::checkpoint)
            checkpoint("engine-ready")
            observeAndroidVpnCheck(AndroidVpnCheck.ENGINE_READY, resolveOperation = {
                hostedStartOperation(historyBeforeStart, VpnEventHistory.state.value, startNotBefore)
            }) {
                compose.waitUntil(20_000) {
                    observed = VpnController.state.value
                    observed == VpnState.EngineRunning
                }
            }
            checkpoint("baseline")
            val session = compose.runOnIdle { checkNotNull(VpnController.currentSessionId) }
            click(R.string.diagnostics)
            openSession(session)
            click(R.string.session_export_baseline, inDialog = true)
            expectCapture(R.string.session_export_baseline)
            val baseline = checkNotNull(selectedReport(session).baseline?.sample).snapshot
            click(R.string.cancel, inDialog = true)

            checkpoint("echo")
            val activity = "org.adaptivedpi.android.HostedSessionEchoActivity"
            val echo = application.packageManager.getActivityInfo(ComponentName(testApp, activity), 0)
            check(echo.exported && echo.permission == Manifest.permission.DUMP)
            val permission = application.packageManager.getPermissionInfo(Manifest.permission.DUMP, 0)
            check(permission.packageName == "android" && permission.protection == PermissionInfo.PROTECTION_SIGNATURE)
            check(shell(automation, "id -u").trim() == "2000") { "Echo requires the ordinary ADB shell" }
            val launch = shell(automation,
                "am start -W --user current -n $testApp/$activity --es fixtureHost $fixtureHost --ei fixturePort $port")
            check(launch.lineSequence().any { it == "Status: ok" }) { "Independent Echo launch failed" }
            ui.node(setOf(testApp), "Independent Echo reply and EOF were not confirmed") {
                it.text?.toString() == "Echo complete"
            }
            check(automation.performGlobalAction(AccessibilityService.GLOBAL_ACTION_BACK))
            ui.awaitPackage(setOf(app))
            compose.waitUntil(12_000) {
                compose.runOnIdle {
                    check(VpnController.currentSessionId == session && VpnController.state.value == VpnState.EngineRunning)
                    echoConnectionReleased(session, baseline, VpnController.transport.value)
                }
            }
            checkpoint("after-echo")
            openSession(session)
            expectCapture(R.string.session_export_baseline)
            click(R.string.session_export_after_echo, inDialog = true)
            expectCapture(R.string.session_export_after_echo)
            click(R.string.cancel, inDialog = true)

            checkpoint("stop")
            click(R.string.nav_home)
            click(R.string.vpn_stop)
            compose.waitUntil(20_000) { VpnController.state.value == VpnState.Idle }
            compose.onNode(action(R.string.vpn_start)).assertExists()
            checkpoint("save")
            click(R.string.diagnostics)
            val expected = openPicker(session)
            documents.prepare(SUGGESTED, saved)
            documents.save()
            var report: ByteArray? = null
            compose.waitUntil(12_000) {
                if (!snapshotBusy()) report = documents.readDownload(saved)?.takeUnless(ByteArray::isEmpty)
                report != null
            }
            val bytes = checkNotNull(report)
            check(bytes.contentEquals(expected)) { "Downloads differs from the selected session report" }
            verifyHostedSessionReport(bytes, session)
            val savedEntries = downloads(automation)
            check(savedEntries == downloadsBefore + "./$saved") {
                "Save did not create exactly one Downloads document"
            }
            val stat = downloadMetadata(automation, saved)

            checkpoint("cancel")
            check(openPicker(session).contentEquals(expected)) { "The second export selected different report bytes" }
            documents.prepare(SUGGESTED, canceled)
            documents.cancel()
            compose.waitUntil(12_000) { !snapshotBusy() }
            openSession(session)
            expectText(string(R.string.session_export_terminal))
            click(R.string.cancel, inDialog = true)
            check(documents.readDownload(canceled) == null && downloads(automation) == savedEntries) {
                "Cancel created a Downloads document"
            }
            check(documents.readDownload(saved)?.contentEquals(bytes) == true &&
                downloadMetadata(automation, saved) == stat) { "Cancel changed the saved Downloads document" }
        } catch (failure: Throwable) {
            primary = failure
            throw failure
        } finally {
            var failure = primary
            var cleanupFailed = false
            for (file in listOf(saved, canceled)) {
                try {
                    documents.deleteDownload(file)
                } catch (cleanup: Throwable) {
                    cleanupFailed = true
                    if (failure == null) failure = cleanup else failure.addSuppressed(cleanup)
                }
            }
            if (failure != null && (cleanupFailed || failureStage != "unknown")) {
                try {
                    instrumentation.sendStatus(2, Bundle().apply {
                        putString("hostedSessionFailure", if (cleanupFailed) "cleanup" else failureStage)
                    })
                } catch (reportingFailure: Throwable) {
                    if (reportingFailure !== failure) failure.addSuppressed(reportingFailure)
                }
            }
            if (primary == null && failure != null) throw failure
        }
        instrumentation.sendStatus(2, Bundle().apply {
            putString("hostedSessionEvidence", "ECHO_AFTER_ECHO_STOP_IDLE_DOWNLOADS_SAVE_CANCEL")
        })
    }

    private fun sessionDialog() = isDialog() and
        hasAnyDescendant(hasText(string(R.string.session_export_title)) and !hasClickAction())

    private fun action(id: Int) = hasText(string(id)) and hasClickAction() and isEnabled()

    private fun click(id: Int, inDialog: Boolean = false) {
        val target = if (inDialog) action(id) and hasAnyAncestor(sessionDialog()) else action(id)
        visibleAction(target).performClick()
    }

    private fun visibleAction(target: SemanticsMatcher): SemanticsNodeInteraction {
        compose.waitUntil(12_000) { compose.onAllNodes(target).fetchSemanticsNodes().size == 1 }
        val node = compose.onNode(target)
        if (hasAnyAncestor(hasScrollAction()).matches(node.fetchSemanticsNode())) {
            node.performScrollTo()
        }
        return node.assertIsDisplayed()
    }

    private fun openSession(session: UUID) {
        click(R.string.session_export_title)
        expectText(session.toString())
    }

    private fun openPicker(session: UUID): ByteArray {
        openSession(session)
        expectText(string(R.string.session_export_terminal))
        val expected = selectedReport(session).text().toByteArray(Charsets.UTF_8)
        click(R.string.diagnostic_save, inDialog = true)
        return expected
    }

    private fun selectedReport(session: UUID): VpnSessionExportReport = compose.runOnIdle {
        val report = checkNotNull(ViewModelProvider(compose.activity)[VpnSessionExportViewModel::class.java].report.value)
        check(report.sessionId == session) { "The selected report owner changed" }
        report
    }

    private fun expectCapture(id: Int) =
        expectText(compose.activity.getString(R.string.session_export_captured, string(id)))

    private fun expectText(text: String) {
        val target = hasText(text) and hasAnyAncestor(sessionDialog())
        compose.waitUntil(12_000) { compose.onAllNodes(target).fetchSemanticsNodes().size == 1 }
    }

    private fun snapshotBusy(): Boolean =
        compose.runOnIdle { ViewModelProvider(compose.activity)[DiagnosticSnapshotPreparation::class.java].busy }

    private fun string(id: Int) = compose.activity.getString(id)

    private fun shell(automation: UiAutomation, command: String): String =
        ParcelFileDescriptor.AutoCloseInputStream(automation.executeShellCommand(command)).use {
            val data = it.readNBytes(4097)
            check(data.size <= 4096) { "Guest observation exceeded its bound" }
            data.toString(Charsets.UTF_8)
        }

    private fun downloadsShell(automation: UiAutomation, script: String): String {
        val data = automation.readHostedShellScript(script, 4097)
        check(data.size <= 4096) { "Guest observation exceeded its bound" }
        return data.toString(Charsets.UTF_8)
    }

    private fun downloads(automation: UiAutomation): Set<String> {
        val listed = downloadsShell(automation,
            "cd /sdcard/Download && find . -mindepth 1 -maxdepth 1 -print0 && printf ok")
        check(listed.endsWith("ok")) { "Downloads was unavailable" }
        val entries = listed.removeSuffix("ok").split('\u0000')
        check(entries.last().isEmpty() && entries.dropLast(1).all { it.startsWith("./") })
        return entries.dropLast(1).toSet()
    }

    private fun downloadMetadata(automation: UiAutomation, name: String): String {
        check(Regex("adaptive-dpi-ci-[0-9a-f]{32}\\.txt").matches(name))
        val result = downloadsShell(automation, "stat -c '%s|%i|%a|%u|%g|%y|%z' '/sdcard/Download/$name'")
        check(result.count { it == '|' } == 6 && result.count { it == '\n' } == 1) {
            "Saved file metadata was unavailable"
        }
        return result
    }

    private companion object {
        const val SUGGESTED = "adaptive-dpi-vpn-session.txt"
    }
}

private fun acceptHostedVpnConsentAndReturn(
    application: Context,
    automation: UiAutomation,
    ui: HostedSystemUi,
    checkpoint: (String) -> Unit,
) {
    check(Build.VERSION.SDK_INT == Build.VERSION_CODES.UPSIDE_DOWN_CAKE)
    val permission = Manifest.permission.POST_NOTIFICATIONS
    val permissionBefore = application.checkSelfPermission(permission)
    val consent = setOf("com.android.vpndialogs")
    ui.click(ui.node(consent, "System VPN confirmation did not appear") {
        it.viewIdResourceName == "android:id/button1" && it.isEnabled
    }, consent)

    if (permissionBefore != PackageManager.PERMISSION_GRANTED) {
        checkpoint("notification-dialog")
        // The fresh Android 14 guest may open a second dialog after VPN consent.
        // Dismiss only this app's notification request without choosing a permission.
        val controller = "com.android.permissioncontroller"
        val appName = application.getString(R.string.app_name)
        ui.node(setOf(controller), "The notification permission dialog did not appear") {
            it.viewIdResourceName == "$controller:id/permission_message" &&
                it.text?.toString() == "Allow $appName to send you notifications?"
        }
        check(automation.performGlobalAction(AccessibilityService.GLOBAL_ACTION_BACK)) {
            "The notification permission dialog did not close"
        }
    }
    checkpoint("vpn-return")
    ui.awaitPackage(setOf(application.packageName))
    check(application.checkSelfPermission(permission) == permissionBefore) {
        "The notification permission changed during VPN setup"
    }
}

private fun hostedStartOperation(
    before: VpnEventHistoryState,
    current: VpnEventHistoryState,
    notBefore: OffsetDateTime,
): UUID? {
    if (!before.loaded || !current.loaded || before.storageError || current.storageError ||
        before.droppedInformational != current.droppedInformational || before.droppedCritical != current.droppedCritical ||
        before.unreadableRecords != current.unreadableRecords
    ) return null
    val known = before.entries.mapTo(mutableSetOf()) { it.id }
    if (known.isNotEmpty() && current.entries.none { it.id in known }) return null
    val now = OffsetDateTime.now()
    val start = current.entries.singleOrNull {
        it.type == VpnEventType.StartRequested && it.id !in known && it.time.isAfter(notBefore) && !it.time.isAfter(now)
    }
    return start?.sessionId
}
