package org.adaptivedpi.android;

import java.util.ArrayList;
import java.util.List;
import java.util.Objects;
import java.util.regex.MatchResult;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

final class SafTask {
    private static final String APP = "org.adaptivedpi.android";
    private static final Pattern HEADER = Pattern.compile("(?m)^[ \\t]*\\*[ \\t]*Hist\\b[^\\r\\n]*");
    private static final Pattern HISTORY = Pattern.compile(
            "[ \\t]*\\*[ \\t]+Hist[ \\t]+#\\d+:[ \\t]+ActivityRecord\\{([a-f0-9]+) u(\\d+) "
                    + "([^/\\s{}]+)/([^\\s{}]+) t([1-9]\\d*)\\}(?:[ \\t]+[^\\r\\n]*)?");
    private static final Pattern STATE = Pattern.compile("\\b(?:mState|state)[ \\t]*=");
    private static final Pattern STATE_VALUE = Pattern.compile("(?:mState|state)=([A-Z_]+)(?=\\s|$)");
    private static final Pattern SAVED = Pattern.compile("\\b(?:mHaveState|haveState)[ \\t]*=");
    private static final Pattern SAVED_VALUE = Pattern.compile("(?:mHaveState|haveState)=(true|false)(?=\\s|$)");
    private static final Pattern RESULT = Pattern.compile("\\bresultTo[ \\t]*=");
    private static final Pattern RESULT_VALUE = Pattern.compile(
            "resultTo=ActivityRecord\\{([a-f0-9]+) u0 org\\.adaptivedpi\\.android/"
                    + "(?:org\\.adaptivedpi\\.android)?\\.MainActivity t([1-9]\\d*)\\}(?=\\s|$)");
    private static final Pattern PICKER_INTENT = Pattern.compile(
            "(?m)^[ \\t]*(?:intent[ \\t]*=|Intent[ \\t]+\\{)[^\\r\\n]*");
    private static final Pattern CREATE_DOCUMENT = Pattern.compile(
            "[ \\t]*(?:intent=\\{|Intent \\{ )act=android\\.intent\\.action\\.CREATE_DOCUMENT "
                    + "[^{}\\r\\n]*\\}[ \\t]*");

    private enum ParseStage {
        HISTORY_HEADER, APP_MISSING, APP_DUPLICATE, APP_IDENTITY, APP_STATE, APP_SAVED_STATE,
        PICKER_DUPLICATE, PICKER_IDENTITY, PICKER_ACTION, PICKER_STATE, PICKER_RESULT_TO
    }

    static final class Observation {
        final SafTask task;
        private final ParseStage parseStage;

        private Observation(SafTask task, ParseStage parseStage) {
            this.task = task;
            this.parseStage = parseStage;
        }

        String openPickerEvidence() {
            return task == null ? "snapshot=UNPARSED parseStage=" + parseStage.name()
                    : task.openPickerEvidence();
        }
    }

    private final String task;
    private final String app;
    private final String state;
    private final boolean saved;
    private final String picker;
    private final boolean pickerResumed;
    private final boolean pickerReturnsToApp;

    private SafTask(String task, String app, String state, boolean saved,
                    String picker, boolean pickerResumed, boolean pickerReturnsToApp) {
        this.task = task;
        this.app = app;
        this.state = state;
        this.saved = saved;
        this.picker = picker;
        this.pickerResumed = pickerResumed;
        this.pickerReturnsToApp = pickerReturnsToApp;
    }

    boolean hasOpenPicker() {
        return "STOPPED".equals(state) && keepsOpenPicker();
    }

    String openPickerEvidence() {
        return "snapshot=PARSED appStopped=" + "STOPPED".equals(state) + " appSaved=" + saved
                + " pickerPresent=" + (picker != null) + " pickerResumed=" + pickerResumed
                + " returnsToApp=" + pickerReturnsToApp;
    }

    boolean keepsOpenPicker() {
        return ("STOPPED".equals(state) || "DESTROYED".equals(state)) && saved
                && picker != null && pickerResumed && pickerReturnsToApp;
    }

    boolean samePicker(SafTask original) {
        return sameTask(original) && Objects.equals(picker, original.picker);
    }

