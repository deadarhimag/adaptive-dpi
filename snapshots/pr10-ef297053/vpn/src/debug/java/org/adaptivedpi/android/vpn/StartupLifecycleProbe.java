package org.adaptivedpi.android.vpn;

import java.util.Objects;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicIntegerArray;
import java.util.concurrent.atomic.AtomicReference;

/** In-process probe used by the debug fixture in the same Java package. */
final class StartupLifecycleProbe {
    enum Fault { NONE, RECHECK, THREAD_LAUNCH }
    enum Stage { WORKER, ABORT, FINISH }

    private static final AtomicReference<StartupLifecycleProbe> armed = new AtomicReference<>();

    final UUID session;
    private final Fault fault;
    private final AtomicBoolean consumed = new AtomicBoolean();
    private final AtomicIntegerArray stages = new AtomicIntegerArray(Stage.values().length);
    final AtomicInteger terminals = new AtomicInteger();
    volatile Throwable injectedFailure;
    volatile Throwable primaryFailure;
    volatile boolean fullyReleased;

    private StartupLifecycleProbe(UUID session, Fault fault) {
        this.session = Objects.requireNonNull(session);
        this.fault = fault;
    }

    static StartupLifecycleProbe arm(UUID session, Fault fault) {
        StartupLifecycleProbe probe = new StartupLifecycleProbe(session, fault);
        if (!armed.compareAndSet(null, probe)) {
            throw new IllegalStateException("A startup lifecycle probe is already armed");
        }
        return probe;
    }

    void close() {
        armed.compareAndSet(this, null);
    }

    int count(Stage stage) {
        return stages.get(stage.ordinal());
    }

    private static StartupLifecycleProbe forSession(UUID session) {
        StartupLifecycleProbe probe = armed.get();
        return probe != null && probe.session.equals(session) ? probe : null;
    }

    static boolean consume(UUID session, Fault point) {
        StartupLifecycleProbe probe = forSession(session);
        return probe != null && probe.fault == point && probe.consumed.compareAndSet(false, true);
    }

    static void injected(UUID session, Throwable error) {
        StartupLifecycleProbe probe = forSession(session);
        if (probe != null) probe.injectedFailure = error;
    }

    static void primary(UUID session, Throwable error) {
        StartupLifecycleProbe probe = forSession(session);
        if (probe != null) probe.primaryFailure = error;
    }

    static void stage(UUID session, Stage stage) {
        StartupLifecycleProbe probe = forSession(session);
        if (probe != null) probe.stages.incrementAndGet(stage.ordinal());
    }

    static void terminal(UUID session, boolean fullyReleased) {
        StartupLifecycleProbe probe = forSession(session);
        if (probe != null) {
            probe.fullyReleased = fullyReleased;
            probe.terminals.incrementAndGet();
        }
    }
}
