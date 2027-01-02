package org.adaptivedpi.android;

import android.app.UiAutomation;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.ColorFilter;
import android.graphics.Insets;
import android.graphics.Paint;
import android.graphics.PixelFormat;
import android.graphics.Point;
import android.graphics.drawable.Drawable;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.SystemClock;
import android.view.Display;
import android.view.FrameMetrics;
import android.view.View;
import android.view.ViewTreeObserver;
import android.view.Window;
import android.view.WindowInsets;

import java.security.SecureRandom;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;

import static org.adaptivedpi.android.AppearanceDisplayPixels.*;
import static org.adaptivedpi.android.AppearanceDisplayStage.Reason.*;

/** One opt-in AndroidTest capture for an already owned synthetic display. */
final class HostedAppearanceDisplaySample implements AutoCloseable {
    private static final long MAX_INTERVAL_NS = 750_000_000L;
    private static final long MAX_DISPLAY_PIXELS = 4_194_304L;
    private static final SecureRandom RANDOM = new SecureRandom();

    static final class Scope {
        private final AtomicBoolean claimed = new AtomicBoolean();
        private final int width;
        private final int height;
        private final int rotation;
        private final int markerX;
        private final int markerY;
        private final long deadlineNs;
        private final References status;
        private final References navigation;

        Scope(int width, int height, int rotation, int markerX, int markerY, long deadlineNs,
              References status, References navigation) {
            this.width = width;
            this.height = height;
            this.rotation = rotation;
            this.markerX = markerX;
            this.markerY = markerY;
            this.deadlineNs = deadlineNs;
            this.status = status;
            this.navigation = navigation;
        }

        private boolean claim() {
            return claimed.compareAndSet(false, true);
        }
    }

    private static final class ReadGate {
        private enum State { READY, READING, CANCELLED }
        private final AtomicReference<State> state = new AtomicReference<>(State.READY);

        boolean begin() {
            return state.compareAndSet(State.READY, State.READING);
        }

        boolean reading() {
            return state.get() == State.READING;
        }

        void cancel() {
            state.set(State.CANCELLED);
        }
    }

    // The bridge constructs this only from the actual successful app request it already retained.
    record AppliedRequest(Window window, View decor, IBinder token, long startedNs, long finishedNs,
                          boolean dark, boolean enforceNavigationContrast) {}

    enum Geometry { EMPTY, LEFT, TOP, RIGHT, BOTTOM, MULTIPLE_EDGES }
    record RawBar(boolean visible, Geometry current, Geometry ignoringVisibility) {}
    record DrawSample(long startedNs, long readFinishedNs, long vsyncNs, long requestStartedNs,
                      long requestFinishedNs, boolean dark, boolean enforceNavigationContrast,
                      RawBar status, RawBar navigation) {}
    record Bar(Visibility pixels, Agreement agreement) {}
    record Observation(DrawSample draw, long captureStartedNs, long captureFinishedNs,
                       Bar status, Bar navigation) {}

    private record Raster(long startedNs, long finishedNs, Visibility status, Visibility navigation) {}

    private final Window window;
    private final View decor;
    private final IBinder token;
    private final UiAutomation automation;
    private final Scope scope;
    private final AppearanceDisplayStage stage;
    private final ReadGate readGate = new ReadGate();
    private final Area markerArea;
    private final long markerToken = RANDOM.nextLong();
    private final long armedNs;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final CompletableFuture<Observation> result = new CompletableFuture<>();
    private final Marker marker = new Marker();
    private final ViewTreeObserver observer;
    private final Window.OnFrameMetricsAvailableListener metrics =
            (renderedWindow, frame, dropped) -> optional(() -> onFrameMetrics(
                    renderedWindow, frame.getMetric(FrameMetrics.VSYNC_TIMESTAMP), dropped));
    private final Runnable expiry = this::close;
    private final ViewTreeObserver.OnDrawListener redraw = this::checkRedraw;
    private final ViewTreeObserver.OnWindowFocusChangeListener focus = this::checkFocus;
    private final View.OnAttachStateChangeListener attach = new View.OnAttachStateChangeListener() {
        @Override public void onViewAttachedToWindow(View ignored) {}
        @Override public void onViewDetachedFromWindow(View ignored) { lose(); }
    };

    private DrawSample sample;
    private boolean painted;
    private boolean startedCapture;
    private boolean invalid;
    private boolean closed;
    private boolean attachInstalled;
    private boolean focusInstalled;
    private boolean redrawInstalled;
    private boolean metricsInstalled;
    private boolean overlayInstalled;

