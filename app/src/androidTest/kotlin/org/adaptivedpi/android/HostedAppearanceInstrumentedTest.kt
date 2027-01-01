package org.adaptivedpi.android

import android.app.Activity
import android.app.Application.ActivityLifecycleCallbacks
import android.app.LocaleManager
import android.content.res.Configuration
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.os.Bundle
import android.os.Handler
import android.os.LocaleList
import android.os.Looper
import android.view.Choreographer
import android.view.FrameMetrics
import android.view.View
import android.view.ViewGroup
import android.view.ViewTreeObserver
import android.view.Window
import android.view.WindowInsets
import androidx.compose.ui.graphics.asAndroidBitmap
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.platform.ComposeView
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.captureToImage
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasAnyDescendant
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.core.view.WindowCompat
import androidx.test.core.app.ActivityScenario
import androidx.test.platform.app.InstrumentationRegistry
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.adaptivedpi.android.designsystem.AdaptiveDpiTheme
import org.adaptivedpi.android.designsystem.ThemeMode
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

class HostedAppearanceInstrumentedTest {
    @get:Rule val compose = createEmptyComposeRule()

    @Test
    fun observesStartupBarsAndNavigationDirection() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val direction = InstrumentationRegistry.getArguments().getString("hostedAppearanceDirection")
        assumeTrue("Requires a dedicated hosted appearance invocation", direction != null)
        check(direction == "ltr" || direction == "rtl")
        val rtl = direction == "rtl"
        val app = instrumentation.targetContext.applicationContext as AdaptiveDpiApplication
        val locales = app.getSystemService(LocaleManager::class.java)
        val originalLocales = locales.applicationLocales
        val originalTheme = app.settings.appearance.value.value.mode
        val windowProbe = StartupWindowProbe()

