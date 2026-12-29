package org.adaptivedpi.android.ui

import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import org.adaptivedpi.android.R
import org.adaptivedpi.android.SessionCapture
import org.adaptivedpi.android.SessionCapturePoint
import org.adaptivedpi.android.VpnSessionExportReport

@Composable
internal fun VpnSessionExportDialog(
    report: VpnSessionExportReport?,
    pending: Boolean,
    onCapture: (SessionCapturePoint) -> Unit,
    onReset: () -> Unit,
    onDismiss: () -> Unit,
    onSave: (VpnSessionExportReport) -> Unit,
) {
    ScrollableWindow(
        dismiss = onDismiss,
        title = stringResource(R.string.session_export_title),
        scroll = rememberScrollState(),
        body = {
            if (report != null) Text(report.sessionId.toString())
            Text(stringResource(if (pending) R.string.session_export_wait else R.string.session_export_help))
            OutlinedButton(
                onClick = { onCapture(SessionCapturePoint.Baseline) },
                enabled = !pending && report?.baseline?.sample == null && report?.afterEcho?.sample == null,
                modifier = Modifier.fillMaxWidth(),
            ) { CaptureLabel(R.string.session_export_baseline, report?.baseline) }
            OutlinedButton(
                onClick = { onCapture(SessionCapturePoint.AfterEcho) },
                enabled = !pending && report?.afterEcho?.sample == null,
                modifier = Modifier.fillMaxWidth(),
            ) { CaptureLabel(R.string.session_export_after_echo, report?.afterEcho) }
            if (report != null) {
                Text(stringResource(if (report.terminal == null) R.string.session_export_no_terminal else R.string.session_export_terminal))
                TextButton(onClick = onReset, enabled = !pending) { Text(stringResource(R.string.session_export_reset)) }
            }
        },
        actions = {
            TextButton(onClick = onDismiss) { Text(stringResource(R.string.cancel)) }
            TextButton(onClick = { report?.let(onSave) }, enabled = report != null && !pending) {
                Text(stringResource(R.string.diagnostic_save))
            }
        },
    )
}

@Composable
private fun CaptureLabel(label: Int, capture: SessionCapture?) {
    val title = stringResource(label)
    Text(when {
        capture?.sample != null -> stringResource(R.string.session_export_captured, title)
        capture != null -> stringResource(R.string.session_export_capture_missing, title)
        else -> title
    })
}
