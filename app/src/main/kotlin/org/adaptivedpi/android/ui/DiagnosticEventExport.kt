package org.adaptivedpi.android.ui

import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.res.stringResource
import org.adaptivedpi.android.R
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticCode
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticEvent
import java.io.Serializable
import java.util.UUID

internal data class DiagnosticExportRequest(
    val eventId: UUID,
    private val requestId: UUID = UUID.randomUUID(),
    val unavailable: Boolean = false,
) : Serializable {
    fun resolve(events: List<DiagnosticEvent>): DiagnosticEvent? =
        if (unavailable) null else events.firstOrNull { it.id == eventId }
}

internal fun selectedDiagnosticEvent(events: List<DiagnosticEvent>, selectedId: String?): DiagnosticEvent? =
    if (selectedId != null) {
        events.firstOrNull { it.id.toString() == selectedId }
    } else {
        events.firstOrNull { !it.acknowledged && it.code != DiagnosticCode.VpnCleanupDelayed && !it.isCrashNotice }
    }

@Composable
internal fun DiagnosticEventExport(
    request: DiagnosticExportRequest,
    events: List<DiagnosticEvent>,
    finish: () -> Boolean,
    markUnavailable: () -> Unit,
    onSave: (DiagnosticEvent) -> Unit,
    onShare: (DiagnosticEvent) -> Unit,
) {
    val event = request.resolve(events)
    if (event == null) {
        LaunchedEffect(request) { if (!request.unavailable) markUnavailable() }
        DiagnosticUnavailableDialog { finish() }
        return
    }

    var attached by remember(request) { mutableStateOf(false) }
    DisposableEffect(request) {
        attached = true
        onDispose { attached = false }
    }
    DiagnosticExportDialog(
        R.string.diagnostic_export_error,
        onSave = { if (attached && finish()) onSave(event) },
        onShare = { if (attached && finish()) onShare(event) },
        onCancel = { finish() },
        closeOnAction = false,
    )
}

@Composable
internal fun DiagnosticUnavailableDialog(onClose: () -> Unit) {
    AlertDialog(
        onDismissRequest = onClose,
        text = { Text(stringResource(R.string.diagnostic_missing)) },
        confirmButton = { TextButton(onClick = onClose) { Text(stringResource(R.string.diagnostic_close)) } },
    )
}
