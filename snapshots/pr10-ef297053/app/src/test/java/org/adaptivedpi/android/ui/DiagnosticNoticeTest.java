package org.adaptivedpi.android.ui;

import org.adaptivedpi.android.vpn.VpnState;
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticCode;
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticEvent;
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticJournal;
import org.adaptivedpi.android.vpn.diagnostics.KnownFlag;
import org.adaptivedpi.android.vpn.diagnostics.VpnEventHistoryState;
import org.adaptivedpi.android.vpn.diagnostics.VpnEventType;
import org.adaptivedpi.android.vpn.diagnostics.VpnJournalEvent;
import org.adaptivedpi.android.vpn.diagnostics.VpnSnapshot;
import org.adaptivedpi.android.testing.JvmMethodJournal;
import org.junit.Rule;
import org.junit.Test;
import org.junit.rules.TemporaryFolder;

import java.io.File;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertSame;
import static org.junit.Assert.assertTrue;

public final class DiagnosticNoticeTest {
    @Rule(order = Integer.MIN_VALUE) public final JvmMethodJournal methodJournal = JvmMethodJournal.forApp();
    @Rule public final TemporaryFolder journalFolder = TemporaryFolder.builder().assureDeletion().build();

    private static final OffsetDateTime WALL_TIME = OffsetDateTime.parse("2026-01-01T00:00:00Z");
    private static final UUID SESSION_A = new UUID(0, 1);
    private static final UUID SESSION_B = new UUID(0, 2);
    private static final UUID SESSION_C = new UUID(0, 3);
    private static final UUID NATIVE_EXIT = new UUID(0, 4);

    @Test
    public void confirmedStopLeavesOlderCrashAsFallback() {
        DiagnosticEvent oldCrash = diagnostic(SESSION_A, DiagnosticCode.AppCrash, VpnState.EngineRunning);
        DiagnosticEvent nativeExit = diagnostic(NATIVE_EXIT, DiagnosticCode.ProcessExitNative, VpnState.Idle);
        VpnEventHistoryState audit = auditWithConfirmedStopB(
                audit(SESSION_A, SESSION_A, VpnEventType.ProcessCrash, VpnState.EngineRunning)
        );

        CrashBannerNotice historical = DiagnosticNoticeKt.crashBannerNotice(List.of(oldCrash), audit, true);
        methodJournal.verify("historical-event-selected", () -> assertSame(oldCrash, historical.getEvent()));
        methodJournal.verify("historical-stop-not-attributed", () -> assertFalse("historical crash after confirmed Stop", historical.getExplainsVpnStop()));
        methodJournal.verify("historical-event-unacknowledged", () -> assertFalse("selecting a historical crash must leave it unacknowledged", oldCrash.getAcknowledged()));
        CrashBannerNotice withNativeExit = DiagnosticNoticeKt.crashBannerNotice(List.of(nativeExit, oldCrash), audit, true);
        methodJournal.verify("native-exit-does-not-replace-event", () -> assertSame(oldCrash, withNativeExit.getEvent()));
        methodJournal.verify("native-exit-does-not-attribute-stop", () -> assertFalse("native exit must not promote the historical crash", withNativeExit.getExplainsVpnStop()));
    }

