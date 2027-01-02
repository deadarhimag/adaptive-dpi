package org.adaptivedpi.android

import android.content.res.Configuration
import android.graphics.Insets
import android.os.IBinder
import android.os.SystemClock
import android.view.View
import android.view.Window
import android.view.WindowInsets

internal class AppearanceWindowObservation : AutoCloseable {
    private var request: AppearanceWindowProbe.Request? = null
    private var registration: AutoCloseable? = null
    private var boundWindow: Window? = null
    private var boundDecor: View? = null
    private var boundToken: IBinder? = null
    private var generation = 0

    fun open() {
        check(registration == null)
        registration = AppearanceWindowProbe.observe { request = it }
    }

    override fun close() {
        registration?.close()
        registration = null
        request = null
        boundWindow = null
        boundDecor = null
        boundToken = null
    }

    fun beforeAttach(window: Window, decor: View): String? {
        val applied = request?.takeIf {
            it.window === window && it.decor === decor && it.token == null &&
                !decor.isAttachedToWindow && it.finishedNs <= SystemClock.elapsedRealtimeNanos()
        } ?: return null
        return "requestStartNs=${applied.startedNs} requestEndNs=${applied.finishedNs} " +
            "requestDark=${applied.dark} requestContrast=${applied.enforceNavigationContrast}"
    }

    fun appliedRequest(window: Window, decor: View, token: IBinder?, startedNs: Long): AppearanceWindowProbe.Request? {
        if (token == null || !decor.isAttachedToWindow || token != decor.windowToken ||
            window.peekDecorView() !== decor
        ) return null
        return request?.takeIf {
            it.window === window && it.decor === decor && it.token == token &&
                validRequestInterval(it.startedNs, it.finishedNs, startedNs)
        }
    }

    // Called alongside the existing live predicate, using its same View and Insets read.
    fun read(
        window: Window,
        decor: View,
        token: IBinder?,
        display: Int?,
        startedNs: Long,
        insets: WindowInsets?,
        lightStatus: Boolean,
        lightNavigation: Boolean,
        navigationContrast: Boolean,
        focused: Boolean,
        combinedVisible: Boolean?,
        frameVsyncNs: Long? = null,
    ): String? {
        val statusType = WindowInsets.Type.statusBars()
        val navigationType = WindowInsets.Type.navigationBars()
        val status = observeBar(insets, statusType)
        val navigation = observeBar(insets, navigationType)
        val direction = when (decor.layoutDirection) {
            View.LAYOUT_DIRECTION_LTR -> "LTR"
            View.LAYOUT_DIRECTION_RTL -> "RTL"
            else -> "UNKNOWN"
        }
        val system = when (decor.resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK) {
            Configuration.UI_MODE_NIGHT_YES -> "DARK"
            Configuration.UI_MODE_NIGHT_NO -> "LIGHT"
            else -> "UNKNOWN"
        }
        val stable = token != null && display != null && decor.isAttachedToWindow &&
            token == decor.windowToken && window.peekDecorView() === decor && display == decor.display?.displayId
        val finishedNs = SystemClock.elapsedRealtimeNanos()
        if (!stable || finishedNs < startedNs) return null
        if (boundWindow !== window || boundDecor !== decor || boundToken != token) {
            boundWindow = window
            boundDecor = decor
            boundToken = token
            generation++
        }
        val applied = appliedRequest(window, decor, token, startedNs)
        return "generation=$generation display=$display direction=$direction system=$system " +
            "sampleStartNs=$startedNs sampleEndNs=$finishedNs focused=$focused " +
            "frameVsyncNs=${frameVsyncNs?.takeIf { it > 0 } ?: "UNKNOWN"} " +
            "requestStartNs=${applied?.startedNs ?: "UNKNOWN"} requestEndNs=${applied?.finishedNs ?: "UNKNOWN"} " +
            "requestDark=${applied?.dark ?: "UNKNOWN"} requestContrast=${applied?.enforceNavigationContrast ?: "UNKNOWN"} " +
            "visibilityRequest=${if (applied == null) "UNKNOWN" else "UNCHANGED"} " +
            "lightStatus=$lightStatus lightNavigation=$lightNavigation " +
            "navigationContrast=$navigationContrast testCombinedVisible=${combinedVisible ?: "UNKNOWN"} " +
            "statusVisible=${status.visible} statusInsets=${status.current} statusIgnoringVisibility=${status.ignoring} " +
            "navigationVisible=${navigation.visible} navigationInsets=${navigation.current} " +
            "navigationIgnoringVisibility=${navigation.ignoring}"
    }
}

private fun validRequestInterval(started: Long, finished: Long, sampled: Long): Boolean =
    started > 0 && started <= finished && finished <= sampled

private data class BarObservation(val visible: String, val current: InsetsGeometry, val ignoring: InsetsGeometry)

private fun observeBar(insets: WindowInsets?, type: Int): BarObservation {
    if (insets == null) return BarObservation("UNKNOWN", InsetsGeometry.UNKNOWN, InsetsGeometry.UNKNOWN)
    return BarObservation(
        if (insets.isVisible(type)) "VISIBLE" else "HIDDEN",
        geometry(insets.getInsets(type)),
        geometry(insets.getInsetsIgnoringVisibility(type)),
    )
}

private fun geometry(insets: Insets) = insetsGeometry(insets.left, insets.top, insets.right, insets.bottom)

internal enum class InsetsGeometry { EMPTY, LEFT, TOP, RIGHT, BOTTOM, MULTIPLE_EDGES, UNKNOWN }

internal fun insetsGeometry(left: Int, top: Int, right: Int, bottom: Int): InsetsGeometry {
    if (minOf(left, top, right, bottom) < 0) return InsetsGeometry.UNKNOWN
    return when ((if (left > 0) 1 else 0) or (if (top > 0) 2 else 0) or
        (if (right > 0) 4 else 0) or (if (bottom > 0) 8 else 0)) {
        0 -> InsetsGeometry.EMPTY
        1 -> InsetsGeometry.LEFT
        2 -> InsetsGeometry.TOP
        4 -> InsetsGeometry.RIGHT
        8 -> InsetsGeometry.BOTTOM
        else -> InsetsGeometry.MULTIPLE_EDGES
    }
}
