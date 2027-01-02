package org.adaptivedpi.android;

import java.time.OffsetDateTime;
import java.util.UUID;
import org.adaptivedpi.android.vpn.diagnostics.VpnEventType;
import org.adaptivedpi.android.vpn.diagnostics.VpnJournalEvent;

final class VpnJournalFixture {
    private static final OffsetDateTime TIME = OffsetDateTime.parse("2026-01-01T00:00:00Z");

    private VpnJournalFixture() {}

    static VpnJournalEvent event(int ordinal, VpnEventType type) {
        return new VpnJournalEvent(new UUID(0, ordinal + 1L), TIME, type, null, null, null);
    }
}