    // Scope is null unless the runner has matched the sole operator's exact synthetic assignment.
    // Arm outside traversal on the main looper. One traversal is requested by the overlay.
    static HostedAppearanceDisplaySample arm(Window window, UiAutomation automation, Scope scope,
                                            AppearanceDisplayStage stage) {
        requireMain();
        if (scope == null || !scope.claim() || window == null || automation == null) return null;
        long now = SystemClock.elapsedRealtimeNanos();
        View decor = window.peekDecorView();
        if (decor == null || !decor.isAttachedToWindow() || !decor.hasWindowFocus()
                || !decor.isHardwareAccelerated() || decor.getWindowToken() == null
                || now >= scope.deadlineNs || scope.deadlineNs - now > MAX_INTERVAL_NS
                || (long) scope.width * scope.height > MAX_DISPLAY_PIXELS) return null;
        HostedAppearanceDisplaySample probe = new HostedAppearanceDisplaySample(window, decor, automation, scope, stage, now);
        if (!probe.markerArea.fits(scope.width, scope.height) || !probe.stillOwnsWindow()
                || !probe.observer.isAlive() || !probe.validReferences()) return null;
        try {
            return probe.install() ? probe : null;
        } catch (RuntimeException rejected) {
            probe.close();
            return null;
        }
    }

    private HostedAppearanceDisplaySample(Window window, View decor, UiAutomation automation, Scope scope,
                                          AppearanceDisplayStage stage, long armedNs) {
        this.window = window;
        this.decor = decor;
        this.automation = automation;
        this.scope = scope;
        this.stage = stage;
        this.armedNs = armedNs;
        token = decor.getWindowToken();
        observer = decor.getViewTreeObserver();
        markerArea = new Area(scope.markerX, scope.markerY, SIDE, SIDE);
    }

    private boolean validReferences() {
        return (scope.status == null || scope.status.valid(scope.width, scope.height, markerArea))
                && (scope.navigation == null || scope.navigation.valid(scope.width, scope.height, markerArea))
                && (scope.status == null || scope.navigation == null
                        || !scope.status.area().intersects(scope.navigation.area()));
    }

    private boolean install() {
        int[] location = new int[2];
        decor.getLocationOnScreen(location);
        int left = scope.markerX - location[0];
        int top = scope.markerY - location[1];
        marker.setBounds(left, top, left + SIDE, top + SIDE);
        decor.addOnAttachStateChangeListener(attach);
        attachInstalled = true;
        observer.addOnWindowFocusChangeListener(focus);
        focusInstalled = true;
        observer.addOnDrawListener(redraw);
        redrawInstalled = true;
        window.addOnFrameMetricsAvailableListener(metrics, main);
        metricsInstalled = true;
        if (!main.postDelayed(expiry, (scope.deadlineNs - armedNs + 999_999L) / 1_000_000L)) {
            close();
            return false;
        }
        decor.getOverlay().add(marker);
        overlayInstalled = true;
        decor.invalidate();
        return true;
    }

    boolean prepareFrame() {
        requireMain();
        if (invalid || closed || sample != null) return false;
        if (!stillOwnsWindow()) {
            lose();
            return false;
        }
        if (SystemClock.elapsedRealtimeNanos() >= scope.deadlineNs) {
            close();
            return false;
        }
        // Ineligible earlier draws can leave an empty cached overlay display list.
        marker.invalidateSelf();
        return true;
    }

    /**
     * Call from the existing OnDraw listener with the WindowInsets instance already read for
     * that sample. This callback records state and leaves all view mutation to other callbacks.
     */
    void sampleDraw(Window drawnWindow, View drawnDecor, IBinder drawnToken, WindowInsets raw,
                    long sampleStartedNs, long vsyncNs, AppliedRequest request) {
        requireMain();
        if (invalid || closed || sample != null) return;
        long now = SystemClock.elapsedRealtimeNanos();
        if (drawnWindow != window || drawnDecor != decor || drawnToken != token || !stillOwnsWindow()) {
            lose();
            return;
        }
        if (raw == null || request == null || request.window != window || request.decor != decor || request.token != token
                || request.startedNs <= 0 || request.finishedNs < request.startedNs
                || request.finishedNs > sampleStartedNs || sampleStartedNs < armedNs
                || now < sampleStartedNs || now >= scope.deadlineNs || vsyncNs <= 0) {
            return;
        }
        RawBar status = rawBar(raw, WindowInsets.Type.statusBars());
        RawBar navigation = rawBar(raw, WindowInsets.Type.navigationBars());
        sample = new DrawSample(sampleStartedNs, SystemClock.elapsedRealtimeNanos(), vsyncNs,
                request.startedNs, request.finishedNs, request.dark, request.enforceNavigationContrast,
                status, navigation);
        stage.note(DRAW_FRAME_NOT_CONFIRMED, sample.readFinishedNs);
    }

