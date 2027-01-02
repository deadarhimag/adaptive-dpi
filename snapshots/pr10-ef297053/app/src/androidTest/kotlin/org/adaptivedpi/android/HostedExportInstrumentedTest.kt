package org.adaptivedpi.android

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.Bundle
import android.os.SystemClock
import android.view.accessibility.AccessibilityNodeInfo.AccessibilityAction
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasAnyDescendant
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isDialog
import androidx.compose.ui.test.isEnabled
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.lifecycle.ViewModelProvider
import androidx.test.platform.app.InstrumentationRegistry
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticCode
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticEvent
import org.adaptivedpi.android.vpn.diagnostics.VpnDiagnostics
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test
import java.util.Locale
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

class HostedExportInstrumentedTest {
    @get:Rule val compose = createAndroidComposeRule<MainActivity>()

    @Test
    fun restoresReportAtLargeFontAndExportsThroughSystemApps() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        assumeTrue("Requires the addressed hosted export fixture",
            InstrumentationRegistry.getArguments().getString("hostedExport") == "true")
        val context = instrumentation.targetContext
        val ui = HostedSystemUi(instrumentation.uiAutomation)
        ui.enableViewIds()
        val documents = HostedDocumentsUi(ui, instrumentation.uiAutomation, context.packageName)
        check(Locale.getDefault().language == "en") { "Requires the English CI guest profile" }