    boolean resumedWithoutPicker(SafTask original) {
        return sameTask(original) && "RESUMED".equals(state) && picker == null;
    }

    private boolean sameTask(SafTask original) {
        return task.equals(original.task) && app.equals(original.app);
    }

    static SafTask parse(String dump) {
        return observe(dump).task;
    }

    static Observation observe(String dump) {
        Matcher header = HEADER.matcher(dump);
        List<MatchResult> headers = new ArrayList<>();
        MatchResult application = null;
        MatchResult document = null;
        int appIndex = -1;
        int pickerIndex = -1;
        while (header.find()) {
            Matcher record = HISTORY.matcher(header.group());
            // A partial history cannot establish an absent app or picker.
            if (!record.matches()) {
                return rejected(ParseStage.HISTORY_HEADER);
            }
            String pkg = record.group(3);
            if (APP.equals(pkg)) {
                if (application != null) {
                    return rejected(ParseStage.APP_DUPLICATE);
                }
                application = record.toMatchResult();
                appIndex = headers.size();
            } else if ("com.android.documentsui".equals(pkg) || "com.google.android.documentsui".equals(pkg)) {
                if (document != null) {
                    return rejected(ParseStage.PICKER_DUPLICATE);
                }
                document = record.toMatchResult();
                pickerIndex = headers.size();
            }
            headers.add(header.toMatchResult());
        }
        if (application == null) {
            return rejected(ParseStage.APP_MISSING);
        }
        if (!"0".equals(application.group(2))) {
            return rejected(ParseStage.APP_IDENTITY);
        }
        String activity = application.group(4);
        if (!".MainActivity".equals(activity) && !(APP + ".MainActivity").equals(activity)) {
            return rejected(ParseStage.APP_IDENTITY);
        }
        String task = application.group(5);
        String appId = application.group(1);
        String appBody = body(dump, headers, appIndex);
        MatchResult appState = field(appBody, STATE, STATE_VALUE);
        if (appState == null) {
            return rejected(ParseStage.APP_STATE);
        }
        boolean saved = false;
        if (SAVED.matcher(appBody).find()) {
            MatchResult value = field(appBody, SAVED, SAVED_VALUE);
            if (value == null) {
                return rejected(ParseStage.APP_SAVED_STATE);
            }
            saved = "true".equals(value.group(1));
        }

        if (document == null) {
            return new Observation(new SafTask(task, appId, appState.group(1), saved, null, false, false), null);
        }
        if (!"0".equals(document.group(2)) || !task.equals(document.group(5))) {
            return rejected(ParseStage.PICKER_IDENTITY);
        }
        String pickerBody = body(dump, headers, pickerIndex);
        MatchResult pickerState = field(pickerBody, STATE, STATE_VALUE);
        MatchResult target = field(pickerBody, RESULT, RESULT_VALUE);
        Matcher intent = PICKER_INTENT.matcher(pickerBody);
        if (!intent.find() || !CREATE_DOCUMENT.matcher(intent.group()).matches() || intent.find()) {
            return rejected(ParseStage.PICKER_ACTION);
        }
        if (pickerState == null) {
            return rejected(ParseStage.PICKER_STATE);
        }
        if (target == null) {
            return rejected(ParseStage.PICKER_RESULT_TO);
        }
        SafTask parsed = new SafTask(task, appId, appState.group(1), saved, document.group(1),
                "RESUMED".equals(pickerState.group(1)), appId.equals(target.group(1)) && task.equals(target.group(2)));
        return new Observation(parsed, null);
    }

    private static Observation rejected(ParseStage stage) {
        return new Observation(null, stage);
    }

    private static String body(String dump, List<MatchResult> headers, int index) {
        int end = index + 1 < headers.size() ? headers.get(index + 1).start() : dump.length();
        return dump.substring(headers.get(index).end(), end);
    }

    private static MatchResult field(String body, Pattern key, Pattern value) {
        Matcher fields = key.matcher(body);
        if (!fields.find()) {
            return null;
        }
        int start = fields.start();
        Matcher matcher = value.matcher(body).region(start, body.length());
        return !fields.find() && matcher.lookingAt() ? matcher.toMatchResult() : null;
    }
}
