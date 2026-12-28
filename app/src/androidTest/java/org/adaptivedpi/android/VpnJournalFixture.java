package org.adaptivedpi.android;

import java.io.File;
import java.time.OffsetDateTime;
import java.util.Collections;
import java.util.List;
import java.util.UUID;
import org.adaptivedpi.android.vpn.VpnState;
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticCenter;
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticCode;
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticEvent;
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticJournal;
import org.adaptivedpi.android.vpn.diagnostics.KnownFlag;
import org.adaptivedpi.android.vpn.diagnostics.TransportJournalView;
import org.adaptivedpi.android.vpn.diagnostics.VpnEventType;
import org.adaptivedpi.android.vpn.diagnostics.VpnJournalEvent;
import org.adaptivedpi.android.vpn.diagnostics.VpnSnapshot;

final class VpnJournalFixture {
    private VpnJournalFixture() {}

    static VpnJournalEvent event(VpnEventType type) {
        return new VpnJournalEvent(
                UUID.randomUUID(), OffsetDateTime.parse("2026-01-01T00:00:00Z"), type, null, null, null);
    }

    static DiagnosticEvent reviewedDiagnostic(UUID id, DiagnosticCode code, VpnSnapshot vpn) {
        return new DiagnosticEvent(
                id, 0L, code, "1.0", 29, "10", vpn, null, Collections.emptyList(),
                true, false, null, null);
    }

    static List<DiagnosticEvent> seedRestoreNotificationJournal(
            File directory, UUID first, UUID second
    ) {
        VpnSnapshot vpn = new VpnSnapshot(VpnState.EngineRunning, KnownFlag.Unknown, KnownFlag.Unknown);
        DiagnosticEvent acknowledged = reviewedDiagnostic(first, DiagnosticCode.EngineHung, vpn);
        DiagnosticEvent unread = new DiagnosticEvent(
                second, acknowledged.getTimeMillis(), acknowledged.getCode(),
                acknowledged.getAppVersion(), acknowledged.getAndroidApi(), acknowledged.getAndroidVersion(),
                vpn, null, Collections.emptyList(), false, false, null, null);
        List<DiagnosticEvent> events = List.of(acknowledged, unread);
        new DiagnosticJournal(directory, 32, 32 * 1024, 7 * 24 * 60 * 60 * 1000L,
                System::currentTimeMillis, () -> 0L, null).write(events, Collections.emptyList());
        return events;
    }

    static List<DiagnosticEvent> restoredDiagnosticEvents(Object center) {
        return ((DiagnosticCenter) center).getEvents().getValue();
    }

    static TransportJournalView emptyTransportJournal(boolean ready) {
        return ready
                ? new TransportJournalView(Collections.emptyList(), null, 0L, 0, true, true, true, false, false, false)
                : new TransportJournalView();
    }
}
