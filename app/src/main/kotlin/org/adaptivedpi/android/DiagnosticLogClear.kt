package org.adaptivedpi.android

import kotlinx.coroutines.CancellationException

internal enum class DiagnosticLogClearIssue {
    Reports, ReportsAfterRestart, Errors, Transport, VpnEvents, DocumentOutcome
}

internal suspend fun clearDiagnosticLogSources(
    documentUnconfirmed: Boolean,
    reports: () -> PendingExportClear,
    errors: suspend () -> Boolean,
    transport: suspend () -> Boolean,
    vpnEvents: suspend () -> Boolean,
): List<DiagnosticLogClearIssue> = buildList {
    val exports = runCatching(reports).getOrNull()
    if (exports?.restartSafe != true) add(DiagnosticLogClearIssue.ReportsAfterRestart)
    else if (!exports.rotated || !exports.deleted) add(DiagnosticLogClearIssue.Reports)
    // Восстановление ошибок может отправить события в историю при старте приложения.
    if (!attempt(errors)) add(DiagnosticLogClearIssue.Errors)
    if (!attempt(transport)) add(DiagnosticLogClearIssue.Transport)
    if (!attempt(vpnEvents)) add(DiagnosticLogClearIssue.VpnEvents)
    if (documentUnconfirmed) add(DiagnosticLogClearIssue.DocumentOutcome)
}

private suspend fun attempt(clear: suspend () -> Boolean): Boolean = try {
    clear()
} catch (error: CancellationException) {
    throw error
} catch (_: Exception) {
    false
}
