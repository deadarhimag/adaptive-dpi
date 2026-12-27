package org.adaptivedpi.android.vpn.diagnostics

import org.adaptivedpi.android.vpn.VpnState
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.time.OffsetDateTime
import java.util.UUID

class DiagnosticClearIsolationTest {
    @get:Rule val folder = TemporaryFolder()

    @Test
    fun clearingErrorsPreservesPersistedVpnHistory() {
        val root = folder.root
        val errors = File(root, "diagnostics")
        val vpnFile = File(root, "vpn-events/journal")
        val event = VpnJournalEvent.create(
            VpnEventType.Started,
            id = UUID(0, 1),
            time = OffsetDateTime.parse("2026-01-01T00:00:00Z"),
        )
        val vpnStore = VpnEventStore.inAppDirectory(root)
        vpnStore.write(listOf(event))
        val originalBytes = vpnFile.readBytes()
        val journal = DiagnosticJournal(errors)
        val center = DiagnosticCenter(journal, "test", 36, "test", notify = { true })
        val error = center.record(DiagnosticCode.SaveFailed, VpnSnapshot(VpnState.Idle))
        assertEquals(listOf(error.id), journal.read().map { it.id })
        assertEquals(listOf(event), vpnStore.read())

        assertTrue(center.clearLogs(active = null, readExits = { emptyList() }))

        assertTrue(center.events.value.isEmpty())
        assertTrue(DiagnosticJournal(errors).read().isEmpty())
        assertArrayEquals(originalBytes, vpnFile.readBytes())
        assertEquals(listOf(event), VpnEventStore.inAppDirectory(root).read())
    }
}
