package org.adaptivedpi.android

import android.app.UiAutomation
import android.os.Bundle
import android.os.Process
import android.os.SystemClock
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import androidx.test.platform.app.InstrumentationRegistry
import androidx.test.runner.AndroidJUnitRunner
import org.junit.Assume.assumeTrue
import org.junit.Test

/** The additional runner targets the existing test APK, never the app being terminated. */
class HostedSafObserverRunner : AndroidJUnitRunner()

class HostedSafProcessInstrumentedTest {
    @Test
    fun returnsFromOpenTransportPickerAfterProcessDeath() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        assumeTrue("Requires the independent hosted SAF runner", instrumentation is HostedSafObserverRunner)
        val context = instrumentation.targetContext
        check(context.packageName == TEST_APP && Process.myUid() == context.applicationInfo.uid)
        val automation = instrumentation.uiAutomation
        val appUid = automation.shell("run-as $APP id -u").toIntOrNull()
        check(appUid != null && appUid >= 10_000 && appUid != Process.myUid())
        val ui = HostedSystemUi(automation)
        ui.enableViewIds()
        val documents = HostedDocumentsUi(ui, automation, APP)
        val oldName = HostedDocumentsUi.uniqueName()
        val newName = HostedDocumentsUi.uniqueName()
        var primary: Throwable? = null
        try {
            check(automation.appPid() == null) { "The independent run requires a clean app process" }
            val launch = automation.shell(
                "am start -W --user 0 -a android.intent.action.MAIN -c android.intent.category.LAUNCHER " +
                    "-n $APP/.MainActivity >/dev/null && printf ok",
            )
            check(launch == "ok") { "MainActivity did not launch normally" }
            ui.awaitPackage(setOf(APP))
            val originalPid = checkNotNull(automation.appPid())
            check(originalPid != Process.myPid())
            val birth = automation.birthTime(originalPid)

            ui.clickLabel(setOf(APP), "Diagnostics")
            openTransportPicker(ui)
            documents.prepare(SUGGESTED, oldName)
            val window = HostedSystemUi.await("The picker did not retain a saved app Activity") {
                automation.task()?.takeIf(SafTask::hasOpenPicker)
            }
            check(automation.appPid() == originalPid)
            // Revalidate the sole PID and its birth time inside the same shell command as SIGKILL.
            val killed = automation.shell(
                "run-as $APP /system/bin/sh -c '" +
                    "[ \"$(pidof $APP)\" = \"$originalPid\" ] && " +
                    "[ \"$(cut -d \" \" -f 22 /proc/$originalPid/stat)\" = \"$birth\" ] && " +
                    "kill -KILL $originalPid' && printf ok",
            )
            check(killed == "ok") { "The original PID was not signalled" }
            HostedSystemUi.await("The app did not die with the same picker still open") {
                val retained = automation.task()
                true.takeIf {
                    automation.appPid() == null && retained?.keepsOpenPicker() == true &&
                        retained.samePicker(window)
                }
            }

            // The new app process must actually handle this result. A merely resumed task or
            // an empty file created by DocumentsUI cannot prove delivery to the callback.
            val picker = ui.awaitPackage(DOCUMENTS)
            ui.node(setOf(picker), "The retained picker no longer has the original Downloads filename") {
                it.isEditable && it.text?.toString() == oldName
            }
            check(automation.appPid() == null && automation.task()?.let {
                it.keepsOpenPicker() && it.samePicker(window)
            } == true)
            automation.expectReportToast("The report is no longer available") { documents.save() }
            val restoredPid = checkNotNull(automation.appPid())
            check(restoredPid != originalPid && restoredPid != Process.myPid())
            HostedSystemUi.await("The original task did not resume after the picker result") {
                automation.task()?.takeIf { it.resumedWithoutPicker(window) }
            }
            check(documents.readDownload(oldName)?.isEmpty() == true) { "The stale result wrote transport data" }
            check(ui.find(setOf(APP)) { it.text?.toString() == "Retry saving" } == null) {
                "The old in-memory transport snapshot offered a retry"
            }

            openTransportPicker(ui)
            documents.prepare(SUGGESTED, newName)
            automation.expectReportToast("Report saved") { documents.save() }
            val fresh = checkNotNull(documents.readDownload(newName))
            check(fresh.toString(Charsets.UTF_8).startsWith("Журнал транспорта adaptive-dpi-android\n"))
            check(documents.readDownload(oldName)?.isEmpty() == true)
            check(automation.appPid() == restoredPid)
            HostedSystemUi.await("The new save left the restored task") {
                automation.task()?.takeIf { it.resumedWithoutPicker(window) }
            }
        } catch (failure: Throwable) {
            primary = failure
            throw failure
        } finally {
            var terminal = primary
            for (name in listOf(oldName, newName)) {
                try {
                    documents.deleteDownload(name)
                } catch (cleanup: Throwable) {
                    if (terminal == null) terminal = cleanup
                    else if (terminal !== cleanup) terminal.addSuppressed(cleanup)
                }
            }
            if (primary == null && terminal != null) throw terminal
        }
        instrumentation.sendStatus(2, Bundle().apply {
            putString("hostedSafProcessEvidence", "RETURNED_TO_NEW_PROCESS_OLD_SNAPSHOT_UNAVAILABLE_FRESH_SAVE")
        })
    }

    private fun openTransportPicker(ui: HostedSystemUi) {
        val packages = setOf(APP)
        val forward = AccessibilityNodeInfo.ACTION_SCROLL_FORWARD
        var nextScroll = 0L
        val action = HostedSystemUi.await("The transport export action is not visible") {
            ui.find(packages) { node ->
                (node.text?.toString() == "Export transport log" ||
                    node.contentDescription?.toString() == "Export transport log") && node.isEnabled
            } ?: run {
                val now = SystemClock.uptimeMillis()
                if (now >= nextScroll) {
                    ui.find(packages) { it.isScrollable && it.actionList.any { action -> action.id == forward } }
                        ?.performAction(forward)
                    nextScroll = now + 500L
                }
                null
            }
        }
        ui.click(action, packages)
        ui.clickLabel(packages, "Save")
    }

    private fun UiAutomation.expectReportToast(text: String, action: () -> Unit) {
        executeAndWaitForEvent(Runnable(action), { event ->
            event.eventType == AccessibilityEvent.TYPE_NOTIFICATION_STATE_CHANGED &&
                event.packageName?.toString() == APP &&
                event.className?.toString() == "android.widget.Toast" &&
                event.text.map(CharSequence::toString) == listOf(text)
        }, 12_000)
    }

    private fun UiAutomation.birthTime(pid: Int): Long {
        val raw = shell("run-as $APP cut -d ' ' -f 22 /proc/$pid/stat")
        return checkNotNull(raw.toLongOrNull()?.takeIf { it > 0 }) { "The original process was not identifiable" }
    }

    private fun UiAutomation.appPid(): Int? {
        val value = shell("pidof $APP || { [ \"$?\" = 1 ] && printf absent; }")
        if (value == "absent") return null
        return checkNotNull(value.toIntOrNull()?.takeIf { it > 1 }) { "Expected a unique app PID" }
    }

    private fun UiAutomation.task() = parseSafTask(shell("dumpsys activity -a activities", limit = 524_288))

    private fun UiAutomation.shell(command: String, limit: Int = 8192): String {
        val output = readHostedShellScript(command, limit + 1)
        check(output.size <= limit && 0.toByte() !in output)
        return output.toString(Charsets.UTF_8).trim()
    }

    private companion object {
        const val APP = "org.adaptivedpi.android"
        const val TEST_APP = "$APP.test"
        const val SUGGESTED = "adaptive-dpi-transport.txt"
        val DOCUMENTS = setOf("com.android.documentsui", "com.google.android.documentsui")
    }
}
