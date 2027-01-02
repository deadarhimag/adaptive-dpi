package org.adaptivedpi.android;

import static org.adaptivedpi.android.HostedSafObserverRunner.checkpoint;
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
import java.util.UUID;
import java.util.concurrent.TimeoutException;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import org.adaptivedpi.android.HostedSafObserverRunner.Step;
import org.junit.Test;

public final class HostedSafProcessInstrumentedTest {
    private static final String APP = "org.adaptivedpi.android";
    private static final String TEST_APP = APP + ".test";
    private static final String RESULT_ATTEMPT = TEST_APP + ".HOSTED_SAF_RESULT_ATTEMPT";
    private static final String SUGGESTED = "adaptive-dpi-transport.txt";
    private static final String DIAGNOSTICS_CONTENT = "diagnostics-content";
    private static final String DIAGNOSTICS_NAVIGATION = "diagnostics-navigation";
    private static final String RETRY_SAVING = "Retry saving";
    private static final String TRANSPORT_EXPORT = "diagnostics-transport-export";
    private static final String TRANSPORT_SAVE = "diagnostics-transport-save";
    private static final Set<String> APP_WINDOW = Collections.singleton(APP);
    private static final Set<String> DOCUMENTS = new HashSet<>(
            Arrays.asList("com.android.documentsui", "com.google.android.documentsui"));

