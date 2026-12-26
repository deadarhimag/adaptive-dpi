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

/** События, о которых говорит плашка на главном экране, а не окно при запуске. */
internal val DiagnosticEvent.isCrashNotice: Boolean
    get() = code == DiagnosticCode.AppCrash || code == DiagnosticCode.VpnInterrupted ||
        code == DiagnosticCode.ProcessExitNative || code == DiagnosticCode.ProcessExitAnr

/** Событие для плашки: сначала то, из-за которого остановился VPN, иначе самое новое. */
internal fun crashBannerEvent(events: List<DiagnosticEvent>): DiagnosticEvent? {
    val notices = events.filter { it.isCrashNotice && !it.acknowledged }
    return notices.firstOrNull { it.vpnStopped } ?: notices.firstOrNull()
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun CrashBanner(
    event: DiagnosticEvent,
    canStartVpn: Boolean,
    onStartVpn: () -> Unit,
    onSave: (DiagnosticEvent, String) -> Unit,
    onShare: (DiagnosticEvent, String) -> Unit,
    onClose: () -> Unit,
) {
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
                    event.vpnStopped -> R.string.crash_banner_vpn_stopped
                    else -> R.string.crash_banner_title
                },
            ),
            style = MaterialTheme.typography.titleMedium,
        )
        if (event.vpnStopped) Text(stringResource(event.connectionNoticeRes), style = MaterialTheme.typography.bodyMedium)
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
