package org.adaptivedpi.android.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import org.adaptivedpi.android.R
import org.adaptivedpi.android.designsystem.AdaptivePanel
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticCode
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticEvent
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticErrorReportSnapshot

@Composable
internal fun DiagnosticHistory(history: DiagnosticErrorReportSnapshot, open: (DiagnosticEvent) -> Unit) {
    AdaptivePanel {
        Text(stringResource(R.string.diagnostic_history), style = MaterialTheme.typography.titleMedium)
        val message = when {
            history.historyRead == null -> R.string.diagnostic_history_loading
            history.historyRead == false && history.entries.isEmpty() -> R.string.diagnostic_history_read_error
            history.historyRead == false || history.recoveryReadFailed || history.unreadableRecords > 0 ->
                R.string.diagnostic_history_partial
            history.entries.isEmpty() -> R.string.diagnostic_empty
            else -> null
        }
        if (message != null) {
            Text(stringResource(message), style = MaterialTheme.typography.bodyMedium)
        }
        for (event in history.entries) {
            OutlinedButton(onClick = { open(event) }, modifier = Modifier.fillMaxWidth()) {
                Column {
                    Text(stringResource(event.code.messageRes()))
                    Text(event.time.toString(), style = MaterialTheme.typography.bodySmall)
                }
            }
        }
    }
}

@Composable
internal fun DiagnosticErrorDialog(
    event: DiagnosticEvent,
    canStartVpn: Boolean,
    canStopVpn: Boolean,
    onClose: () -> Unit,
    onSave: (DiagnosticEvent) -> Unit,
    onShare: (DiagnosticEvent) -> Unit,
    onStartVpn: () -> Unit,
    onStopVpn: () -> Unit,
    onVpnSettings: () -> Unit,
) {
    var details by rememberSaveable(event.id.toString()) { mutableStateOf(false) }
    var showExport by rememberSaveable(event.id.toString()) { mutableStateOf(false) }
    if (showExport) {
        DiagnosticExportDialog(
            R.string.diagnostic_export_error,
            onSave = { onSave(event) },
            onShare = { onShare(event) },
            onCancel = { showExport = false },
        )
        return
    }
    AlertDialog(
        onDismissRequest = onClose,
        title = { Text(stringResource(R.string.diagnostic_error)) },
        text = {
            Column(
                modifier = Modifier.heightIn(max = 420.dp).verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Text(stringResource(event.code.messageRes()))
                if (event.vpnStopped) {
                    Text(event.connectionNotice())
                    Text(stringResource(R.string.vpn_stop_help))
                    TextButton(onClick = onVpnSettings) { Text(stringResource(R.string.vpn_open_settings)) }
                }
                if (details) {
                    Text(stringResource(R.string.diagnostic_preview), style = MaterialTheme.typography.titleSmall)
                    SelectionContainer {
                        Text(event.report(), style = MaterialTheme.typography.bodySmall)
                    }
                    OutlinedButton(onClick = { showExport = true }, modifier = Modifier.fillMaxWidth()) {
                        Text(stringResource(R.string.diagnostic_export_error))
                    }
                } else {
                    OutlinedButton(onClick = { details = true }) {
                        Text(stringResource(R.string.diagnostic_technical))
                    }
                }
            }
        },
        confirmButton = {
            TextButton(onClick = onClose) { Text(stringResource(R.string.diagnostic_close)) }
        },
        dismissButton = if (canStopVpn) {
            {
                TextButton(onClick = onStopVpn) { Text(stringResource(R.string.vpn_stop)) }
            }
        } else if (event.vpnStopped && canStartVpn) {
            {
                TextButton(onClick = {
                    onClose()
                    onStartVpn()
                }) { Text(stringResource(R.string.diagnostic_restart_vpn)) }
            }
        } else null,
    )
}

private fun DiagnosticCode.messageRes(): Int = when (this) {
    DiagnosticCode.ConsentFailed -> R.string.diagnostic_code_consent_failed
    DiagnosticCode.VpnStartFailed -> R.string.diagnostic_code_vpn_start_failed
    DiagnosticCode.ForegroundFailed -> R.string.diagnostic_code_foreground_failed
    DiagnosticCode.TunnelFailed -> R.string.diagnostic_code_tunnel_failed
    DiagnosticCode.TransportApplicationUnavailable -> R.string.diagnostic_code_transport_application_unavailable
    DiagnosticCode.TransportIpv4Unavailable -> R.string.diagnostic_code_transport_ipv4_unavailable
    DiagnosticCode.VpnCleanupFailed -> R.string.diagnostic_code_vpn_cleanup_failed
    DiagnosticCode.VpnCleanupDelayed -> R.string.diagnostic_code_vpn_cleanup_delayed
    DiagnosticCode.VpnUnexpectedStop -> R.string.diagnostic_code_vpn_unexpected_stop
    DiagnosticCode.VpnInterrupted -> R.string.diagnostic_code_vpn_interrupted
    DiagnosticCode.EngineFailed -> R.string.diagnostic_code_engine_failed
    DiagnosticCode.EngineHung -> R.string.diagnostic_code_engine_hung
    DiagnosticCode.AppCrash -> R.string.diagnostic_code_app_crash
    DiagnosticCode.ProcessExitNative -> R.string.diagnostic_code_process_exit_native
    DiagnosticCode.ProcessExitAnr -> R.string.diagnostic_code_process_exit_anr
    DiagnosticCode.ProcessExitLowMemory -> R.string.diagnostic_code_process_exit_low_memory
    DiagnosticCode.ProcessExitResources -> R.string.diagnostic_code_process_exit_resources
    DiagnosticCode.ProcessExitSignaled -> R.string.diagnostic_code_process_exit_signaled
    DiagnosticCode.NotificationSettingsFailed -> R.string.diagnostic_code_notification_settings_failed
    DiagnosticCode.SaveFailed -> R.string.diagnostic_code_save_failed
    DiagnosticCode.ShareFailed -> R.string.diagnostic_code_share_failed
}
