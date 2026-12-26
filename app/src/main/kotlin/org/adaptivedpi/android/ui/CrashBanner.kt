package org.adaptivedpi.android.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import org.adaptivedpi.android.R
import org.adaptivedpi.android.designsystem.AdaptivePanel
import org.adaptivedpi.android.designsystem.Spacing
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticCode
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticEvent
import org.adaptivedpi.android.vpn.diagnostics.connectionNoticeRes
import org.adaptivedpi.android.vpn.diagnostics.descriptionRes

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun CrashBanner(
    notice: CrashBannerNotice,
    canStartVpn: Boolean,
    onStartVpn: () -> Unit,
    onSave: (DiagnosticEvent, String) -> Unit,
    onShare: (DiagnosticEvent, String) -> Unit,
    onClose: () -> Unit,
) {
    val event = notice.event
    var export by remember(event.id) { mutableStateOf<String?>(null) }
    export?.let { snapshot ->
        DiagnosticExportDialog(
            R.string.diagnostic_export_error,
            onSave = { onSave(event, snapshot) },
            onShare = { onShare(event, snapshot) },
            onCancel = { export = null },
            preview = listOf(snapshot),
        )
    }
    AdaptivePanel {
        Text(
            stringResource(
                when {
                    event.code == DiagnosticCode.VpnInterrupted -> event.code.descriptionRes
                    notice.explainsVpnStop -> R.string.crash_banner_vpn_stopped
                    else -> R.string.crash_banner_title
                },
            ),
            style = MaterialTheme.typography.titleMedium,
        )
        if (event.vpnStopped && (event.code != DiagnosticCode.AppCrash || notice.explainsVpnStop)) {
            Text(stringResource(event.connectionNoticeRes), style = MaterialTheme.typography.bodyMedium)
        }
        if (event.vpnStopped && canStartVpn) {
            Button(onClick = onStartVpn, modifier = Modifier.fillMaxWidth()) {
                Text(stringResource(R.string.crash_banner_enable))
            }
        }
        FlowRow(horizontalArrangement = Arrangement.spacedBy(Spacing.sm)) {
            OutlinedButton(onClick = { export = event.report() }) { Text(stringResource(R.string.crash_banner_send)) }
            TextButton(onClick = onClose) { Text(stringResource(R.string.diagnostic_close)) }
        }
    }
}
