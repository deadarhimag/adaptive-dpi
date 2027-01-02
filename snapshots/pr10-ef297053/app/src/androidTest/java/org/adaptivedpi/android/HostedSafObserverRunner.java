package org.adaptivedpi.android;

import android.app.Application;
import android.content.Context;
import android.util.Log;
import androidx.test.runner.AndroidJUnitRunner;

/** Runs under the test package UID so the app process can actually die. */
public final class HostedSafObserverRunner extends AndroidJUnitRunner {
    enum Step {
        OBSERVER_NEW_APPLICATION, OBSERVER_METHOD, TARGET_LAUNCH, DIAGNOSTICS_CLICK,
        PICKER_REQUEST, PICKER_PREPARE, PICKER_TASK_PIN, TARGET_KILL, PICKER_RETAINED, OLD_RESULT, NEW_SAVE
    }

    @Override
    public Application newApplication(ClassLoader loader, String className, Context context)
            throws InstantiationException, IllegalAccessException, ClassNotFoundException {
        checkpoint(Step.OBSERVER_NEW_APPLICATION, false);
        Application application = super.newApplication(loader, className, context);
        checkpoint(Step.OBSERVER_NEW_APPLICATION, true);
        return application;
    }

    static void checkpoint(Step step, boolean done) {
        try {
            Log.i("AdaptiveAndroidStep", "ADPI_ANDROID_STEP_V1 profile=saf action=" + step.name()
                    + " event=" + (done ? "done" : "start"));
        } catch (RuntimeException ignored) {
            // Diagnostics must not change the instrumentation outcome.
        }
    }
}
