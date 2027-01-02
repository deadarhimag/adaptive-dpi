package org.adaptivedpi.android

import android.app.Instrumentation
import android.app.UiAutomation
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.view.Choreographer
import android.view.View
import android.view.ViewTreeObserver
import android.view.Window
import android.view.WindowInsets
import java.security.MessageDigest
import org.adaptivedpi.android.AppearanceDisplayStage.Reason

/** Present only for an invocation admitted by the separate operator route. */
internal class AppearanceDarkDisplayProbe private constructor(
    private val instrumentation: Instrumentation,
    private val automation: UiAutomation?,
    private val permit: AppearanceDisplayPermit?,
    private val nonceSha256: String,
    private val phaseStartNs: Long,
    private val stage: AppearanceDisplayStage,
) {
    private var scheduled = false
    private var sample: HostedAppearanceDisplaySample? = null
    private var removeDraw: (() -> Unit)? = null

    /** Called on main from the first eligible sample of the existing DARK wait. */
    fun arm(window: Window, insets: WindowInsets?, observation: AppearanceWindowObservation) {
        val permit = permit ?: return
        val automation = automation ?: return
        if (scheduled) return
        val decor = window.peekDecorView() ?: return
        val token = decor.windowToken ?: return
        val now = SystemClock.elapsedRealtimeNanos()
        if (phaseStartNs <= 0 || now < phaseStartNs || now >= permit.expiresElapsedNs || !decor.hasWindowFocus() ||
            observation.appliedRequest(window, decor, token, now)?.dark != true || !markerFits(permit, window, insets)
        ) return
        scheduled = true
        stage.note(Reason.ARM_NO_FRAME_CALLBACK, now)
        val deadline = minOf(permit.expiresElapsedNs, now + DISPLAY_PROBE_LIMIT_NS)
        val observer = decor.viewTreeObserver
        val choreographer = Choreographer.getInstance()
        val main = Handler.createAsync(Looper.getMainLooper())
        var frameVsyncNs = 0L
        val clearFrame = Runnable { frameVsyncNs = 0L }
        val frame = object : Choreographer.FrameCallback {
            override fun doFrame(vsync: Long) {
                frameVsyncNs = 0
                try {
                    prepareTraversal(vsync)
                } catch (_: RuntimeException) {
                    val armed = sample
                    if (armed == null) {
                        stage.note(Reason.ARM_REJECTED, SystemClock.elapsedRealtimeNanos())
                    } else {
                        armed.abandonDraw()
                    }
                }
            }

            private fun prepareTraversal(vsync: Long) {
                val frameStart = SystemClock.elapsedRealtimeNanos()
                if (frameStart >= deadline) return
                val existing = sample
                val probe = if (existing != null) existing else {
                    if (window.peekDecorView() !== decor || decor.windowToken !== token || !observer.isAlive) {
                        stage.note(Reason.ARM_NO_ELIGIBLE_WINDOW, frameStart)
                        return
                    }
                    if (vsync <= 0 || !decor.hasWindowFocus() ||
                        observation.appliedRequest(window, decor, token, frameStart)?.dark != true ||
                        !markerFits(permit, window, decor.rootWindowInsets)
                    ) {
                        stage.note(Reason.ARM_NO_ELIGIBLE_WINDOW, frameStart)
                        choreographer.postFrameCallback(this)
                        return
                    }
                    // This is the single arm and runs before this frame's traversal.
                    val scope = HostedAppearanceDisplaySample.Scope(
                        permit.width, permit.height, permit.rotation, permit.markerX, permit.markerY,
                        deadline, null, null,
                    )
                    val armed = runCatching { HostedAppearanceDisplaySample.arm(window, automation, scope, stage) }.getOrNull()
                    if (armed == null) {
                        stage.note(Reason.ARM_REJECTED, SystemClock.elapsedRealtimeNanos())
                        return
                    }
                    sample = armed
                    stage.note(Reason.DRAW_NO_ELIGIBLE_DRAW, SystemClock.elapsedRealtimeNanos())
                    armed
                }
                if (!probe.prepareFrame()) return
                main.removeCallbacks(clearFrame)
                // Reset after this Choreographer message, including its traversal.
                frameVsyncNs = if (main.post(clearFrame)) vsync else 0
                choreographer.postFrameCallback(this)
            }
        }
        val onDraw = ViewTreeObserver.OnDrawListener {
            val probe = sample ?: return@OnDrawListener
            val vsync = frameVsyncNs
            if (vsync <= 0) return@OnDrawListener
            try {
                val startedNs = SystemClock.elapsedRealtimeNanos()
                val drawnToken = decor.windowToken ?: return@OnDrawListener
                val drawnInsets = decor.rootWindowInsets ?: return@OnDrawListener
                val applied = observation.appliedRequest(window, decor, drawnToken, startedNs)
                    ?.takeIf { it.dark && markerFits(permit, window, drawnInsets) } ?: return@OnDrawListener
                probe.sampleAppearanceDraw(window, decor, drawnToken, drawnInsets, startedNs, vsync, applied)
            } catch (_: RuntimeException) {
                probe.abandonDraw()
            }
        }
        try {
            observer.addOnDrawListener(onDraw)
        } catch (_: RuntimeException) {
            stage.note(Reason.ARM_REJECTED, SystemClock.elapsedRealtimeNanos())
            return
        }
        removeDraw = {
            ignoreUnavailable { choreographer.removeFrameCallback(frame) }
            ignoreUnavailable { main.removeCallbacks(clearFrame) }
            ignoreUnavailable { if (observer.isAlive) observer.removeOnDrawListener(onDraw) }
        }
        try {
            choreographer.postFrameCallback(frame)
        } catch (_: RuntimeException) {
            stage.note(Reason.ARM_REJECTED, SystemClock.elapsedRealtimeNanos())
        }
    }

    /** Finish at the existing phase boundary. An incomplete read never delays the test. */
    fun finishAndReport() {
        var proof: String? = null
        var diagnostic: String? = null
        val finish = Runnable {
            ignoreUnavailable {
                val armed = sample
                val completed = try { armed?.observation()?.getNow(null) } finally {
                    removeDraw?.invoke()
                    sample = null
                    removeDraw = null
                    armed?.close()
                }
                val phaseEndNs = SystemClock.elapsedRealtimeNanos()
                proof = completed?.let { formatAppearanceDisplayProof(checkNotNull(permit).nonce, phaseStartNs, phaseEndNs, it) }
                if (completed != null && proof == null) stage.note(Reason.RESULT_PROOF_UNAVAILABLE, phaseEndNs)
                val event = stage.seal()
                if (proof == null) diagnostic = event?.let {
                    formatAppearanceDisplayStage(nonceSha256, phaseStartNs, phaseEndNs, it)
                }
            }
        }
        if (automation == null) finish.run() else instrumentation.runOnMainSync(finish)
        val positive = proof
        val negative = diagnostic
        when {
            positive != null -> instrumentation.sendStatus(2, Bundle().apply {
                putString("hostedAppearanceDisplayProofV1", positive)
            })
            negative != null -> instrumentation.sendStatus(2, Bundle().apply {
                putString("hostedAppearanceDisplayStageV1", negative)
            })
        }
    }

    private fun markerFits(permit: AppearanceDisplayPermit, window: Window, insets: WindowInsets?): Boolean {
        val content = window.findViewById<View>(android.R.id.content) ?: return false
        if (!content.isAttachedToWindow || !content.isShown || insets == null) return false
        val safe = insets.getInsetsIgnoringVisibility(
            WindowInsets.Type.statusBars() or WindowInsets.Type.navigationBars() or WindowInsets.Type.displayCutout(),
        )
        val origin = IntArray(2)
        content.getLocationOnScreen(origin)
        return permit.markerFits(
            maxOf(safe.left, origin[0]), maxOf(safe.top, origin[1]),
            minOf(permit.width - safe.right, origin[0] + content.width),
            minOf(permit.height - safe.bottom, origin[1] + content.height),
        )
    }

    companion object {
        fun open(instrumentation: Instrumentation, rawPermit: String?): AppearanceDarkDisplayProbe? {
            val raw = rawPermit ?: return null
            val nonce = raw.take(33).takeIf { it.length == 33 && it[32] == ':' }
                ?.take(32)?.takeIf(DISPLAY_PERMIT::matches) ?: return null
            val nonceSha256 = MessageDigest.getInstance("SHA-256").digest(nonce.toByteArray(Charsets.US_ASCII))
                .joinToString("") { (it.toInt() and 0xff).toString(16).padStart(2, '0') }
            val phaseStartNs = SystemClock.elapsedRealtimeNanos()
            val stage = AppearanceDisplayStage()
            fun unavailable(reason: Reason): AppearanceDarkDisplayProbe {
                stage.note(reason, SystemClock.elapsedRealtimeNanos())
                return AppearanceDarkDisplayProbe(instrumentation, null, null, nonceSha256, phaseStartNs, stage)
            }
            if (Build.VERSION.SDK_INT != 34 || Build.FINGERPRINT != DISPLAY_FIXTURE_FINGERPRINT) {
                return unavailable(Reason.PERMIT_PROFILE_MISMATCH)
            }
            val permit = AppearanceDisplayPermit.read(raw, phaseStartNs) ?: return unavailable(
                if (DISPLAY_FIELDS.matches(raw) &&
                    (raw.substringAfterLast(':').toLongOrNull() ?: Long.MAX_VALUE) <= phaseStartNs
                ) Reason.PERMIT_EXPIRED else Reason.PERMIT_INVALID,
            )
            // Connecting to instrumentation services may block. Do it off main, before the existing wait starts.
            val automation = try { instrumentation.uiAutomation } catch (_: RuntimeException) {
                return unavailable(Reason.OPEN_AUTOMATION_ERROR)
            } ?: return unavailable(Reason.OPEN_AUTOMATION_UNAVAILABLE)
            val openedAt = SystemClock.elapsedRealtimeNanos()
            if (openedAt >= permit.expiresElapsedNs) return unavailable(Reason.PERMIT_EXPIRED)
            stage.note(Reason.ARM_NO_ELIGIBLE_WINDOW, openedAt)
            return AppearanceDarkDisplayProbe(instrumentation, automation, permit, nonceSha256, phaseStartNs, stage)
        }
    }
}

