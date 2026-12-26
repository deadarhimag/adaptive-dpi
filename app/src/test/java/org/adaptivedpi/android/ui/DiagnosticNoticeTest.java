package org.adaptivedpi.android.ui;

import org.adaptivedpi.android.vpn.VpnState;
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticCode;
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticEvent;
import org.adaptivedpi.android.vpn.diagnostics.KnownFlag;
import org.adaptivedpi.android.vpn.diagnostics.VpnEventHistoryState;
import org.adaptivedpi.android.vpn.diagnostics.VpnEventType;
import org.adaptivedpi.android.vpn.diagnostics.VpnJournalEvent;
import org.adaptivedpi.android.vpn.diagnostics.VpnSnapshot;
import org.junit.Test;

import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;

import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertSame;
import static org.junit.Assert.assertTrue;

public final class DiagnosticNoticeTest {
    private static final OffsetDateTime WALL_TIME = OffsetDateTime.parse("2026-01-01T00:00:00Z");
    private static final UUID SESSION_A = new UUID(0, 1);
    private static final UUID SESSION_B = new UUID(0, 2);
    private static final UUID SESSION_C = new UUID(0, 3);
    private static final UUID NATIVE_EXIT = new UUID(0, 4);
    private static final UUID UNRELATED_ERROR = new UUID(0, 5);

    @Test
    public void confirmedStopAndStaleDetailsDoNotInheritAnotherEvent() {
        DiagnosticEvent oldCrash = diagnostic(SESSION_A, DiagnosticCode.AppCrash, VpnState.EngineRunning);
        DiagnosticEvent nativeExit = diagnostic(NATIVE_EXIT, DiagnosticCode.ProcessExitNative, VpnState.Idle);
        DiagnosticEvent unrelated = diagnostic(UNRELATED_ERROR, DiagnosticCode.SaveFailed, VpnState.Idle);
        VpnEventHistoryState audit = auditWithConfirmedStopB(
                audit(SESSION_A, SESSION_A, VpnEventType.ProcessCrash, VpnState.EngineRunning)
        );

        CrashBannerNotice historical = DiagnosticNoticeKt.crashBannerNotice(List.of(oldCrash), audit, true);
        assertSame(oldCrash, historical.getEvent());
        assertFalse(historical.getExplainsVpnStop());
        assertFalse(oldCrash.getAcknowledged());
        CrashBannerNotice withNativeExit = DiagnosticNoticeKt.crashBannerNotice(List.of(nativeExit, oldCrash), audit, true);
        assertSame(oldCrash, withNativeExit.getEvent());
        assertFalse(withNativeExit.getExplainsVpnStop());
        assertNull(DiagnosticNoticeKt.diagnosticDialogEvent(List.of(unrelated), SESSION_A.toString()));
    }

    @Test
    public void currentCrashKeepsAttributionAndDetailsKeepTheirTarget() {
        DiagnosticEvent oldCrash = diagnostic(SESSION_A, DiagnosticCode.AppCrash, VpnState.EngineRunning);
        DiagnosticEvent current = diagnostic(SESSION_C, DiagnosticCode.AppCrash, VpnState.EngineRunning);
        DiagnosticEvent nativeExit = diagnostic(NATIVE_EXIT, DiagnosticCode.ProcessExitNative, VpnState.Idle);
        DiagnosticEvent unrelated = diagnostic(UNRELATED_ERROR, DiagnosticCode.SaveFailed, VpnState.Idle);
        VpnEventHistoryState audit = auditWithConfirmedStopB(
                audit(SESSION_C, SESSION_C, VpnEventType.ProcessCrash, VpnState.EngineRunning),
                audit(new UUID(0, 10), SESSION_C, VpnEventType.StartRequested, VpnState.Starting)
        );

        CrashBannerNotice notice = DiagnosticNoticeKt.crashBannerNotice(List.of(oldCrash, current), audit, true);
        assertSame(current, notice.getEvent());
        assertTrue(notice.getExplainsVpnStop());
        assertFalse(DiagnosticNoticeKt.crashBannerNotice(List.of(current), audit, false).getExplainsVpnStop());
        VpnEventHistoryState unreadable = new VpnEventHistoryState(audit.getEntries(), true, false, 0, 0, 1);
        CrashBannerNotice unconfirmed = DiagnosticNoticeKt.crashBannerNotice(List.of(nativeExit, current), unreadable, true);
        assertSame(current, unconfirmed.getEvent());
        assertFalse(unconfirmed.getExplainsVpnStop());
        VpnEventHistoryState stopping = auditWithConfirmedStopB(
                audit(SESSION_C, SESSION_C, VpnEventType.ProcessCrash, VpnState.Stopping),
                audit(new UUID(0, 13), SESSION_C, VpnEventType.StopFromApp, VpnState.Stopping),
                audit(new UUID(0, 10), SESSION_C, VpnEventType.StartRequested, VpnState.Starting)
        );
        assertFalse(DiagnosticNoticeKt.crashBannerNotice(List.of(current), stopping, true).getExplainsVpnStop());
        assertSame(current, DiagnosticNoticeKt.diagnosticDialogEvent(List.of(unrelated, current), SESSION_C.toString()));
        assertSame(unrelated, DiagnosticNoticeKt.diagnosticDialogEvent(List.of(current, unrelated), null));
    }

    private static DiagnosticEvent diagnostic(UUID id, DiagnosticCode code, VpnState state) {
        return new DiagnosticEvent(
                id, WALL_TIME.toInstant().toEpochMilli(), code, "1.0", 29, "10",
                new VpnSnapshot(state, KnownFlag.Unknown, KnownFlag.Unknown),
                null, List.of(), false, false, null, null
        );
    }

    private static VpnJournalEvent audit(UUID id, UUID session, VpnEventType type, VpnState state) {
        return new VpnJournalEvent(id, WALL_TIME, type, session, null, state);
    }

    private static VpnEventHistoryState auditWithConfirmedStopB(VpnJournalEvent... newer) {
        var entries = new ArrayList<>(List.of(newer));
        entries.add(audit(new UUID(0, 11), SESSION_B, VpnEventType.Stopped, VpnState.Idle));
        entries.add(audit(new UUID(0, 12), SESSION_B, VpnEventType.StopFromApp, VpnState.Stopping));
        return new VpnEventHistoryState(entries, true, false, 0, 0, 0);
    }
}
