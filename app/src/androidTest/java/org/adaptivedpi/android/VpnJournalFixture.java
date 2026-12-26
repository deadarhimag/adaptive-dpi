package org.adaptivedpi.android;

import java.time.OffsetDateTime;
import java.util.Collections;
import java.util.UUID;
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticCode;
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticEvent;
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

    static TransportJournalView emptyTransportJournal(boolean ready) {
        return ready
                ? new TransportJournalView(Collections.emptyList(), null, 0L, 0, true, true, true, false, false, false)
                : new TransportJournalView();
    }
}