    // A null result is unavailable. Callers must never await it on the main looper.
    CompletableFuture<Observation> observation() {
        return result.copy();
    }

    private boolean stillOwnsWindow() {
        Display display = decor.getDisplay();
        if (window.peekDecorView() != decor || decor.getWindowToken() != token
                || !decor.isAttachedToWindow() || !decor.hasWindowFocus() || display == null
                || display.getDisplayId() != Display.DEFAULT_DISPLAY || display.getRotation() != scope.rotation) {
            return false;
        }
        Point size = new Point();
        display.getRealSize(size);
        return size.x == scope.width && size.y == scope.height;
    }

    private boolean markerStillFits() {
        int[] location = new int[2];
        decor.getLocationOnScreen(location);
        int left = markerArea.left() - location[0];
        int top = markerArea.top() - location[1];
        return left == marker.getBounds().left && top == marker.getBounds().top
                && left >= 0 && top >= 0 && left + SIDE <= decor.getWidth() && top + SIDE <= decor.getHeight();
    }

    private void checkFocus(boolean focused) {
        if (!focused) lose();
    }

    private void checkRedraw() {
        if (painted) invalidate(DRAW_FRAME_NOT_CONFIRMED);
    }

    private void lose() {
        invalidate(DRAW_WINDOW_LOST);
    }

    void abandonDraw() {
        invalidate(DRAW_FRAME_NOT_CONFIRMED);
    }

    private void invalidate(AppearanceDisplayStage.Reason drawReason) {
        if (closed || invalid) return;
        readGate.cancel();
        invalid = true;
        stage.invalidate(drawReason, SystemClock.elapsedRealtimeNanos());
        // OnDraw cannot remove its own observer or mutate the overlay.
        release(() -> main.post(this::close));
    }

    private void onFrameMetrics(Window renderedWindow, long vsyncNs, int dropped) {
        if (closed || invalid || startedCapture || renderedWindow != window || sample == null
                || vsyncNs != sample.vsyncNs) return;
        if (!stillOwnsWindow()) {
            lose();
            return;
        }
        if (dropped != 0 || !painted || !markerStillFits() || SystemClock.elapsedRealtimeNanos() >= scope.deadlineNs) {
            close();
            return;
        }
        startedCapture = true;
        stage.note(CAPTURE_NOT_STARTED, SystemClock.elapsedRealtimeNanos());
        try {
            Thread worker = new Thread(this::readDisplayOnce, "startup-display-observation");
            worker.setDaemon(true);
            worker.start();
        } catch (RuntimeException unavailable) {
            close();
        }
    }

    private void readDisplayOnce() {
        Bitmap frame = null;
        Raster observed = null;
        try {
            // Claim the read immediately before invoking Binder. Loss before this point cancels it
            // even if main has not yet run the queued close. Loss after the claim discards the result.
            if (!readGate.begin()) return;
            long startedNs = SystemClock.elapsedRealtimeNanos();
            if (startedNs >= scope.deadlineNs || !readGate.reading()) return;
            stage.note(CAPTURE_CANCELLED_OR_LATE, startedNs);
            frame = automation.takeScreenshot();
            long finishedNs = SystemClock.elapsedRealtimeNanos();
            if (readGate.reading() && finishedNs > startedNs && finishedNs <= scope.deadlineNs) {
                if (frame == null || frame.getWidth() != scope.width || frame.getHeight() != scope.height) {
                    stage.note(CAPTURE_RASTER_UNAVAILABLE, finishedNs);
                } else {
                    Bitmap raster = frame;
                    Rows rows = (dest, left, top, width) -> raster.getPixels(dest, 0, width, left, top, width, 1);
                    if (hasMarker(rows, markerArea, markerToken)) {
                        observed = new Raster(startedNs, finishedNs,
                                classify(rows, scope.status), classify(rows, scope.navigation));
                    } else {
                        stage.note(CAPTURE_MARKER_MISMATCH, SystemClock.elapsedRealtimeNanos());
                    }
                }
            }
        } catch (RuntimeException unavailable) {
            if (readGate.reading()) stage.note(CAPTURE_API_ERROR, SystemClock.elapsedRealtimeNanos());
        } finally {
            if (frame != null) release(frame::recycle);
        }
        Raster captured = observed;
        release(() -> main.post(() -> optional(() -> finish(captured))));
    }

