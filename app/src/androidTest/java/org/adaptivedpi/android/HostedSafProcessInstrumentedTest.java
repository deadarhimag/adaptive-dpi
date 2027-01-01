package org.adaptivedpi.android;

import static org.adaptivedpi.android.HostedSystemUi.require;
import static org.adaptivedpi.android.HostedSystemUi.text;
import static org.junit.Assume.assumeTrue;

import android.app.Instrumentation;
import android.app.UiAutomation;
import android.content.Context;
import android.os.Bundle;
import android.os.Process;
import android.os.SystemClock;
import android.view.accessibility.AccessibilityEvent;
import android.view.accessibility.AccessibilityNodeInfo;
import androidx.test.platform.app.InstrumentationRegistry;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashSet;
import java.util.Set;
import org.junit.Test;

public final class HostedSafProcessInstrumentedTest {
    private static final String APP = "org.adaptivedpi.android";
    private static final String TEST_APP = APP + ".test";
    private static final String SUGGESTED = "adaptive-dpi-transport.txt";
    private static final Set<String> APP_WINDOW = Collections.singleton(APP);
    private static final Set<String> DOCUMENTS = new HashSet<>(
            Arrays.asList("com.android.documentsui", "com.google.android.documentsui"));

    @Test
    public void returnsFromOpenTransportPickerAfterProcessDeath() throws Throwable {
        Instrumentation instrumentation = InstrumentationRegistry.getInstrumentation();
        assumeTrue("Requires the independent hosted SAF runner", instrumentation instanceof HostedSafObserverRunner);
        Context context = instrumentation.getTargetContext();
        require(TEST_APP.equals(context.getPackageName()) && Process.myUid() == context.getApplicationInfo().uid,
                "The observer must run under the test APK UID");
        UiAutomation automation = instrumentation.getUiAutomation();
        int appUid = Integer.parseInt(shell(automation, "run-as " + APP + " id -u", 8192));
        require(appUid >= 10_000 && appUid != Process.myUid(), "The app must have a separate UID");

        HostedSystemUi ui = new HostedSystemUi(automation);
        ui.enableViewIds();
        HostedDocumentsUi documents = new HostedDocumentsUi(ui, automation, APP);
        String oldName = HostedDocumentsUi.uniqueName();
        String newName = HostedDocumentsUi.uniqueName();
        Throwable primary = null;
        try {
            require(appPid(automation) == null, "The independent run requires a clean app process");
            String launch = shell(automation, "am start -W --user 0 -a android.intent.action.MAIN "
                    + "-c android.intent.category.LAUNCHER -n " + APP + "/.MainActivity >/dev/null && printf ok", 8192);
            require("ok".equals(launch), "MainActivity did not launch normally");
            ui.awaitPackage(APP_WINDOW);
            Integer original = appPid(automation);
            require(original != null && original != Process.myPid(), "The original PID was not identifiable");
            long birth = Long.parseLong(shell(automation,
                    "run-as " + APP + " cut -d ' ' -f 22 /proc/" + original + "/stat", 8192));
            require(birth > 0, "The original process was not identifiable");
            ui.clickLabel(APP_WINDOW, "Diagnostics");
            openTransportPicker(ui);
            documents.prepare(SUGGESTED, oldName);
            SafTask window = HostedSystemUi.await("The picker did not retain a saved app Activity", () -> {
                SafTask observed = task(automation);
                return observed != null && observed.hasOpenPicker() ? observed : null;
            });
            require(original.equals(appPid(automation)), "The app process changed before the boundary");
            // Revalidate the sole PID and its birth time in the same shell command as SIGKILL.
            String killed = shell(automation, "run-as " + APP + " /system/bin/sh -c '"
                    + "[ \"$(pidof " + APP + ")\" = \"" + original + "\" ] && "
                    + "[ \"$(cut -d \" \" -f 22 /proc/" + original + "/stat)\" = \"" + birth + "\" ] && "
                    + "kill -KILL " + original + "' && printf ok", 8192);
            require("ok".equals(killed), "The original PID was not signalled");
            HostedSystemUi.await("The app did not die with the same picker still open",
                    () -> retained(automation, window) ? Boolean.TRUE : null);

            String picker = ui.awaitPackage(DOCUMENTS);
            ui.node(Collections.singleton(picker), "The retained picker no longer has the original Downloads filename",
                    item -> item.isEditable() && oldName.equals(text(item.getText())));
            require(appPid(automation) == null && sameOpenPicker(task(automation), window),
                    "The original picker changed before delivery");
            // A resumed task or the empty DocumentsUI file alone cannot prove callback delivery.
            saveAndExpectToast(automation, documents, "The report is no longer available");
            Integer restored = appPid(automation);
            require(restored != null && !restored.equals(original) && restored != Process.myPid(),
                    "The picker did not restore a new app process");
            awaitResumed(automation, window, "The original task did not resume after the picker result");
            verifyEmpty(documents, oldName);
            require(ui.find(APP_WINDOW, item -> "Retry saving".equals(text(item.getText()))) == null,
                    "The old in-memory transport snapshot offered a retry");

            openTransportPicker(ui);
            documents.prepare(SUGGESTED, newName);
            saveAndExpectToast(automation, documents, "Report saved");
            byte[] fresh = documents.readDownload(newName);
            require(fresh != null && new String(fresh, StandardCharsets.UTF_8)
                    .startsWith("Журнал транспорта adaptive-dpi-android\n"), "The fresh transport document was not saved");
            verifyEmpty(documents, oldName);
            require(restored.equals(appPid(automation)), "The new Save changed the restored process");
            awaitResumed(automation, window, "The new save left the restored task");
        } catch (Throwable failure) {
            primary = failure;
            throw failure;
        } finally {
            Throwable terminal = primary;
            for (String name : new String[]{oldName, newName}) {
                try {
                    documents.deleteDownload(name);
                } catch (Throwable cleanup) {
                    if (terminal == null) {
                        terminal = cleanup;
                    } else if (terminal != cleanup) {
                        terminal.addSuppressed(cleanup);
                    }
                }
            }
            if (primary == null && terminal != null) {
                throw terminal;
            }
        }
        Bundle evidence = new Bundle();
        evidence.putString("hostedSafProcessEvidence", "RETURNED_TO_NEW_PROCESS_OLD_SNAPSHOT_UNAVAILABLE_FRESH_SAVE");
        instrumentation.sendStatus(2, evidence);
    }