    @Test
    public void returnsFromOpenTransportPickerAfterProcessDeath() throws Throwable {
        Instrumentation instrumentation = InstrumentationRegistry.getInstrumentation();
        assumeTrue("Requires the independent hosted SAF runner", instrumentation instanceof HostedSafObserverRunner);
        checkpoint(Step.OBSERVER_METHOD, false);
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
        String resultAttempt = UUID.randomUUID().toString().replace("-", "");
        Throwable primary = null;
        SafResultObservation oldToastTrace;
        SafResultObservation freshToastTrace;
        try {
            require(appPid(automation) == null, "The independent run requires a clean app process");
            checkpoint(Step.TARGET_LAUNCH, false);
            String launch = shell(automation, "am start -W --user 0 -a android.intent.action.MAIN "
                    + "-c android.intent.category.LAUNCHER --es " + RESULT_ATTEMPT + " " + resultAttempt
                    + " -n " + APP + "/.MainActivity >/dev/null && printf ok", 8192);
            require("ok".equals(launch), "MainActivity did not launch normally");
            ui.awaitPackage(APP_WINDOW);
            Integer original = appPid(automation);
            require(original != null && original != Process.myPid(), "The original PID was not identifiable");
            long birth = processBirth(automation, original);
            require(birth > 0, "The original process was not identifiable");
            checkpoint(Step.TARGET_LAUNCH, true);
            checkpoint(Step.DIAGNOSTICS_CLICK, false);
            ui.clickLabel(APP_WINDOW, "Diagnostics");
            checkpoint(Step.DIAGNOSTICS_CLICK, true);
            checkpoint(Step.PICKER_REQUEST, false);
            openTransportPicker(ui, false);
            checkpoint(Step.PICKER_REQUEST, true);
            checkpoint(Step.PICKER_PREPARE, false);
            documents.prepare(SUGGESTED, oldName);
            checkpoint(Step.PICKER_PREPARE, true);
            checkpoint(Step.PICKER_TASK_PIN, false);
            SafTask window = awaitOpenPicker(automation);
            require(original.equals(appPid(automation)), "The app process changed before the boundary");
            checkpoint(Step.PICKER_TASK_PIN, true);
            checkpoint(Step.TARGET_KILL, false);
            // Revalidate the sole PID and its birth time in the same shell command as SIGKILL.
            String killed = shell(automation, "run-as " + APP + " /system/bin/sh -c '"
                    + "[ \"$(pidof " + APP + ")\" = \"" + original + "\" ] && "
                    + "[ \"$(cut -d \" \" -f 22 /proc/" + original + "/stat)\" = \"" + birth + "\" ] && "
                    + "kill -KILL " + original + "' && printf ok", 8192);
            require("ok".equals(killed), "The original PID was not signalled");
            checkpoint(Step.TARGET_KILL, true);
            checkpoint(Step.PICKER_RETAINED, false);
            HostedSystemUi.await("The app did not die with the same picker still open",
                    () -> retained(automation, window) ? Boolean.TRUE : null);

            String picker = ui.awaitPackage(DOCUMENTS);
            ui.node(Collections.singleton(picker), "The retained picker no longer has the original Downloads filename",
                    item -> item.isEditable() && oldName.equals(text(item.getText())));
            require(appPid(automation) == null && sameOpenPicker(task(automation), window),
                    "The original picker changed before delivery");
            checkpoint(Step.PICKER_RETAINED, true);
            // A resumed task or the empty DocumentsUI file alone cannot prove callback delivery.
            checkpoint(Step.OLD_RESULT, false);
            oldToastTrace = saveAndExpectToast(automation, documents, resultAttempt, original, null, 0);
            Integer restored = appPid(automation);
            require(restored != null && !restored.equals(original) && restored != Process.myPid(),
                    "The picker did not restore a new app process");
            long restoredBirth = processBirth(automation, restored);
            require(restoredBirth > 0, "The restored process was not identifiable");
            require(oldToastTrace == null || oldToastTrace.matchesProcess(restored, restoredBirth),
                    "The old feedback belonged to a different restored process");
            awaitResumed(automation, window, "The original task did not resume after the picker result");
            verifyEmpty(documents, oldName);
            require(ui.find(APP_WINDOW, item -> RETRY_SAVING.equals(text(item.getText()))) == null,
                    "The old in-memory transport snapshot offered a retry");
            checkpoint(Step.OLD_RESULT, true);
            checkpoint(Step.NEW_SAVE, false);

            require(restored.equals(appPid(automation)) && restoredBirth == processBirth(automation, restored),
                    "The app process changed before opening the new picker");
            openTransportPicker(ui, true);
            documents.prepare(SUGGESTED, newName);
            freshToastTrace = saveAndExpectToast(automation, documents, resultAttempt, original,
                    restored, restoredBirth);
            byte[] fresh = documents.readDownload(newName);
            require(fresh != null && new String(fresh, StandardCharsets.UTF_8)
                    .startsWith("Журнал транспорта adaptive-dpi-android\n"), "The fresh transport document was not saved");
            verifyEmpty(documents, oldName);
            require(restored.equals(appPid(automation)) && restoredBirth == processBirth(automation, restored),
                    "The new Save changed the restored process");
            awaitResumed(automation, window, "The new save left the restored task");
            checkpoint(Step.NEW_SAVE, true);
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
        checkpoint(Step.OBSERVER_METHOD, true);
        Bundle evidence = new Bundle();
        evidence.putString("hostedSafProcessEvidence", "RETURNED_TO_NEW_PROCESS_OLD_SNAPSHOT_UNAVAILABLE_FRESH_SAVE"
                + " OLD_FEEDBACK=" + feedbackChannel(oldToastTrace)
                + " NEW_FEEDBACK=" + feedbackChannel(freshToastTrace));
        instrumentation.sendStatus(2, evidence);
    }

    private static SafTask awaitOpenPicker(UiAutomation automation) {
        SafTask.Observation[] last = {null};
        boolean[] readFailed = {false};
        try {
            return HostedSystemUi.await("The picker did not retain a saved app Activity", () -> {
                try {
                    last[0] = SafTask.observe(taskDump(automation));
                } catch (RuntimeException failure) {
                    readFailed[0] = true;
                    throw failure;
                }
                SafTask parsed = last[0].task;
                return parsed != null && parsed.hasOpenPicker() ? parsed : null;
            });
        } catch (RuntimeException failure) {
            String observation = readFailed[0] ? "snapshot=READ_FAILED"
                    : last[0] == null ? "snapshot=UNPARSED" : last[0].openPickerEvidence();
            failure.addSuppressed(new OpenPickerEvidence(observation));
            throw failure;
        }
    }

    private static final class OpenPickerEvidence extends Exception {
        private OpenPickerEvidence(String observation) {
            super("check=PICKER_TASK_PIN " + observation, null, false, false);
        }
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

    private static void openTransportPicker(HostedSystemUi ui, boolean returnToDiagnostics) {
        int forward = AccessibilityNodeInfo.ACTION_SCROLL_FORWARD;
        long[] nextScroll = {0};
        PickerActionState[] navigationOutcome = {null};
        PickerActionState[] last = {PickerActionState.DIAGNOSTICS_UNOBSERVED};
        AccessibilityNodeInfo export;
        try {
            export = HostedSystemUi.await("The transport export action is not visible", () -> {
                AccessibilityNodeInfo diagnostics = returnToDiagnostics
                        ? ui.findInActiveWindow(APP_WINDOW,
                                node -> DIAGNOSTICS_CONTENT.equals(node.getViewIdResourceName()))
                        : ui.find(APP_WINDOW, node -> DIAGNOSTICS_CONTENT.equals(node.getViewIdResourceName()));
                if (diagnostics == null) {
                    if (!returnToDiagnostics) {
                        last[0] = PickerActionState.DIAGNOSTICS_UNOBSERVED;
                    } else if (navigationOutcome[0] != null) {
                        last[0] = navigationOutcome[0];
                    } else {
                        AccessibilityNodeInfo navigation = ui.findInActiveWindow(APP_WINDOW,
                                node -> DIAGNOSTICS_NAVIGATION.equals(node.getViewIdResourceName()));
                        PickerActionState state = diagnosticsNavigationState(navigation);
                        last[0] = state;
                        if (state == PickerActionState.DIAGNOSTICS_NAVIGATION_ACTIONABLE) {
                            navigationOutcome[0] = ui.clickInActiveWindow(navigation, APP_WINDOW)
                                    ? PickerActionState.DIAGNOSTICS_NAVIGATION_REQUESTED
                                    : PickerActionState.DIAGNOSTICS_NAVIGATION_REJECTED;
                            last[0] = navigationOutcome[0];
                        }
                    }
                    return null;
                }
                AccessibilityNodeInfo action = HostedSystemUi.findInWindow(diagnostics, APP_WINDOW,
                        node -> node.getWindowId() == diagnostics.getWindowId()
                                && TRANSPORT_EXPORT.equals(node.getViewIdResourceName()));
                if (action != null) {
                    last[0] = PickerActionState.EXPORT_UNAVAILABLE;
                    return action.isEnabled() && action.isClickable() ? action : null;
                }
                long now = SystemClock.uptimeMillis();
                if (!diagnostics.isScrollable()
                        || diagnostics.getActionList().stream().noneMatch(item -> item.getId() == forward)) {
                    last[0] = PickerActionState.NO_FORWARD_SCROLL;
                } else if (now >= nextScroll[0]) {
                    last[0] = diagnostics.performAction(forward)
                            ? PickerActionState.SCROLLED : PickerActionState.SCROLL_REJECTED;
                    nextScroll[0] = now + 500;
                }
                return null;
            });
        } catch (IllegalStateException failure) {
            failure.addSuppressed(new PickerActionEvidence(last[0]));
            throw failure;
        }
        if (returnToDiagnostics) {
            require(ui.findInActiveWindow(APP_WINDOW, item -> RETRY_SAVING.equals(text(item.getText()))) == null,
                    "The old in-memory transport snapshot offered a retry after returning to Diagnostics");
        }
        ui.click(export, APP_WINDOW);
        AccessibilityNodeInfo save = ui.node(APP_WINDOW, "The transport preview save action is not visible",
                node -> TRANSPORT_SAVE.equals(node.getViewIdResourceName()) && node.isEnabled() && node.isClickable());
        ui.click(save, APP_WINDOW);
    }

    private static PickerActionState diagnosticsNavigationState(AccessibilityNodeInfo navigation) {
        if (navigation == null || !navigation.isEnabled() || !navigation.isClickable()) {
            return PickerActionState.DIAGNOSTICS_NAVIGATION_UNAVAILABLE;
        }
        return navigation.isSelected() ? PickerActionState.DIAGNOSTICS_NAVIGATION_SELECTED
                : PickerActionState.DIAGNOSTICS_NAVIGATION_ACTIONABLE;
    }

    private enum PickerActionState {
        DIAGNOSTICS_UNOBSERVED, EXPORT_UNAVAILABLE, NO_FORWARD_SCROLL, SCROLLED, SCROLL_REJECTED,
        DIAGNOSTICS_NAVIGATION_UNAVAILABLE, DIAGNOSTICS_NAVIGATION_SELECTED, DIAGNOSTICS_NAVIGATION_ACTIONABLE,
        DIAGNOSTICS_NAVIGATION_REQUESTED, DIAGNOSTICS_NAVIGATION_REJECTED
    }

    private static final class PickerActionEvidence extends Exception {
        private PickerActionEvidence(PickerActionState state) {
            super("check=TRANSPORT_EXPORT_ACTION observation=" + state.name(), null, false, false);
        }
    }

    private static final long FEEDBACK_TIMEOUT_MS = 12_000;
    private static final long FEEDBACK_TIMEOUT_NS = 12_000_000_000L;

    // A trace is returned only when Android confirmed the toast through its dispatch callback.
    private static SafResultObservation saveAndExpectToast(UiAutomation automation, HostedDocumentsUi documents,
                                                           String attempt, int original, Integer restored,
                                                           long restoredBirth)
            throws TimeoutException {
        boolean old = restored == null;
        String expected = old ? "The report is no longer available" : "Report saved";
        long[] clickAt = {0};
        try {
            AccessibilityEvent toast = automation.executeAndWaitForEvent(
                    () -> documents.save(() -> clickAt[0] = SystemClock.elapsedRealtimeNanos()), event ->
                            event.getEventType() == AccessibilityEvent.TYPE_NOTIFICATION_STATE_CHANGED
                            && APP.equals(text(event.getPackageName()))
                            && "android.widget.Toast".equals(text(event.getClassName()))
                            && event.getText().size() == 1 && expected.equals(text(event.getText().get(0))),
                    FEEDBACK_TIMEOUT_MS);
            toast.recycle();
            return null;
        } catch (TimeoutException failure) {
            SafResultObservation observation = readSaveResult(automation, original, restored, restoredBirth, attempt);
            if (observation != null && observation.provesToast(old, clickAt[0], FEEDBACK_TIMEOUT_NS)) {
                return observation;
            }
            failure.addSuppressed(new SaveFeedbackEvidence(old, observation));
            throw failure;
        }
    }

    private static String feedbackChannel(SafResultObservation trace) {
        return trace == null ? "ACCESSIBILITY" : "SYSTEM_TOAST_CALLBACK";
    }

    private static SafResultObservation readSaveResult(UiAutomation automation, int original,
                                                       Integer expectedPid, long expectedBirth, String attempt) {
        try {
            Integer pid = appPid(automation);
            if (pid == null || pid == original || pid == Process.myPid()
                    || (expectedPid != null && !expectedPid.equals(pid))) {
                return null;
            }
            long birth = processBirth(automation, pid);
            if (birth <= 0 || (expectedPid != null && birth != expectedBirth)) {
                return null;
            }
            String trace = shell(automation, "logcat -b main -d --pid=" + pid
                    + " -v raw -s AdaptiveSafResult:I '*:S' && printf '%s\\n' ADPI_SAF_TRACE_END", 8192);
            if (!pid.equals(appPid(automation)) || birth != processBirth(automation, pid)) {
                return null;
            }
            return SafResultObservation.parse(trace, attempt, pid, birth);
        } catch (RuntimeException | AssertionError failure) {
            return null;
        }
    }

    private static final class SaveFeedbackEvidence extends Exception {
        private SaveFeedbackEvidence(boolean old, SafResultObservation observation) {
            super("check=" + (old ? "OLD_RESULT" : "NEW_SAVE") + " "
                    + (observation == null ? "trace=UNAVAILABLE" : observation.phaseEvidence(old)),
                    null, false, false);
        }
    }

    static final class SafResultObservation {
        private static final String END = "ADPI_SAF_TRACE_END";
        private static final Pattern ATTEMPT = Pattern.compile("[a-f0-9]{32}");
        private static final Pattern LINE =
                Pattern.compile(" birth=([1-9][0-9]{0,18}) at=([1-9][0-9]{0,18}) event=([A-Z_]+)");

        private enum Event {
            PICKER_PRESENT, PICKER_ABSENT, CALLBACK_URI, CALLBACK_NULL,
            HANDLING_ACCEPTED, HANDLING_REFUSED, STALE_FEEDBACK, STALE_TOAST_SHOWN,
            SAVED_FEEDBACK, SAVED_TOAST_SHOWN
        }

        private final Event[] events = new Event[9];
        private final long[] times = new long[9];
        private final int pid;
        private final long birth;

        private SafResultObservation(int pid, long birth) {
            this.pid = pid;
            this.birth = birth;
        }

        static SafResultObservation parse(String trace, String attempt, int pid, long birth) {
            String[] lines = trace.split("\\R");
            if (pid <= 1 || birth <= 0 || !ATTEMPT.matcher(attempt).matches()
                    || lines.length == 0 || !lines[lines.length - 1].equals(END)) {
                return null;
            }
            SafResultObservation observation = new SafResultObservation(pid, birth);
            String prefix = "ADPI_SAF_RESULT_V2 attempt=" + attempt;
            int index = 0;
            for (int lineNumber = 0; lineNumber < lines.length - 1; lineNumber++) {
                String line = lines[lineNumber];
                if (line.equals(END)) {
                    return null;
                }
                if (!line.startsWith(prefix)) {
                    continue;
                }
                Matcher matched = LINE.matcher(line.substring(prefix.length()));
                if (!matched.matches() || index == observation.events.length) {
                    return null;
                }
                try {
                    if (Long.parseLong(matched.group(1)) != birth) {
                        return null;
                    }
                    Event event = Event.valueOf(matched.group(3));
                    long at = Long.parseLong(matched.group(2));
                    if ((index > 0 && at <= observation.times[index - 1]) || !observation.follows(index, event)) {
                        return null;
                    }
                    observation.events[index] = event;
                    observation.times[index] = at;
                    index++;
                } catch (IllegalArgumentException unknown) {
                    return null;
                }
            }
            return index == 0 ? null : observation;
        }

        private boolean follows(int index, Event event) {
            switch (index) {
                case 0:
                    return event == Event.PICKER_PRESENT || event == Event.PICKER_ABSENT;
                case 1:
                case 5:
                    return event == Event.CALLBACK_URI || event == Event.CALLBACK_NULL;
                case 2:
                case 6:
                    return event == Event.HANDLING_ACCEPTED || event == Event.HANDLING_REFUSED;
                case 3:
                    return events[1] == Event.CALLBACK_URI && events[2] == Event.HANDLING_ACCEPTED
                            && event == Event.STALE_FEEDBACK;
                case 4:
                    return event == Event.STALE_TOAST_SHOWN;
                case 7:
                    return events[5] == Event.CALLBACK_URI && events[6] == Event.HANDLING_ACCEPTED
                            && event == Event.SAVED_FEEDBACK;
                case 8:
                    return event == Event.SAVED_TOAST_SHOWN;
                default:
                    return false;
            }
        }

        boolean provesToast(boolean old, long clickAt, long budget) {
            int callback = old ? 1 : 5;
            int shown = callback + 3;
            return clickAt > 0 && events[0] == Event.PICKER_PRESENT && events[shown] != null
                    && clickAt < times[callback] && times[shown] - clickAt <= budget;
        }

        boolean matchesProcess(int observedPid, long observedBirth) {
            return pid == observedPid && birth == observedBirth;
        }

        private String phaseEvidence(boolean old) {
            int callback = old ? 1 : 5;
            return "trace=OBSERVED picker=" + marker(events[0]) + " callback=" + marker(events[callback])
                    + " handling=" + marker(events[callback + 1]) + " feedback=" + marker(events[callback + 2])
                    + " toast=" + marker(events[callback + 3]);
        }

        private static String marker(Event event) {
            return event == null ? "NOT_OBSERVED" : event.name();
        }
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

    private static long processBirth(UiAutomation automation, int pid) {
        return Long.parseLong(shell(automation, "run-as " + APP + " cut -d ' ' -f 22 /proc/" + pid + "/stat", 8192));
    }

    private static SafTask task(UiAutomation automation) {
        return SafTask.parse(taskDump(automation));
    }

    private static String taskDump(UiAutomation automation) {
        return shell(automation, "dumpsys activity -a activities", 524_288);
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