    private void finish(Raster captured) {
        if (closed || invalid) return;
        Observation accepted = null;
        if (captured != null) {
            long now = SystemClock.elapsedRealtimeNanos();
            if (stillOwnsWindow() && markerStillFits() && sample.readFinishedNs <= captured.startedNs
                    && now <= scope.deadlineNs) {
                accepted = new Observation(sample, captured.startedNs, captured.finishedNs,
                    new Bar(captured.status, compare(sample.status.visible, captured.status)),
                    new Bar(captured.navigation, compare(sample.navigation.visible, captured.navigation)));
            } else {
                stage.note(CAPTURE_CANCELLED_OR_LATE, now);
            }
        }
        if (!dispose()) {
            stage.note(RESULT_PROOF_UNAVAILABLE, SystemClock.elapsedRealtimeNanos());
            accepted = null;
        }
        result.complete(accepted);
    }

    private static RawBar rawBar(WindowInsets insets, int type) {
        return new RawBar(insets.isVisible(type), geometry(insets.getInsets(type)),
                geometry(insets.getInsetsIgnoringVisibility(type)));
    }

    private static Geometry geometry(Insets insets) {
        return switch ((insets.left > 0 ? 1 : 0) | (insets.top > 0 ? 2 : 0)
                | (insets.right > 0 ? 4 : 0) | (insets.bottom > 0 ? 8 : 0)) {
            case 0 -> Geometry.EMPTY;
            case 1 -> Geometry.LEFT;
            case 2 -> Geometry.TOP;
            case 4 -> Geometry.RIGHT;
            case 8 -> Geometry.BOTTOM;
            default -> Geometry.MULTIPLE_EDGES;
        };
    }

    @Override public void close() {
        requireMain();
        if (closed) return;
        dispose();
        result.complete(null);
    }

    private boolean dispose() {
        readGate.cancel();
        closed = true;
        boolean clean = release(() -> main.removeCallbacks(expiry));
        if (redrawInstalled) clean &= release(() -> {
            if (observer.isAlive()) observer.removeOnDrawListener(redraw);
        });
        if (focusInstalled) clean &= release(() -> {
            if (observer.isAlive()) observer.removeOnWindowFocusChangeListener(focus);
        });
        if (metricsInstalled) clean &= release(() -> window.removeOnFrameMetricsAvailableListener(metrics));
        if (attachInstalled) clean &= release(() -> decor.removeOnAttachStateChangeListener(attach));
        if (overlayInstalled) clean &= release(() -> decor.getOverlay().remove(marker));
        return clean;
    }

    private static boolean release(Runnable operation) {
        try {
            operation.run();
            return true;
        } catch (RuntimeException unavailable) {
            return false;
        }
    }

    private void optional(Runnable operation) {
        if (!release(operation)) close();
    }

    private static void requireMain() {
        if (Looper.myLooper() != Looper.getMainLooper()) {
            throw new IllegalStateException("Startup display observation requires the main looper");
        }
    }

    private final class Marker extends Drawable {
        private final Paint paint = new Paint();

        @Override public void draw(Canvas canvas) {
            if (!release(() -> paintMarker(canvas))) abandonDraw();
        }

        private void paintMarker(Canvas canvas) {
            if (closed || invalid || sample == null) return;
            if (painted || !markerStillFits() || !canvas.isHardwareAccelerated()) {
                invalidate(DRAW_FRAME_NOT_CONFIRMED);
                return;
            }
            int left = getBounds().left;
            int top = getBounds().top;
            for (int y = 0; y < GRID; y++) {
                for (int x = 0; x < GRID; x++) {
                    paint.setColor(cell(markerToken, x, y));
                    int x0 = left + x * CELL;
                    int y0 = top + y * CELL;
                    canvas.drawRect(x0, y0, x0 + CELL, y0 + CELL, paint);
                }
            }
            painted = true;
        }

        @Override public void setAlpha(int alpha) {}
        @Override public void setColorFilter(ColorFilter filter) {}
        @Override public int getOpacity() { return PixelFormat.OPAQUE; }
    }
}
