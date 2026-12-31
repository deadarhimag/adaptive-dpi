package org.adaptivedpi.android.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.Button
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

@Composable
internal fun CrashBanner(
    notice: CrashBannerNotice,
    canStartVpn: Boolean,
    onStartVpn: () -> Unit,
    onSave: (DiagnosticEvent) -> Unit,
    onShare: (DiagnosticEvent) -> Unit,
    onClose: () -> Unit,
) {
    val event = notice.event
    var showExport by rememberSaveable(event.id.toString()) { mutableStateOf(false) }
    if (showExport) {
        DiagnosticExportDialog(
            R.string.diagnostic_export_error,
            onSave = { onSave(event) },
            onShare = { onShare(event) },
            onCancel = { showExport = false },
        )
    }
    AdaptivePanel {
        Text(
            when {
                event.code == DiagnosticCode.VpnInterrupted -> event.code.description
                notice.explainsVpnStop -> stringResource(R.string.crash_banner_vpn_stopped)
                else -> stringResource(R.string.crash_banner_title)
            },
            style = MaterialTheme.typography.titleMedium,
        )
        if (event.vpnStopped && (event.code != DiagnosticCode.AppCrash || notice.explainsVpnStop)) {
            Text(event.connectionNotice(), style = MaterialTheme.typography.bodyMedium)
        }
        if (event.vpnStopped && canStartVpn) {
            Button(onClick = onStartVpn, modifier = Modifier.fillMaxWidth()) {
                Text(stringResource(R.string.crash_banner_enable))
            }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedButton(onClick = { showExport = true }) { Text(stringResource(R.string.crash_banner_send)) }
            TextButton(onClick = onClose) { Text(stringResource(R.string.diagnostic_close)) }
        }
    }
}
