package org.adaptivedpi.android.vpn.diagnostics

import android.app.ApplicationExitInfo
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.util.UUID

class ExitReasonReaderTest {
    @get:Rule val folder = TemporaryFolder()

    @Test
    fun normalizedMemoryLimiterIsSeparateFromLowMemory() {
        assertEquals(DiagnosticCode.ProcessExitMemoryLimiter, ExitReasonReader.codeOf(17))
        assertEquals(DiagnosticCode.ProcessExitLowMemory, ExitReasonReader.codeOf(ApplicationExitInfo.REASON_LOW_MEMORY))
        assertNull(ExitReasonReader.codeOf(ApplicationExitInfo.REASON_OTHER))
    }

    @Test
    fun normalizingLegacyMemoryLimiterRecordKeepsItsPreviousId() {
        val platformRecord = ProcessExitRecord(731, 999_990L, ApplicationExitInfo.REASON_OTHER, "synthetic.process")
        val normalized = platformRecord.copy(reason = 17)
        val previousId = UUID.fromString("aea571fb-4319-3de2-aa21-eeb2f615653d")

        assertEquals(previousId, ExitReasonReader.idOf(platformRecord))
        assertEquals(previousId, ExitReasonReader.idOf(normalized))
    }

    @Test
    fun legacyJournalRowRetainsItsReasonAndId() {
        val oldId = UUID.fromString("d90797dc-c046-4bb7-8885-fabafe331dc3")
        File(folder.root, "journal").writeText(
            "1\t$oldId\t900\tProcessExitLowMemory\t0.0.1\t36\t36\tIdle\tUnknown\tUnknown\t-\tfalse\tfalse\t\n",
        )
        val journal = DiagnosticJournal(folder.root, clock = { 1_000L }, monotonicMillis = { 100L }, bootCount = 1)

        val event = journal.read().single()
        assertEquals(oldId, event.id)
        assertEquals(DiagnosticCode.ProcessExitLowMemory, event.code)
        assertEquals(0L, journal.unreadableRecords)
    }
}