        compose.runOnUiThread {
            locales.applicationLocales = LocaleList.forLanguageTags(if (rtl) "ar" else "en")
            app.registerActivityLifecycleCallbacks(windowProbe)
        }
        var checkpoint: String? = null
        var failedCheckpoint: String? = null
        try {
            saveTheme(app, ThemeMode.Dark)
            checkpoint = "first-window"
            ActivityScenario.launch(MainActivity::class.java).use { scenario ->
                assertTrue("The application's first draw was not reported", windowProbe.firstDraw.await(10, TimeUnit.SECONDS))
                val starting = checkNotNull(windowProbe.beforeAttach)
                assertTrue("The app window was already attached or composed", starting.beforeComposition)
                assertEquals(starting.expectedBackground, starting.background)
                assertEquals(Bars(lightStatus = false, lightNavigation = false, navigationContrast = true), starting.bars)
                val firstBars = checkNotNull(windowProbe.firstFrameBars)
                assertTrue("The first app frame did not request light system glyphs", !firstBars.lightStatus && !firstBars.lightNavigation)

                checkpoint = "direction"
                var settings = ""
                var about = ""
                scenario.onActivity { activity ->
                    val expected = if (rtl) View.LAYOUT_DIRECTION_RTL else View.LAYOUT_DIRECTION_LTR
                    assertEquals(expected, activity.resources.configuration.layoutDirection)
                    assertEquals(expected, activity.window.decorView.layoutDirection)
                    settings = activity.getString(R.string.settings)
                    about = activity.getString(R.string.about_title)
                }
                compose.onNode(hasText(settings) and hasClickAction()).assertIsDisplayed()
                checkpoint = "live-bars"
                assertLiveBars(scenario, light = false)
                val navigationMode = visibleNavigationMode(scenario)
                checkpoint = "direction"
                compose.onNode(hasText(settings) and hasClickAction()).performClick()

                val aboutRow = hasClickAction() and hasAnyDescendant(hasText(about))
                val row = compose.onNode(aboutRow, useUnmergedTree = true)
                row.performScrollTo().assertIsDisplayed()
                val icon = compose.onNode(
                    hasTestTag("list-row-navigation-chevron") and hasAnyAncestor(aboutRow),
                    useUnmergedTree = true,
                ).assertIsDisplayed()
                val labelX = compose.onNode(hasText(about), useUnmergedTree = true).fetchSemanticsNode().boundsInRoot.center.x
                val iconX = icon.fetchSemanticsNode().boundsInRoot.center.x
                assertTrue("The chevron is not at the trailing edge", if (rtl) iconX < labelX else iconX > labelX)
                assertChevronPoints(icon.captureToImage().asAndroidBitmap(), rtl)

                checkpoint = "live-bars"
                saveTheme(app, ThemeMode.Light)
                assertLiveBars(scenario, light = true)
                assertEquals(navigationMode, visibleNavigationMode(scenario))
                checkpoint = null
                instrumentation.sendStatus(2, Bundle().apply {
                    putString("hostedAppearanceEvidence", "$direction,nav=$navigationMode,APP_WINDOW")
                })
            }
        } catch (failure: Throwable) {
            if (failure is AssertionError || failure is Exception) failedCheckpoint = checkpoint
            throw failure
        } finally {
            compose.runOnUiThread {
                windowProbe.close()
                app.unregisterActivityLifecycleCallbacks(windowProbe)
                locales.applicationLocales = originalLocales
            }
            saveTheme(app, originalTheme)
            failedCheckpoint?.let {
                instrumentation.sendStatus(2, Bundle().apply {
                    putString("hostedAppearanceFailure", "$direction:$it")
                })
            }
        }
    }

    private fun saveTheme(app: AdaptiveDpiApplication, mode: ThemeMode) {
        val save = compose.runOnUiThread { app.settings.saveTheme(mode) }
        runBlocking { withTimeout(5_000) { save.join() } }
        assertEquals(mode, app.settings.appearance.value.value.mode)
        check(!app.settings.appearance.value.saving)
    }

    private fun assertLiveBars(scenario: ActivityScenario<MainActivity>, light: Boolean) {
        compose.waitUntil(10_000) {
            var matching = false
            scenario.onActivity { activity ->
                val expected = Bars(lightStatus = light, lightNavigation = light, navigationContrast = false)
                matching = activity.window.decorView.hasWindowFocus() && bars(activity.window) == expected
            }
            matching
        }
    }



    private fun visibleNavigationMode(scenario: ActivityScenario<MainActivity>): Int {
        var navigationMode = -1
        scenario.onActivity { activity ->
            val insets = checkNotNull(activity.window.decorView.rootWindowInsets)
            assertTrue("Android did not report both system bars as visible",
                insets.isVisible(WindowInsets.Type.statusBars() or WindowInsets.Type.navigationBars()))
            val resources = activity.resources
            val modeId = resources.getIdentifier("config_navBarInteractionMode", "integer", "android")
            check(modeId != 0) { "Android did not identify its navigation mode" }
            navigationMode = resources.getInteger(modeId)
            check(navigationMode in 0..2) { "Android reported an unrecognized navigation mode" }
        }
        return navigationMode
    }

    private fun assertChevronPoints(bitmap: Bitmap, rtl: Boolean) {
        val background = bitmap.getPixel(0, 0)
        val ink = buildList {
            for (y in 0 until bitmap.height) {
                for (x in 0 until bitmap.width) {
                    val pixel = bitmap.getPixel(x, y)
                    val contrast = maxOf(
                        kotlin.math.abs(Color.red(pixel) - Color.red(background)),
                        kotlin.math.abs(Color.green(pixel) - Color.green(background)),
                        kotlin.math.abs(Color.blue(pixel) - Color.blue(background)),
                    )
                    if (contrast >= 48) add(x to y)
                }
            }
        }
        check(ink.size >= 12) { "Chevron pixels were not captured" }
        val top = ink.minOf { it.second }
        val bottom = ink.maxOf { it.second }
        val span = bottom - top
        check(span >= 5) { "Chevron height is too small to resolve its direction" }
        val center = ink.filter { kotlin.math.abs(2 * it.second - top - bottom) <= span / 3 }
        val ends = ink.filter { it.second <= top + span / 5 || it.second >= bottom - span / 5 }
        val shift = center.map { it.first }.average() - ends.map { it.first }.average()
        val minimum = bitmap.width * 0.06
        assertTrue("Rendered chevron does not point toward the trailing edge", if (rtl) shift < -minimum else shift > minimum)
    }

    private class StartupWindowProbe : ActivityLifecycleCallbacks {
        private var stopObserving: (() -> Unit)? = null
        private var observedActivity: MainActivity? = null
        private var observedDraw = false
        val firstDraw = CountDownLatch(1)
        var firstFrameBars: Bars? = null
            private set
        var beforeAttach: StartWindow? = null
            private set

        override fun onActivityPostCreated(activity: Activity, savedInstanceState: Bundle?) {
            if (activity !is MainActivity || observedActivity != null || firstDraw.count == 0L) return
            observedActivity = activity
            observedDraw = false
            val window = activity.window
            val decor = window.decorView
            val appearance = (activity.application as AdaptiveDpiApplication).settings.appearance.value.value
            val systemDark = activity.resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK ==
                Configuration.UI_MODE_NIGHT_YES
            val bitmap = Bitmap.createBitmap(3, 3, Bitmap.Config.ARGB_8888)
            val background = decor.background?.constantState?.newDrawable()
            background?.setBounds(0, 0, bitmap.width, bitmap.height)
            background?.draw(Canvas(bitmap))
            val content = decor.findViewById<ViewGroup>(android.R.id.content)
            val composeView = content.getChildAt(0) as? ComposeView
            beforeAttach = StartWindow(
                beforeComposition = !decor.isAttachedToWindow && composeView?.hasComposition == false,
                background = bitmap.getPixel(1, 1),
                expectedBackground = AdaptiveDpiTheme.windowBackground(appearance, systemDark).toArgb(),
                bars = bars(window),
            )
            bitmap.recycle()
            val drawSamples = FirstFrameSamples<Bars>()
            val choreographer = Choreographer.getInstance()
            var vsync = 0L
            val frameClock = object : Choreographer.FrameCallback {
                override fun doFrame(frameTimeNanos: Long) {
                    vsync = frameTimeNanos
                    choreographer.postFrameCallback(this)
                }
            }
            // Choreographer's animation callback precedes ViewRoot's draw traversal on this Looper.
            val sampleDraw = ViewTreeObserver.OnDrawListener {
                if (observedActivity === activity) {
                    observedDraw = true
                    drawSamples.record(vsync, bars(window))
                }
            }
            val confirmDraw = Window.OnFrameMetricsAvailableListener { _, metrics, dropped ->
                if (observedActivity !== activity || firstDraw.count == 0L) return@OnFrameMetricsAvailableListener
                // A later visibility change can also report FIRST_DRAW_FRAME. Only the first
                // delivered metric with no missing predecessor can confirm this window's first frame.
                if (dropped == 0 && metrics.getMetric(FrameMetrics.FIRST_DRAW_FRAME) == 1L) {
                    firstFrameBars = drawSamples.confirm(metrics.getMetric(FrameMetrics.VSYNC_TIMESTAMP))
                }
                close()
                firstDraw.countDown()
            }
            stopObserving = {
                choreographer.removeFrameCallback(frameClock)
                decor.viewTreeObserver.takeIf { it.isAlive }?.removeOnDrawListener(sampleDraw)
                window.removeOnFrameMetricsAvailableListener(confirmDraw)
            }
            choreographer.postFrameCallback(frameClock)
            decor.viewTreeObserver.addOnDrawListener(sampleDraw)
            window.addOnFrameMetricsAvailableListener(confirmDraw, Handler(Looper.getMainLooper()))
        }

        fun close() {
            stopObserving?.invoke()
            stopObserving = null
        }

        override fun onActivityCreated(activity: Activity, savedInstanceState: Bundle?) = Unit
        override fun onActivityStarted(activity: Activity) = Unit
        override fun onActivityResumed(activity: Activity) = Unit
        override fun onActivityPaused(activity: Activity) = Unit
        override fun onActivityStopped(activity: Activity) = Unit
        override fun onActivitySaveInstanceState(activity: Activity, outState: Bundle) = Unit
        override fun onActivityDestroyed(activity: Activity) {
            // A recreated Activity can be the first window actually drawn. Once the original
            // window had an OnDraw, preserve its evidence and never substitute a later window.
            if (observedActivity === activity && !observedDraw && firstDraw.count != 0L) {
                observedActivity = null
                beforeAttach = null
                close()
            }
        }
    }

    private data class StartWindow(
        val beforeComposition: Boolean,
        val background: Int,
        val expectedBackground: Int,
        val bars: Bars,
    )

    private data class Bars(val lightStatus: Boolean, val lightNavigation: Boolean, val navigationContrast: Boolean)

    companion object {
        private fun bars(window: Window): Bars {
            val controller = WindowCompat.getInsetsController(window, window.decorView)
            return Bars(
                controller.isAppearanceLightStatusBars,
                controller.isAppearanceLightNavigationBars,
                window.isNavigationBarContrastEnforced,
            )
        }
    }
}

private class FirstFrameSamples<T> {
    private val byVsync = mutableMapOf<Long, T>()

    fun record(vsync: Long, value: T) {
        if (vsync > 0 && byVsync.size < 16) byVsync.putIfAbsent(vsync, value)
    }

    fun confirm(vsync: Long): T? = byVsync[vsync]
}
