package org.adaptivedpi.android

import android.os.IBinder
import android.os.SystemClock
import android.view.View
import android.view.Window

internal fun applyAppearanceWindowBars(window: Window, dark: Boolean, enforceNavigationContrast: Boolean, update: () -> Unit) =
    AppearanceWindowProbe.apply(window, dark, enforceNavigationContrast, update)

internal object AppearanceWindowProbe {
    data class Request(
        val window: Window,
        val decor: View?,
        val token: IBinder?,
        val dark: Boolean,
        val enforceNavigationContrast: Boolean,
        val startedNs: Long,
        val finishedNs: Long,
    )

    // Both the instrumented reader and the existing app calls use the main thread.
    private var observer: ((Request) -> Unit)? = null

    fun observe(observer: (Request) -> Unit): AutoCloseable {
        check(this.observer == null)
        this.observer = observer
        return AutoCloseable {
            if (this.observer === observer) this.observer = null
        }
    }

    fun apply(window: Window, dark: Boolean, enforceNavigationContrast: Boolean, update: () -> Unit) {
        val receive = observer
        if (receive == null) {
            update()
            return
        }
        val startedNs = SystemClock.elapsedRealtimeNanos()
        update()
        val finishedNs = SystemClock.elapsedRealtimeNanos()
        runCatching {
            val decor = window.peekDecorView()
            receive(Request(window, decor, decor?.windowToken, dark, enforceNavigationContrast, startedNs, finishedNs))
        }
    }
}
