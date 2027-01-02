package org.adaptivedpi.android;

/** Closed, attempt-local diagnostic progress. No window identity or capture data. */
final class AppearanceDisplayStage {
    enum Stage { PERMIT, OPEN, ARM, DRAW, CAPTURE, RESULT }

    enum Reason {
        PERMIT_INVALID(Stage.PERMIT),
        PERMIT_PROFILE_MISMATCH(Stage.PERMIT),
        PERMIT_EXPIRED(Stage.PERMIT),
        OPEN_AUTOMATION_UNAVAILABLE(Stage.OPEN),
        OPEN_AUTOMATION_ERROR(Stage.OPEN),
        ARM_NO_ELIGIBLE_WINDOW(Stage.ARM),
        ARM_NO_FRAME_CALLBACK(Stage.ARM),
        ARM_REJECTED(Stage.ARM),
        DRAW_NO_ELIGIBLE_DRAW(Stage.DRAW),
        DRAW_WINDOW_LOST(Stage.DRAW),
        DRAW_FRAME_NOT_CONFIRMED(Stage.DRAW),
        CAPTURE_NOT_STARTED(Stage.CAPTURE),
        CAPTURE_CANCELLED_OR_LATE(Stage.CAPTURE),
        CAPTURE_API_ERROR(Stage.CAPTURE),
        CAPTURE_RASTER_UNAVAILABLE(Stage.CAPTURE),
        CAPTURE_MARKER_MISMATCH(Stage.CAPTURE),
        RESULT_PROOF_UNAVAILABLE(Stage.RESULT);

        final Stage stage;

        Reason(Stage stage) { this.stage = stage; }

        String label() { return name().substring(stage.name().length() + 1); }
    }

    record Event(Reason reason, long atNs) {}

    private Event event;
    private boolean sealed;

    synchronized void note(Reason reason, long atNs) {
        if (sealed || (event != null && (atNs < event.atNs
                || reason.stage.ordinal() < event.reason.stage.ordinal()))) return;
        event = new Event(reason, atNs);
    }

    synchronized void invalidate(Reason drawReason, long atNs) {
        Reason reason = event != null && event.reason.stage == Stage.CAPTURE
                ? Reason.CAPTURE_CANCELLED_OR_LATE : drawReason;
        note(reason, atNs);
        sealed = true;
    }

    synchronized Event seal() {
        sealed = true;
        return event;
    }
}
