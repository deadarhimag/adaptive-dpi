package org.adaptivedpi.android

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Test

class DiagnosticLogClearPartialFailureTest {
    @Test
    fun reportsEveryUnconfirmedSourceAndAttemptsTheRemainingJournal() = runBlocking {
        val attempts = mutableListOf<String>()
        val allSources = listOf("reports", "errors", "transport", "vpnEvents")
        val issues = clearDiagnosticLogSources(
            documentUnconfirmed = true,
            reports = {
                attempts += "reports"
                PendingExportClear(rotated = false, deleted = false, restartSafe = false)
            },
            errors = {
                attempts += "errors"
                throw IllegalStateException("synthetic error journal failure")
            },
            transport = {
                attempts += "transport"
                false
            },
            vpnEvents = {
                attempts += "vpnEvents"
                true
            },
        )
        assertEquals(allSources, attempts)
        assertEquals(
            listOf(
                DiagnosticLogClearIssue.ReportsAfterRestart,
                DiagnosticLogClearIssue.Errors,
                DiagnosticLogClearIssue.Transport,
                DiagnosticLogClearIssue.DocumentOutcome,
            ),
            issues,
        )
        println("partial: attempts=$attempts issues=$issues")

        attempts.clear()
        val retryIssues = clearDiagnosticLogSources(
            documentUnconfirmed = false,
            reports = {
                attempts += "reports"
                PendingExportClear(rotated = true, deleted = true, restartSafe = true)
            },
            errors = { attempts += "errors"; true },
            transport = { attempts += "transport"; true },
            vpnEvents = { attempts += "vpnEvents"; true },
        )
        assertEquals(allSources, attempts)
        assertEquals(emptyList<DiagnosticLogClearIssue>(), retryIssues)
        println("retry: attempts=$attempts issues=$retryIssues")
    }
}