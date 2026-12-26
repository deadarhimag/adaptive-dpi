package org.adaptivedpi.android.ui

import android.content.res.Resources
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import org.adaptivedpi.android.R
import org.adaptivedpi.android.designsystem.AdaptivePanel
import org.adaptivedpi.android.designsystem.Spacing
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticEvent
import org.adaptivedpi.android.vpn.diagnostics.connectionNoticeRes
import org.adaptivedpi.android.vpn.diagnostics.descriptionRes

@Composable
internal fun diagnosticResources(): Resources {
    // Подписка на конфигурацию обновляет строки при смене языка без смены Context.
    LocalConfiguration.current
    return LocalContext.current.resources
}

@Composable
internal fun DiagnosticHistory(events: List<DiagnosticEvent>, open: (DiagnosticEvent) -> Unit) {
    AdaptivePanel {
        Text(stringResource(R.string.diagnostic_history), style = MaterialTheme.typography.titleMedium)
        if (events.isEmpty()) {
            Text(stringResource(R.string.diagnostic_empty), style = MaterialTheme.typography.bodyMedium)
        }
        for (event in events) {
            OutlinedButton(onClick = { open(event) }, modifier = Modifier.fillMaxWidth()) {
                Column {
                    Text(stringResource(event.code.descriptionRes))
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
    onSave: (DiagnosticEvent, String) -> Unit,
    onShare: (DiagnosticEvent, String) -> Unit,
    onStartVpn: () -> Unit,
    onStopVpn: () -> Unit,
    onVpnSettings: () -> Unit,
) {
    var details by rememberSaveable(event.id.toString()) { mutableStateOf(false) }
    var export by remember(event.id) { mutableStateOf<String?>(null) }
    val bodyScroll = rememberScrollState()
    val outerScroll = rememberScrollState()
    PreserveScrollEnd(bodyScroll)
    PreserveScrollEnd(outerScroll)
    export?.let { snapshot ->
        DiagnosticExportDialog(
            R.string.diagnostic_export_error,
            onSave = { onSave(event, snapshot) },
            onShare = { onShare(event, snapshot) },
            onCancel = { export = null },
            preview = listOf(snapshot),
        )
        return
    }
    ScrollableWindow(
        dismiss = onClose,
        title = stringResource(R.string.diagnostic_error),
        scroll = outerScroll,
        trackEnd = false,
        body = {
            Column(
                modifier = Modifier.heightIn(max = Spacing.diagnosticDialogMaxHeight).verticalScroll(bodyScroll),
                verticalArrangement = Arrangement.spacedBy(Spacing.md),
            ) {
                Text(stringResource(event.code.descriptionRes))
                if (event.vpnStopped) {
                    Text(stringResource(event.connectionNoticeRes))
                    Text(stringResource(R.string.vpn_stop_help))
                    TextButton(onClick = onVpnSettings) { Text(stringResource(R.string.vpn_open_settings)) }
                }
                if (details) {
                    val report = event.report()
                    Text(stringResource(R.string.diagnostic_preview), style = MaterialTheme.typography.titleSmall)
                    SelectionContainer {
                        Text(report, style = MaterialTheme.typography.bodySmall)
                    }
                    OutlinedButton(onClick = { export = report }, modifier = Modifier.fillMaxWidth()) {
                        Text(stringResource(R.string.diagnostic_export_error))
                    }
                } else {
                    OutlinedButton(onClick = { details = true }) {
                        Text(stringResource(R.string.diagnostic_technical))
                    }
                }
            }
        },
        actions = {
            TextButton(onClick = onClose) { Text(stringResource(R.string.diagnostic_close)) }
            if (canStopVpn) {
                TextButton(onClick = onStopVpn) { Text(stringResource(R.string.vpn_stop)) }
            } else if (event.vpnStopped && canStartVpn) {
                TextButton(onClick = {
                    onClose()
                    onStartVpn()
                }) { Text(stringResource(R.string.diagnostic_restart_vpn)) }
            }
        },
    )
}
