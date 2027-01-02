package org.adaptivedpi.android

import android.os.IBinder
import android.view.View
import android.view.Window
import android.view.WindowInsets

/** Entry from the existing StartupWindowProbe OnDraw listener when an operator scope is armed. */
internal fun HostedAppearanceDisplaySample.sampleAppearanceDraw(
    window: Window,
    decor: View,
    windowToken: IBinder?,
    raw: WindowInsets?,
    startedNs: Long,
    vsyncNs: Long,
    request: AppearanceWindowProbe.Request?,
) {
    val applied = request?.let {
        HostedAppearanceDisplaySample.AppliedRequest(
            it.window, it.decor, it.token, it.startedNs, it.finishedNs,
            it.dark, it.enforceNavigationContrast,
        )
    }
    sampleDraw(window, decor, windowToken, raw, startedNs, vsyncNs, applied)
}