    private static boolean retained(UiAutomation automation, SafTask original) {
        SafTask observed = task(automation);
        return appPid(automation) == null && sameOpenPicker(observed, original);
    }

    private static boolean sameOpenPicker(SafTask observed, SafTask original) {
        return observed != null && observed.keepsOpenPicker() && observed.samePicker(original);
    }

    private static void awaitResumed(UiAutomation automation, SafTask original, String reason) {
        HostedSystemUi.await(reason, () -> {
            SafTask observed = task(automation);
            return observed != null && observed.resumedWithoutPicker(original) ? observed : null;
        });
    }

    private static void verifyEmpty(HostedDocumentsUi documents, String name) {
        byte[] data = documents.readDownload(name);
        require(data != null && data.length == 0, "The stale result wrote transport data");
    }

    private static void openTransportPicker(HostedSystemUi ui) {
        int forward = AccessibilityNodeInfo.ACTION_SCROLL_FORWARD;
        long[] nextScroll = {0};
        AccessibilityNodeInfo export = HostedSystemUi.await("The transport export action is not visible", () -> {
            AccessibilityNodeInfo action = ui.find(APP_WINDOW, node -> node.isEnabled()
                    && ("Export transport log".equals(text(node.getText()))
                    || "Export transport log".equals(text(node.getContentDescription()))));
            if (action == null && SystemClock.uptimeMillis() >= nextScroll[0]) {
                long now = SystemClock.uptimeMillis();
                AccessibilityNodeInfo scroll = ui.find(APP_WINDOW, node -> node.isScrollable()
                        && node.getActionList().stream().anyMatch(item -> item.getId() == forward));
                if (scroll != null) {
                    scroll.performAction(forward);
                }
                nextScroll[0] = now + 500;
            }
            return action;
        });
        ui.click(export, APP_WINDOW);
        ui.clickLabel(APP_WINDOW, "Save");
    }

    private static void saveAndExpectToast(UiAutomation automation, HostedDocumentsUi documents, String expected)
            throws java.util.concurrent.TimeoutException {
        automation.executeAndWaitForEvent(documents::save, event ->
                event.getEventType() == AccessibilityEvent.TYPE_NOTIFICATION_STATE_CHANGED
                && APP.equals(text(event.getPackageName())) && "android.widget.Toast".equals(text(event.getClassName()))
                && event.getText().size() == 1 && expected.equals(text(event.getText().get(0))), 12_000);
    }

    private static Integer appPid(UiAutomation automation) {
        String value = shell(automation, "pidof " + APP + " || { [ \"$?\" = 1 ] && printf absent; }", 8192);
        if ("absent".equals(value)) {
            return null;
        }
        int pid = Integer.parseInt(value);
        require(pid > 1, "Expected a unique app PID");
        return pid;
    }

    private static SafTask task(UiAutomation automation) {
        return SafTask.parse(shell(automation, "dumpsys activity -a activities", 524_288));
    }

    private static String shell(UiAutomation automation, String command, int limit) {
        byte[] output = HostedDocumentsUi.readShell(automation, command, limit + 1);
        require(output.length <= limit, "Guest shell output exceeded its limit");
        for (byte value : output) {
            require(value != 0, "Invalid guest shell output");
        }
        return new String(output, StandardCharsets.UTF_8).trim();
    }
}