private inline fun ignoreUnavailable(operation: () -> Unit) {
    try { operation() } catch (_: RuntimeException) {
        // Optional observation must complete its main-thread callback even on framework failure.
    }
}

private const val DISPLAY_PROBE_LIMIT_NS = 750_000_000L
private const val DISPLAY_DISPATCH_LIMIT_NS = 100_000_000_000L
private const val DISPLAY_FIXTURE_FINGERPRINT =
    "Android/sdk_phone64_x86_64/emu64x:14/UE1A.230829.036.A1/11228894:userdebug/test-keys"
private val DISPLAY_PERMIT = Regex("[0-9a-f]{32}")
private val DISPLAY_NONCE_SHA = Regex("[0-9a-f]{64}")
private val DISPLAY_FIELDS = Regex("[0-9a-f]{32}(?::(?:0|[1-9][0-9]{0,3})){5}:[1-9][0-9]{0,18}")

internal class AppearanceDisplayPermit private constructor(
    val nonce: String,
    val width: Int,
    val height: Int,
    val rotation: Int,
    val markerX: Int,
    val markerY: Int,
    val expiresElapsedNs: Long,
) {
    fun markerFits(left: Int, top: Int, right: Int, bottom: Int): Boolean =
        markerX >= left && markerY >= top &&
            markerX + AppearanceDisplayPixels.SIDE <= right && markerY + AppearanceDisplayPixels.SIDE <= bottom

    companion object {
        fun read(raw: String, nowNs: Long): AppearanceDisplayPermit? {
            if (raw.length > 78 || !DISPLAY_FIELDS.matches(raw)) return null
            val fields = raw.split(':')
            val expires = fields[6].toLongOrNull() ?: return null
            if (nowNs <= 0 || expires <= nowNs || expires - nowNs > DISPLAY_DISPATCH_LIMIT_NS) return null
            val permit = AppearanceDisplayPermit(
                fields[0], fields[1].toInt(), fields[2].toInt(), fields[3].toInt(),
                fields[4].toInt(), fields[5].toInt(), expires,
            )
            return permit.takeIf {
                it.width in 1..4096 && it.height in 1..4096 && it.width * it.height <= 4_194_304 &&
                    it.rotation in 0..3 &&
                    it.markerFits((it.width + 3) / 4, (it.height + 3) / 4, 3 * it.width / 4, 3 * it.height / 4)
            }
        }
    }
}

