package org.adaptivedpi.android

import android.app.Activity
import android.app.Application.ActivityLifecycleCallbacks
import android.app.LocaleManager
import android.content.res.Configuration
import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.os.Bundle
import android.os.Handler
import android.os.LocaleList
import android.os.Looper
import android.os.SystemClock
import android.util.Log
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
import androidx.compose.ui.test.ComposeTimeoutException
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.captureToImage
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasAnyDescendant
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isDialog
import androidx.compose.ui.test.isEnabled
import androidx.compose.ui.test.isSelected
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.core.view.WindowCompat
import androidx.lifecycle.Lifecycle
import androidx.test.core.app.ActivityScenario
import androidx.test.platform.app.InstrumentationRegistry
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.adaptivedpi.android.designsystem.AdaptiveDpiTheme
import org.adaptivedpi.android.designsystem.ThemeMode
import org.adaptivedpi.android.designsystem.isDark
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticCode
import org.adaptivedpi.android.vpn.diagnostics.VpnDiagnostics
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
        val arguments = InstrumentationRegistry.getArguments()
        val direction = arguments.getString("hostedAppearanceDirection")
        assumeTrue("Requires a dedicated hosted appearance invocation", direction != null)
        check(direction == "ltr" || direction == "rtl")
        val rtl = direction == "rtl"
        val themeCase = ThemeCase.read(arguments)
        appearanceStep(rtl, AppearanceStep.SETUP, false)
        val app = instrumentation.targetContext.applicationContext as AdaptiveDpiApplication
        val locales = app.getSystemService(LocaleManager::class.java)
        val originalLocales = locales.applicationLocales
        val originalTheme = app.settings.appearance.value.value.mode
        val stored = app.getSharedPreferences(AppSettings.FILE_NAME, Context.MODE_PRIVATE)
        val windowObservation = AppearanceWindowObservation()
        val windowProbe = StartupWindowProbe(windowObservation)

        compose.runOnUiThread {
            locales.applicationLocales = LocaleList.forLanguageTags(if (rtl) "ar" else "en")
            app.registerActivityLifecycleCallbacks(windowProbe)
            windowObservation.open()
        }
        var checkpoint: String? = null
        var failedCheckpoint: String? = null
        var themeChanged = false
        try {
            val initialMode = themeCase?.initialMode ?: ThemeMode.Dark
            when (themeCase?.transition) {
                ThemeTransition.FIRST_LAUNCH -> {
                    check(!stored.contains("theme"))
                    assertEquals(ThemeMode.System, originalTheme)
                }
                ThemeTransition.COLD -> {
                    assertEquals(initialMode.name, stored.getString("theme", null))
                    assertEquals(initialMode, originalTheme)
                }
                else -> {
                    themeChanged = true
                    saveTheme(app, initialMode)
                }
            }
            appearanceStep(rtl, AppearanceStep.SETUP, true)
            checkpoint = "first-window"
            appearanceStep(rtl, AppearanceStep.ACTIVITY_LAUNCH, false)
            ActivityScenario.launch(MainActivity::class.java).use { scenario ->
                appearanceStep(rtl, AppearanceStep.ACTIVITY_LAUNCH, true)
                val initialLight = themeCase?.let { !initialMode.isDark(it.osBefore == SystemTheme.DARK) } ?: false
                val (starting, firstFrame) = assertFirstWindow(windowProbe, rtl, initialLight, themeCase?.osBefore)

                appearanceStep(rtl, AppearanceStep.APP_WINDOW, true)
                appearanceStep(rtl, AppearanceStep.OBSERVATIONS, false)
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
                if (themeCase != null) {
                    checkpoint = "live-bars"
                    verifyThemeCase(themeCase, scenario, app, windowProbe, windowObservation, rtl, settings, starting, firstFrame)
                    checkpoint = null
                    appearanceStep(rtl, AppearanceStep.OBSERVATIONS, true)
                    return
                }
                checkpoint = "live-bars"
                appearanceStep(rtl, AppearanceStep.DARK_LIVE_WAIT, false)
                val displayProbe = if (rtl) null else runCatching {
                    AppearanceDarkDisplayProbe.open(instrumentation, arguments.getString("hostedAppearanceDisplayPermit"))
                }.getOrNull()
                val darkBars = try {
                    awaitLiveNavigationMode(scenario, windowObservation, light = false, displayProbe = displayProbe)
                } finally {
                    if (displayProbe != null) runCatching { displayProbe.finishAndReport() }
                    appearanceStep(rtl, AppearanceStep.DARK_LIVE_WAIT, true)
                }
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
                val lightBars = awaitLiveNavigationMode(scenario, windowObservation, light = true)
                assertEquals(darkBars.mode, lightBars.mode)
                checkpoint = null
                appearanceStep(rtl, AppearanceStep.OBSERVATIONS, true)
                instrumentation.sendStatus(2, Bundle().apply {
                    putString("hostedAppearanceEvidence", "$direction,nav=${darkBars.mode},APP_WINDOW")
                    starting.request?.let { putString("hostedAppearanceBeforeAttachRequest", it) }
                    firstFrame.observation?.let { putString("hostedAppearanceFirstFrameAppWindow", it) }
                    darkBars.observation?.let { putString("hostedAppearanceDarkAppWindow", it) }
                    lightBars.observation?.let { putString("hostedAppearanceLightAppWindow", it) }
                })
            }
        } catch (failure: Throwable) {
            if (failure is AssertionError || failure is Exception || failure is ComposeTimeoutException) {
                failedCheckpoint = checkpoint
            }
            throw failure
        } finally {
            compose.runOnUiThread {
                windowObservation.close()
                windowProbe.close()
                app.unregisterActivityLifecycleCallbacks(windowProbe)
                locales.applicationLocales = originalLocales
            }
            if (themeChanged) saveTheme(app, originalTheme)
            failedCheckpoint?.let {
                instrumentation.sendStatus(2, Bundle().apply {
                    putString("hostedAppearanceFailure", "$direction:$it")
                })
            }
        }
    }

    private fun assertFirstWindow(
        windowProbe: StartupWindowProbe,
        rtl: Boolean,
        light: Boolean,
        expectedSystem: SystemTheme? = null,
    ): Pair<StartWindow, FrameSample> {
        appearanceStep(rtl, AppearanceStep.FIRST_DRAW, false)
        val drawStartedAt = SystemClock.elapsedRealtime()
        val firstDraw = windowProbe.firstDraw.await(10, TimeUnit.SECONDS)
        appearanceStep(rtl, AppearanceStep.FIRST_DRAW, true, firstDraw, SystemClock.elapsedRealtime() - drawStartedAt)
        assertTrue("The application's first draw was not reported", firstDraw)
        val starting = checkNotNull(windowProbe.beforeAttach)
        expectedSystem?.let { assertEquals("Unexpected OS mode before Compose", it, starting.system) }
        assertTrue("The app window was already attached or composed", starting.beforeComposition)
        assertEquals(starting.expectedBackground, starting.background)
        assertEquals(Bars(light, light, navigationContrast = true), starting.bars)
        val firstFrame = checkNotNull(windowProbe.firstFrame)
        if (expectedSystem != null) {
            assertTrue("The observed first frame did not have Compose content", firstFrame.composed)
        }
        assertEquals("Unexpected system glyph polarity in the first app frame", light, firstFrame.bars.lightStatus)
        assertEquals("Unexpected navigation glyph polarity in the first app frame", light, firstFrame.bars.lightNavigation)
        return starting to firstFrame
    }

    private fun verifyThemeCase(
        case: ThemeCase,
        scenario: ActivityScenario<MainActivity>,
        app: AdaptiveDpiApplication,
        windowProbe: StartupWindowProbe,
        observation: AppearanceWindowObservation,
        rtl: Boolean,
        settings: String,
        starting: StartWindow,
        firstFrame: FrameSample,
    ) {
        val stored = app.getSharedPreferences(AppSettings.FILE_NAME, Context.MODE_PRIVATE)
        lateinit var before: MainActivity
        scenario.onActivity { activity ->
            before = activity
            assertEquals(case.osBefore, systemTheme(activity))
            if (case.transition == ThemeTransition.RETURN) windowProbe.trackReturn(activity)
        }
        var observedStarting = starting
        var observedFrame = firstFrame
        val light = !case.mode.isDark(case.osAfter == SystemTheme.DARK)
        val transitionStartNs = SystemClock.elapsedRealtimeNanos()
        appearanceStep(rtl, AppearanceStep.THEME_TRANSITION, false)
        val live = try {
            when (case.transition) {
                ThemeTransition.COLD, ThemeTransition.FIRST_LAUNCH, ThemeTransition.OS_CHANGE, ThemeTransition.RETURN -> Unit
                ThemeTransition.IN_APP -> {
                    val label = before.getString(themeLabel(case.mode))
                    compose.onNode(hasText(settings) and hasClickAction()).performClick()
                    compose.onNode(hasText(label) and hasClickAction()).performScrollTo().performClick()
                    compose.waitUntil(5_000) {
                        stored.getString("theme", null) == case.mode.name && !app.settings.appearance.value.saving
                    }
                    compose.onNode(hasText(label) and isSelected()).assertIsDisplayed()
                }
                ThemeTransition.RECREATE -> {
                    val recreated = StartupWindowProbe(observation)
                    compose.runOnUiThread { app.registerActivityLifecycleCallbacks(recreated) }
                    try {
                        scenario.recreate()
                        scenario.onActivity { activity -> check(activity !== before && activity.taskId == before.taskId) }
                        val (recreatedStart, recreatedFrame) = assertFirstWindow(recreated, rtl, light, case.osAfter)
                        observedStarting = recreatedStart
                        observedFrame = recreatedFrame
                    } finally {
                        compose.runOnUiThread {
                            recreated.close()
                            app.unregisterActivityLifecycleCallbacks(recreated)
                        }
                    }
                }
                ThemeTransition.SURFACES -> openAppearanceSurface(case.surface, scenario, settings)
            }
            awaitLiveNavigationMode(scenario, observation, light) { activity ->
                val expectedDirection = if (rtl) View.LAYOUT_DIRECTION_RTL else View.LAYOUT_DIRECTION_LTR
                val correctDirection = activity.resources.configuration.layoutDirection == expectedDirection &&
                    activity.window.decorView.layoutDirection == expectedDirection
                correctDirection && activity.taskId == before.taskId && systemTheme(activity) == case.osAfter &&
                    (case.transition != ThemeTransition.IN_APP || activity === before) &&
                    (case.transition != ThemeTransition.RETURN || windowProbe.returnedTo(activity, case.osAfter))
            }
        } finally {
            appearanceStep(rtl, AppearanceStep.THEME_TRANSITION, true)
        }
        val transitionEndNs = SystemClock.elapsedRealtimeNanos()
        val dialogObserved = if (case.surface.isDialog) {
            appearanceStep(rtl, AppearanceStep.DIALOG, false)
            try {
                observeAppearanceDialog(case.surface, before, settings)
                true
            } finally {
                appearanceStep(rtl, AppearanceStep.DIALOG, true)
            }
        } else false
        assertEquals(case.navigation.mode, live.mode)
        if (case.transition == ThemeTransition.FIRST_LAUNCH) check(!stored.contains("theme"))
        else assertEquals(case.mode.name, stored.getString("theme", null))
        assertEquals(case.mode, app.settings.appearance.value.value.mode)
        val transitionFrame = when (case.transition) {
            ThemeTransition.COLD, ThemeTransition.FIRST_LAUNCH, ThemeTransition.RECREATE ->
                if (observedFrame.observation != null) "RECORDED" else "UNAVAILABLE"
            else -> "UNAVAILABLE"
        }
        InstrumentationRegistry.getInstrumentation().sendStatus(2, Bundle().apply {
            putString("hostedAppearanceThemeEvidence",
                "direction=${if (rtl) "RTL" else "LTR"} scenario=${case.transition.id} vector=${case.vector} " +
                    "surface=${case.surface.id} theme=${case.mode.name} osBefore=${case.osBefore} " +
                    "osAfter=${case.osAfter} nav=${case.navigation} dialogObserved=$dialogObserved " +
                    "transitionFrame=$transitionFrame transitionStartNs=$transitionStartNs transitionEndNs=$transitionEndNs")
            observedStarting.request?.let { putString("hostedAppearanceBeforeAttachRequest", it) }
            observedFrame.observation?.let { putString("hostedAppearanceFirstFrameAppWindow", it) }
            live.observation?.let {
                putString(if (dialogObserved) "hostedAppearanceParentAppWindow" else "hostedAppearanceThemeAppWindow", it)
            }
        })
    }

    private fun openAppearanceSurface(
        surface: AppearanceSurface,
        scenario: ActivityScenario<MainActivity>,
        settings: String,
    ) {
        fun text(id: Int): String {
            lateinit var label: String
            scenario.onActivity { label = it.getString(id) }
            return label
        }
        fun openTab(label: String) {
            compose.onNode(hasText(label) and hasClickAction()).assertIsDisplayed().performClick()
        }
        when (surface) {
            AppearanceSurface.HOME, AppearanceSurface.CLEAR_LOGS_DIALOG, AppearanceSurface.DIAGNOSTIC_ERROR_DIALOG -> Unit
            AppearanceSurface.DIAGNOSTICS -> {
                openTab(text(R.string.diagnostics))
                compose.onNode(hasText(text(R.string.diagnostics_description))).assertIsDisplayed()
            }
            AppearanceSurface.SETTINGS, AppearanceSurface.DEVELOPER, AppearanceSurface.ABOUT -> {
                openTab(settings)
                if (surface != AppearanceSurface.SETTINGS) {
                    val title = text(if (surface == AppearanceSurface.DEVELOPER) R.string.developer_title else R.string.about_title)
                    compose.onNode(hasClickAction() and hasAnyDescendant(hasText(title)), useUnmergedTree = true)
                        .performScrollTo().assertIsDisplayed().performClick()
                    compose.onNode(hasText(title) and !hasClickAction()).assertIsDisplayed()
                } else {
                    compose.onNode(hasText(text(R.string.theme_system))).performScrollTo().assertIsDisplayed()
                }
            }
        }
    }

    private fun observeAppearanceDialog(surface: AppearanceSurface, activity: MainActivity, settings: String) {
        when (surface) {
            AppearanceSurface.CLEAR_LOGS_DIALOG -> {
                compose.onNode(hasText(settings) and hasClickAction()).performClick()
                val clear = hasText(activity.getString(R.string.logs_clear)) and hasClickAction() and isEnabled()
                compose.onNode(clear and !hasAnyAncestor(isDialog())).performScrollTo().assertIsDisplayed().performClick()
                val dialog = isDialog() and hasAnyDescendant(hasText(activity.getString(R.string.logs_clear_title)))
                compose.onNode(dialog).assertIsDisplayed()
                compose.onNode(hasText(activity.getString(R.string.cancel)) and hasClickAction() and hasAnyAncestor(dialog))
                    .assertIsDisplayed().performClick()
                compose.onNode(dialog).assertDoesNotExist()
            }
            AppearanceSurface.DIAGNOSTIC_ERROR_DIALOG -> {
                val history = VpnDiagnostics.errorHistory.value
                check(history.historyRead == true && history.unreadableRecords == 0L && history.entries.isEmpty()) {
                    "The synthetic dialog requires a fresh diagnostic fixture"
                }
                VpnDiagnostics.record(DiagnosticCode.ShareFailed)
                fun syntheticReport() = VpnDiagnostics.events.value.singleOrNull { it.code == DiagnosticCode.ShareFailed }
                try {
                    compose.waitUntil(5_000) { syntheticReport() != null }
                    val dialog = isDialog() and hasAnyDescendant(hasText(activity.getString(R.string.diagnostic_preview)))
                    compose.onNode(dialog).assertIsDisplayed()
                } finally {
                    syntheticReport()?.let { VpnDiagnostics.acknowledge(it.id) }
                }
            }
            else -> error("Expected an appearance dialog")
        }
    }

    private fun saveTheme(app: AdaptiveDpiApplication, mode: ThemeMode) {
        val save = compose.runOnUiThread { app.settings.saveTheme(mode) }
        runBlocking { withTimeout(5_000) { save.join() } }
        assertEquals(mode, app.settings.appearance.value.value.mode)
        check(!app.settings.appearance.value.saving)
    }

    private fun awaitLiveNavigationMode(
        scenario: ActivityScenario<MainActivity>,
        windowObservation: AppearanceWindowObservation,
        light: Boolean,
        displayProbe: AppearanceDarkDisplayProbe? = null,
        acceptsActivity: ((MainActivity) -> Boolean)? = null,
    ): LiveNavigation {
        val expected = Bars(lightStatus = light, lightNavigation = light, navigationContrast = false)
        var last: LiveBarsObservation? = null
        var navigationMode: Int? = null
        try {
            compose.waitUntil(10_000) {
                if (acceptsActivity != null && scenario.state != Lifecycle.State.RESUMED) return@waitUntil false
                scenario.onActivity { activity ->
                    if (acceptsActivity != null && !acceptsActivity(activity)) return@onActivity
                    val window = activity.window
                    val view = window.decorView
                    val startedNs = SystemClock.elapsedRealtimeNanos()
                    val token = view.windowToken
                    val display = view.display?.displayId
                    val insets = view.rootWindowInsets
                    if (displayProbe != null) runCatching { displayProbe.arm(window, insets, windowObservation) }
                    val requestedStyle = bars(window)
                    val focused = view.hasWindowFocus()
                    val visible = insets?.isVisible(WindowInsets.Type.statusBars() or WindowInsets.Type.navigationBars())
                    val appWindow = runCatching {
                        windowObservation.read(window, view, token, display, startedNs, insets,
                            requestedStyle.lightStatus, requestedStyle.lightNavigation,
                            requestedStyle.navigationContrast, focused, visible)
                    }.getOrNull()
                    val observed = LiveBarsObservation(
                        focused,
                        requestedStyle == expected,
                        insets,
                        runCatching { navigationModeResource(activity) },
                        appWindow,
                    )
                    last = observed
                    if (observed.focused && observed.styleMatches && visible == true) {
                        navigationMode = checkNotNull(observed.mode.getOrThrow()) { "Android did not identify its navigation mode" }
                        check(checkNotNull(navigationMode) in 0..2) { "Android reported an unrecognized navigation mode" }
                    }
                }
                navigationMode != null
            }
        } catch (failure: Throwable) {
            runCatching {
                val statusVisible = last?.insets?.isVisible(WindowInsets.Type.statusBars())
                val navigationVisible = last?.insets?.isVisible(WindowInsets.Type.navigationBars())
                val configuredMode = last?.mode?.fold(
                    onSuccess = { mode ->
                        when (mode) {
                            0 -> "THREE_BUTTON"
                            1 -> "TWO_BUTTON"
                            2 -> "GESTURAL"
                            null -> "MISSING"
                            else -> "UNRECOGNIZED"
                        }
                    },
                    onFailure = { "UNAVAILABLE" },
                ) ?: "UNAVAILABLE"
                failure.addSuppressed(HostedAppearanceBarsEvidence(
                    "check=LIVE_SYSTEM_BARS theme=${if (light) "LIGHT" else "DARK"} expected=true limitMs=10000 " +
                        "focused=${last?.focused ?: "UNAVAILABLE"} styleMatches=${last?.styleMatches ?: "UNAVAILABLE"} " +
                        "insets=${if (last?.insets == null) "ABSENT" else "PRESENT"} " +
                        "statusVisible=${statusVisible ?: "UNAVAILABLE"} " +
                        "navigationVisible=${navigationVisible ?: "UNAVAILABLE"} configuredMode=$configuredMode",
                ))
                val observation = last?.appWindow ?: "UNAVAILABLE"
                failure.addSuppressed(HostedAppearanceAppWindowEvidence(
                    "theme=${if (light) "LIGHT" else "DARK"} $observation",
                ))
            }
            throw failure
        }
        return LiveNavigation(checkNotNull(navigationMode), last?.appWindow)
    }

    private data class LiveNavigation(val mode: Int, val observation: String?)

    private data class LiveBarsObservation(
        val focused: Boolean,
        val styleMatches: Boolean,
        val insets: WindowInsets?,
        val mode: Result<Int?>,
        val appWindow: String?,
    )

    private fun navigationModeResource(activity: MainActivity): Int? {
        val resources = activity.resources
        val modeId = resources.getIdentifier("config_navBarInteractionMode", "integer", "android")
        return if (modeId != 0) resources.getInteger(modeId) else null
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

    private class StartupWindowProbe(private val windowObservation: AppearanceWindowObservation) : ActivityLifecycleCallbacks {
        private var stopObserving: (() -> Unit)? = null
        private var observedActivity: MainActivity? = null
        private var observedDraw = false
        private var returnObservation: FirstAppearanceReturn<MainActivity>? = null
        val firstDraw = CountDownLatch(1)
        var firstFrame: FrameSample? = null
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
                request = runCatching { windowObservation.beforeAttach(window, decor) }.getOrNull(),
                system = systemTheme(activity),
            )
            bitmap.recycle()
            val drawSamples = FirstFrameSamples<FrameSample>()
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
                    val startedNs = SystemClock.elapsedRealtimeNanos()
                    val style = bars(window)
                    val composed = composeView?.hasComposition == true
                    val sample = runCatching {
                        val insets = decor.rootWindowInsets
                        windowObservation.read(window, decor, decor.windowToken, decor.display?.displayId, startedNs,
                            insets, style.lightStatus, style.lightNavigation, style.navigationContrast,
                            decor.hasWindowFocus(), combinedVisible = null, frameVsyncNs = vsync)
                    }.getOrNull()
                    drawSamples.record(vsync, FrameSample(style, composed, sample))
                }
            }
            val confirmDraw = Window.OnFrameMetricsAvailableListener { _, metrics, dropped ->
                if (observedActivity !== activity || firstDraw.count == 0L) return@OnFrameMetricsAvailableListener
                // A later visibility change can also report FIRST_DRAW_FRAME. Only the first
                // delivered metric with no missing predecessor can confirm this window's first frame.
                if (dropped == 0 && metrics.getMetric(FrameMetrics.FIRST_DRAW_FRAME) == 1L) {
                    firstFrame = drawSamples.confirm(metrics.getMetric(FrameMetrics.VSYNC_TIMESTAMP))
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

        fun trackReturn(activity: MainActivity) {
            check(returnObservation == null)
            returnObservation = FirstAppearanceReturn(activity, activity.taskId)
        }

        fun returnedTo(activity: MainActivity, expectedSystem: SystemTheme): Boolean =
            returnObservation?.matches(activity, expectedSystem) == true

        override fun onActivityCreated(activity: Activity, savedInstanceState: Bundle?) = Unit
        override fun onActivityStarted(activity: Activity) = Unit
        override fun onActivityResumed(activity: Activity) {
            if (activity is MainActivity) {
                returnObservation?.resumed(activity, activity.taskId, systemTheme(activity))
            }
        }
        override fun onActivityPaused(activity: Activity) = Unit
        override fun onActivityStopped(activity: Activity) {
            if (activity is MainActivity) returnObservation?.stopped(activity, activity.isChangingConfigurations)
        }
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
        val request: String?,
        val system: SystemTheme?,
    )

    private data class FrameSample(val bars: Bars, val composed: Boolean, val observation: String?)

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

private enum class AppearanceStep {
    SETUP, ACTIVITY_LAUNCH, FIRST_DRAW, APP_WINDOW, OBSERVATIONS, DARK_LIVE_WAIT, THEME_TRANSITION, DIALOG,
}

private fun systemTheme(activity: Activity): SystemTheme? =
    when (activity.resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK) {
        Configuration.UI_MODE_NIGHT_NO -> SystemTheme.LIGHT
        Configuration.UI_MODE_NIGHT_YES -> SystemTheme.DARK
        else -> null
    }

private fun themeLabel(mode: ThemeMode): Int = when (mode) {
    ThemeMode.Light -> R.string.theme_light
    ThemeMode.Dark -> R.string.theme_dark
    ThemeMode.System -> R.string.theme_system
}

private fun appearanceStep(
    rtl: Boolean,
    action: AppearanceStep,
    done: Boolean,
    firstDraw: Boolean? = null,
    elapsedMs: Long? = null,
) {
    val profile = if (rtl) "appearance_rtl" else "appearance_ltr"
    val event = when {
        firstDraw == false -> "failed"
        done -> "done"
        else -> "start"
    }
    val facts = if (firstDraw != null && elapsedMs != null) {
        " expected=true observed=$firstDraw elapsedMs=$elapsedMs limitMs=10000"
    } else ""
    runCatching { Log.i("AdaptiveAndroidStep", "ADPI_ANDROID_STEP_V1 profile=$profile action=${action.name} event=$event$facts") }
}

private class HostedAppearanceBarsEvidence(message: String) : Exception(message, null, false, false)
private class HostedAppearanceAppWindowEvidence(message: String) : Exception(message, null, false, false)