        val savedName = HostedDocumentsUi.uniqueName()
        val canceledName = HostedDocumentsUi.uniqueName()
        val receipts = LinkedBlockingQueue<Intent>(2)
        val receiver = object : BroadcastReceiver() {
            override fun onReceive(context: Context, intent: Intent) {
                check(receipts.offer(intent)) { "Duplicate share deliveries" }
            }
        }
        context.registerReceiver(receiver, IntentFilter(HostedDiagnosticShareActivity.RECEIPT),
            HostedDiagnosticShareActivity.PERMISSION, null, Context.RECEIVER_EXPORTED)
        val events = mutableListOf<DiagnosticEvent>()
        var checkpoint = "compose"
        var primary: Throwable? = null
        var acceptedWrite: SafFixture? = null
        try {
            assertLargeFont()
            val report = record(DiagnosticCode.SaveFailed).also(events::add)
            val payload = report.report().toByteArray(Charsets.UTF_8)
            val suggestedName = DiagnosticExports.fileName(report)
            assertReport(report)
            openExport()
            val oldActivity = compose.activity
            val newer = record(DiagnosticCode.ShareFailed).also(events::add)
            compose.waitForIdle()
            compose.activityRule.scenario.recreate()
            assertTrue("The Activity was not recreated", compose.activity !== oldActivity)
            assertLargeFont()
            assertExportActions()

            exportAction(R.string.cancel)
            assertReport(report)
            compose.onNode(hasText(newer.id.toString(), substring = true) and hasAnyAncestor(isDialog()))
                .assertDoesNotExist()
            checkpoint = "chooser"
            openExport()
            exportAction(R.string.diagnostic_share)
            val chooser = setOf("android", "com.android.intentresolver", "com.google.android.intentresolver")
            ui.awaitPackage(chooser)
            clickHostedShareRecipient(ui, chooser)
            val receipt = checkNotNull(receipts.poll(12, TimeUnit.SECONDS)) { "The local share recipient did not read the file" }
            assertEquals(suggestedName, receipt.getStringExtra("name"))
            assertTrue("The chooser delivered different report bytes", HostedDiagnosticShareActivity.reportDigest(payload) == receipt.getStringExtra("digest"))
            assertEquals(payload.size, receipt.getIntExtra("length", -1))
            val recipientUid = context.packageManager.getApplicationInfo(instrumentation.context.packageName, 0).uid
            assertTrue("The recipient must run under a separate UID", recipientUid != context.applicationInfo.uid)
            assertEquals(recipientUid, receipt.getIntExtra("readerUid", -1))
            ui.awaitPackage(setOf(context.packageName))
            assertTrue("The chooser delivered the report more than once", receipts.isEmpty())
            assertReport(report)

            checkpoint = "save"
            openExport()
            exportAction(R.string.diagnostic_save)
            documents.prepare(suggestedName, savedName)
            val whileSaving = record(DiagnosticCode.ShareFailed).also(events::add)
            documents.save()
            compose.waitUntil(12_000) {
                !snapshotBusy() && documents.readDownload(savedName)?.contentEquals(payload) == true
            }
            assertReport(report)

            checkpoint = "cancel"
            openExport()
            exportAction(R.string.diagnostic_save)
            documents.prepare(suggestedName, canceledName)
            documents.cancel()
            compose.waitUntil(12_000) { !snapshotBusy() }
            assertReport(report)
            assertTrue("Cancel created a second file", documents.readDownload(canceledName) == null)
            assertTrue("Cancel changed the saved file", documents.readDownload(savedName)?.contentEquals(payload) == true)

            checkpoint = "save"
            val queuedReports = listOf(newer, whileSaving)
            assertTrue("The original report must still be pending before Close",
                VpnDiagnostics.errorHistory.value.entries.any { it.id == report.id && !it.acknowledged })
            val closeReport = hasText(string(R.string.diagnostic_close)) and hasClickAction() and hasAnyAncestor(reportDialog())
            compose.onNode(closeReport).assertIsDisplayed().performClick()
            compose.waitUntil(5_000) {
                VpnDiagnostics.errorHistory.value.entries.any { it.id == report.id && it.acknowledged }
            }
            val pendingIds = VpnDiagnostics.errorHistory.value.entries.filterNot { it.acknowledged }.map { it.id }
            assertTrue("Close must leave both newer reports pending", queuedReports.all { it.id in pendingIds })
            queuedReports.forEach { VpnDiagnostics.acknowledge(it.id) }
            compose.waitUntil(5_000) { compose.onAllNodes(reportDialog()).fetchSemanticsNodes().isEmpty() }
            val fixture = SafFixture(context).also { acceptedWrite = it }
            clearDuringAcceptedTransportWrite(context, fixture)
        } catch (failure: Throwable) {
            primary = failure
            throw failure
        } finally {
            var failure = primary
            var cleanupFailed = false
            fun clean(action: () -> Unit) {
                try {
                    action()
                } catch (cleanup: Throwable) {
                    cleanupFailed = true
                    val previous = failure
                    if (previous == null) failure = cleanup
                    else if (previous !== cleanup) previous.addSuppressed(cleanup)
                }
            }
            clean { acceptedWrite?.release() }
            clean { context.unregisterReceiver(receiver) }
            clean { documents.deleteDownload(savedName) }
            clean { documents.deleteDownload(canceledName) }
            events.forEach { event -> clean { VpnDiagnostics.acknowledge(event.id) } }

            val terminal = failure
            if (terminal != null) {
                val stage = when {
                    cleanupFailed -> "cleanup"
                    terminal is AssertionError || terminal is Exception -> checkpoint
                    else -> null
                }
                if (stage != null) {
                    try {
                        instrumentation.sendStatus(2, Bundle().apply {
                            putString("hostedExportFailure", stage)
                        })
                    } catch (reportingFailure: Throwable) {
                        if (reportingFailure !== terminal) terminal.addSuppressed(reportingFailure)
                    }
                }
                if (primary == null) throw terminal
            }
        }
        instrumentation.sendStatus(2, Bundle().apply {
            putString("hostedExportEvidence", "COMPOSE_LARGE_TEXT_CHOOSER_READ_DOWNLOADS_SAVE_CANCEL")
        })
    }

    private fun clearDuringAcceptedTransportWrite(context: Context, fixture: SafFixture) {
        // Controlled provider URI from the addressed fixture; the real DocumentsUI path ran above.
        val snapshot = List(12_000) { "Hosted transport journal accepted write\n" }
        val expected = snapshot.joinToString("").toByteArray(Charsets.UTF_8)
        SafFixture.assertHealthy(checkNotNull(fixture.reset("success", expected.size).getBundle("previous")))
        val epoch = DiagnosticExports.epoch
        val operation = compose.runOnIdle {
            val owner = ViewModelProvider(compose.activity)[DiagnosticSnapshotPreparation::class.java]
            val key = owner.startPicker("transport", snapshot)
            checkNotNull(owner.finishPicker(context, fixture.uri, key, { null }, "transport"))
        }
        val pending = fixture.awaitState { it.getBoolean("writing") }
        SafFixture.assertHealthy(pending)
        assertEquals(1, pending.getInt("opened"))
        val testPackage = InstrumentationRegistry.getInstrumentation().context.packageName
        val providerUid = context.packageManager.getApplicationInfo(testPackage, 0).uid
        assertTrue("The provider must run under a separate UID", providerUid != context.applicationInfo.uid)
        assertEquals(providerUid, pending.getInt("uid"))
        assertTrue("The accepted provider write must still be active", operation.isActive && !pending.getBoolean("finished"))

        compose.onNode(hasText(string(R.string.settings)) and hasClickAction()).performClick()
        val clear = hasText(string(R.string.logs_clear)) and hasClickAction() and isEnabled()
        compose.onNode(clear and !hasAnyAncestor(isDialog())).performScrollTo().assertIsDisplayed().performClick()
        val confirmation = isDialog() and hasAnyDescendant(hasText(string(R.string.logs_clear_title)))
        compose.onNode(clear and hasAnyAncestor(confirmation)).assertIsDisplayed().performClick()
        compose.waitUntil(12_000) { DiagnosticExports.epoch == epoch + 1 && !snapshotBusy() }

        val blocked = fixture.healthyState()
        assertEquals(1, blocked.getInt("opened"))
        assertTrue("Clear must leave the accepted write pending until provider release",
            operation.isActive && blocked.getBoolean("writing") && !blocked.getBoolean("finished"))
        assertTrue("A stale transport snapshot must not open another output",
            !DiagnosticExports.saveTransportJournal(context, fixture.uri, snapshot, epoch))
        fixture.release()
        val complete = fixture.awaitState { it.getBoolean("finished") }
        SafFixture.assertHealthy(complete)
        assertEquals("success", complete.getString("outcome"))
        assertEquals(1, complete.getInt("opened"))
        assertEquals(expected.size, complete.getInt("bytes"))
        assertEquals(HostedDiagnosticShareActivity.reportDigest(expected), complete.getString("digest"))
        compose.waitUntil(12_000) { operation.isCompleted && !snapshotBusy() }
    }

    private fun record(code: DiagnosticCode): DiagnosticEvent {
        val previous = VpnDiagnostics.events.value.map { it.id }.toSet()
        VpnDiagnostics.record(code)
        return HostedSystemUi.await<DiagnosticEvent>("The synthetic diagnostic report did not appear") {
            VpnDiagnostics.events.value.firstOrNull { it.id !in previous && it.code == code }
        }
    }

    private fun assertLargeFont() {
        assertTrue("The Activity did not receive Android's 200% font scale",
            compose.activity.resources.configuration.fontScale in 1.99f..2.01f)
    }

    private fun reportDialog() =
        isDialog() and hasAnyDescendant(hasText(string(R.string.diagnostic_error)))

    private fun assertReport(event: DiagnosticEvent) {
        val inReport = hasAnyAncestor(reportDialog())
        compose.waitUntil(5_000) { compose.onAllNodes(reportDialog()).fetchSemanticsNodes().size == 1 }
        val identity = inReport and hasText(event.id.toString(), substring = true)
        if (compose.onAllNodes(identity).fetchSemanticsNodes().isEmpty()) {
            compose.onNode(inReport and hasText(string(R.string.diagnostic_technical)) and hasClickAction())
                .performScrollTo().performClick()
        }
        compose.onNode(identity).assertExists()
    }

    private fun openExport() {
        compose.onNode(hasAnyAncestor(reportDialog()) and hasText(string(R.string.diagnostic_export_error)) and hasClickAction())
            .performScrollTo().performClick()
        assertExportActions()
    }

    private fun assertExportActions() {
        for (resource in listOf(R.string.diagnostic_save, R.string.diagnostic_share, R.string.cancel)) {
            compose.onNode(exportButton(resource)).assertIsDisplayed()
        }
    }

    private fun exportAction(resource: Int) = compose.onNode(exportButton(resource)).performClick()

    private fun exportButton(resource: Int) =
        hasAnyAncestor(isDialog() and hasAnyDescendant(hasText(string(R.string.diagnostic_export_error)) and !hasClickAction())) and
            hasText(string(resource)) and hasClickAction() and isEnabled()

    private fun snapshotBusy(): Boolean =
        compose.runOnIdle { ViewModelProvider(compose.activity)[DiagnosticSnapshotPreparation::class.java].busy }

    private fun string(id: Int) = compose.activity.getString(id)
}

private fun clickHostedShareRecipient(ui: HostedSystemUi, chooser: Set<String>) {
    var nextScroll = 0L
    val expand = AccessibilityAction.ACTION_EXPAND.id
    val forward = AccessibilityAction.ACTION_SCROLL_FORWARD.id
    val recipient = HostedSystemUi.await("Share recipient did not appear in the system chooser") {
        ui.find(chooser) {
            it.text?.toString() == HostedDiagnosticShareActivity.LABEL ||
                it.contentDescription?.toString() == HostedDiagnosticShareActivity.LABEL
        } ?: run {
            val now = SystemClock.uptimeMillis()
            if (now >= nextScroll) {
                val moved = ui.find(chooser) { node ->
                    val actions = node.actionList
                    (actions.any { it.id == expand } && node.performAction(expand)) ||
                        (node.isScrollable && actions.any { it.id == forward } && node.performAction(forward))
                }
                // Give an accepted drawer expansion or scroll time to update the visible list.
                if (moved != null) nextScroll = now + 500
            }
            null
        }
    }
    ui.click(recipient, chooser)
}