internal fun formatAppearanceDisplayStage(
    nonceSha256: String,
    phaseStartNs: Long,
    phaseEndNs: Long,
    event: AppearanceDisplayStage.Event,
): String? {
    if (!DISPLAY_NONCE_SHA.matches(nonceSha256) || phaseStartNs <= 0 || phaseStartNs >= phaseEndNs ||
        phaseStartNs > event.atNs() || event.atNs() > phaseEndNs
    ) return null
    val reason = event.reason()
    return "nonceSha256=$nonceSha256 phase=DARK_LIVE_WAIT stage=${reason.stage.name} reason=${reason.label()} " +
        "phaseStartNs=$phaseStartNs atNs=${event.atNs()} phaseEndNs=$phaseEndNs"
}

internal fun formatAppearanceDisplayProof(
    permit: String,
    phaseStartNs: Long,
    phaseEndNs: Long,
    proof: HostedAppearanceDisplaySample.Observation,
): String? {
    val draw = proof.draw()
    val captureStart = proof.captureStartedNs()
    val captureEnd = proof.captureFinishedNs()
    if (!DISPLAY_PERMIT.matches(permit) || !draw.dark() || phaseStartNs <= 0 ||
        draw.requestStartedNs() <= 0 || draw.requestStartedNs() > draw.requestFinishedNs() ||
        draw.requestFinishedNs() > draw.startedNs() || phaseStartNs >= draw.startedNs() ||
        draw.startedNs() > draw.readFinishedNs() || draw.readFinishedNs() > captureStart ||
        captureStart >= captureEnd || captureEnd >= phaseEndNs || draw.vsyncNs() <= 0 ||
        captureEnd - draw.startedNs() > DISPLAY_PROBE_LIMIT_NS
    ) return null
    return "permit=$permit phase=DARK_LIVE_WAIT display=0 marker=MATCHED " +
        "phaseStartNs=$phaseStartNs requestStartNs=${draw.requestStartedNs()} " +
        "requestEndNs=${draw.requestFinishedNs()} drawStartNs=${draw.startedNs()} " +
        "drawReadEndNs=${draw.readFinishedNs()} drawVsyncNs=${draw.vsyncNs()} " +
        "captureStartNs=$captureStart captureEndNs=$captureEnd phaseEndNs=$phaseEndNs " +
        "statusInsetsVisible=${draw.status().visible()} navigationInsetsVisible=${draw.navigation().visible()}"
}