    @Test
    public void currentCrashExplainsVpnStopOnlyWithCompleteAuditAndStartAllowed() {
        DiagnosticEvent oldCrash = diagnostic(SESSION_A, DiagnosticCode.AppCrash, VpnState.EngineRunning);
        DiagnosticEvent current = diagnostic(SESSION_C, DiagnosticCode.AppCrash, VpnState.EngineRunning);
        DiagnosticEvent nativeExit = diagnostic(NATIVE_EXIT, DiagnosticCode.ProcessExitNative, VpnState.Idle);
        VpnEventHistoryState audit = auditWithConfirmedStopB(
                audit(SESSION_C, SESSION_C, VpnEventType.ProcessCrash, VpnState.EngineRunning),
                audit(new UUID(0, 10), SESSION_C, VpnEventType.StartRequested, VpnState.Starting)
        );

        CrashBannerNotice notice = DiagnosticNoticeKt.crashBannerNotice(List.of(oldCrash, current), audit, true);
        methodJournal.verify("current-event-selected", () -> assertSame(current, notice.getEvent()));
        methodJournal.verify("confirmed-current-stop-attributed", () -> assertTrue("complete current audit with Start available", notice.getExplainsVpnStop()));
        CrashBannerNotice duringVpn = DiagnosticNoticeKt.crashBannerNotice(List.of(oldCrash, current), audit, false);
        methodJournal.verify("running-event-remains-historical", () -> assertSame(oldCrash, duringVpn.getEvent()));
        methodJournal.verify("active-vpn-stop-not-attributed", () -> assertFalse("Start unavailable during active VPN", duringVpn.getExplainsVpnStop()));

        CrashBannerNotice beforeAuditLoad = DiagnosticNoticeKt.crashBannerNotice(List.of(oldCrash, current),
                new VpnEventHistoryState(audit.getEntries(), false, false, 0, 0, 0), true);
        methodJournal.verify("unloaded-audit-selects-historical", () -> assertSame(oldCrash, beforeAuditLoad.getEvent()));
        methodJournal.verify("unloaded-audit-stop-not-attributed", () -> assertFalse("audit has not loaded", beforeAuditLoad.getExplainsVpnStop()));
        VpnEventHistoryState unreadable = new VpnEventHistoryState(audit.getEntries(), true, false, 0, 0, 1);
        CrashBannerNotice unconfirmed = DiagnosticNoticeKt.crashBannerNotice(List.of(nativeExit, current), unreadable, true);
        methodJournal.verify("unreadable-audit-selected-event", () -> assertSame(current, unconfirmed.getEvent()));
        methodJournal.verify("unreadable-audit-stop-not-attributed", () -> assertFalse("stop attribution with unreadable audit", unconfirmed.getExplainsVpnStop()));
        VpnEventHistoryState stopping = auditWithConfirmedStopB(
                audit(SESSION_C, SESSION_C, VpnEventType.ProcessCrash, VpnState.Stopping),
                audit(new UUID(0, 13), SESSION_C, VpnEventType.StopFromApp, VpnState.Stopping),
                audit(new UUID(0, 10), SESSION_C, VpnEventType.StartRequested, VpnState.Starting)
        );
        methodJournal.verify("incomplete-stop-not-attributed", () -> assertFalse(DiagnosticNoticeKt.crashBannerNotice(List.of(current), stopping, true).getExplainsVpnStop()));
    }

    @Test
    public void crashBannerSkipsAcknowledgedFirstRecordAfterReopeningJournal() throws Exception {
        var directory = journalFolder.newFolder("diagnostics");
        var first = diagnostic(SESSION_A, DiagnosticCode.AppCrash, VpnState.EngineRunning, true);
        var second = diagnostic(SESSION_B, DiagnosticCode.AppCrash, VpnState.EngineRunning);
        var noAudit = new VpnEventHistoryState();

        journal(directory).write(List.of(first, second), List.of());
        var confirmed = journal(directory).read();
        methodJournal.verify("confirmed-journal-order", () -> assertEquals(List.of(first, second), confirmed));
        var confirmedNotice = DiagnosticNoticeKt.crashBannerNotice(confirmed, noAudit, false);
        methodJournal.verify("confirmed-reopen-selected-event", () -> assertEquals(SESSION_B, confirmedNotice.getEvent().getId()));
        methodJournal.verify("confirmed-reopen-stop-not-attributed", () -> assertFalse("reopened acknowledged record fixture", confirmedNotice.getExplainsVpnStop()));

        // Порядок и параметры приоритета те же, меняется только подтверждение первой записи.
        var firstUnread = diagnostic(SESSION_A, DiagnosticCode.AppCrash, VpnState.EngineRunning);
        journal(directory).write(List.of(firstUnread, second), List.of());
        var unread = journal(directory).read();
        methodJournal.verify("unread-journal-order", () -> assertEquals(List.of(firstUnread, second), unread));
        var unreadNotice = DiagnosticNoticeKt.crashBannerNotice(unread, noAudit, false);
        methodJournal.verify("unread-reopen-selected-event", () -> assertEquals(SESSION_A, unreadNotice.getEvent().getId()));
        methodJournal.verify("unread-reopen-stop-not-attributed", () -> assertFalse("reopened unacknowledged record fixture", unreadNotice.getExplainsVpnStop()));
    }

    private static DiagnosticJournal journal(File directory) {
        return new DiagnosticJournal(
                directory, 32, 32 * 1024, 7 * 24 * 60 * 60 * 1000L,
                () -> WALL_TIME.toInstant().toEpochMilli(), () -> 0L, 1
        );
    }

    private static DiagnosticEvent diagnostic(UUID id, DiagnosticCode code, VpnState state) {
        return diagnostic(id, code, state, false);
    }

    private static DiagnosticEvent diagnostic(UUID id, DiagnosticCode code, VpnState state, boolean acknowledged) {
        return new DiagnosticEvent(
                id, WALL_TIME.toInstant().toEpochMilli(), code, "1.0", 29, "10",
                new VpnSnapshot(state, KnownFlag.Unknown, KnownFlag.Unknown),
                null, List.of(), acknowledged, false, null, null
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
