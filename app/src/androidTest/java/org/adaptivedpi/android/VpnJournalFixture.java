package org.adaptivedpi.android;

import java.time.OffsetDateTime;
import java.util.UUID;
import org.adaptivedpi.android.vpn.diagnostics.VpnEventType;
import org.adaptivedpi.android.vpn.diagnostics.VpnJournalEvent;

final class VpnJournalFixture {
    private VpnJournalFixture() {}

    static VpnJournalEvent event(VpnEventType type) {
        return new VpnJournalEvent(
                UUID.randomUUID(), OffsetDateTime.parse("2026-01-01T00:00:00Z"), type, null, null, null);
    }
}
