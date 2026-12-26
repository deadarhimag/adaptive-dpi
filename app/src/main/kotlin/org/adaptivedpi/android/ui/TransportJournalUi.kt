package org.adaptivedpi.android.ui

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.res.stringResource
import org.adaptivedpi.android.R
import org.adaptivedpi.android.designsystem.AdaptivePanel
import org.adaptivedpi.android.vpn.diagnostics.TransportJournalView
import org.adaptivedpi.android.vpn.diagnostics.displayText

@Composable
internal fun TransportJournalPanel(
    journal: TransportJournalView,
    preparing: Boolean,
    exportEnabled: Boolean = true,
    onExport: () -> Unit,
) {
    val resources = diagnosticResources()
    var visible by rememberSaveable { mutableIntStateOf(15) }
    AdaptivePanel {
        Text(stringResource(R.string.transport_summary), style = MaterialTheme.typography.titleMedium)
        val session = journal.session
        if (session != null) Text(session.displayText(resources), style = MaterialTheme.typography.bodyMedium)
        if (journal.ready) {
            val bytes = journal.bytes
            val records = journal.storedRecords
            when {
                bytes != null && records != null && !journal.storageError -> {
                    Text(stringResource(R.string.transport_storage_scope))
                    Text(stringResource(R.string.transport_storage, bytes, records))
                }
                bytes != null && records != null ->
                    Text(stringResource(R.string.transport_storage_indexed, bytes, records))
                bytes != null ->
                    Text(stringResource(R.string.transport_storage_bytes_only, bytes))
                records != null ->
                    Text(stringResource(R.string.transport_storage_records_only, records))
                else ->
                    Text(stringResource(R.string.transport_storage_unknown))
            }
        }
        if (journal.storageError) Text(stringResource(R.string.transport_storage_error), color = MaterialTheme.colorScheme.error)
    }
    AdaptivePanel {
        Text(stringResource(R.string.transport_journal), style = MaterialTheme.typography.titleMedium)
        OutlinedButton(onClick = onExport, enabled = journal.ready && !preparing && exportEnabled) {
            Text(stringResource(R.string.transport_export))
        }
        Text(stringResource(R.string.transport_privacy), style = MaterialTheme.typography.bodySmall)
        if (journal.entries.isEmpty()) {
            Text(stringResource(if (journal.ready) R.string.transport_empty else R.string.transport_loading))
        }
        for (entry in journal.entries.take(visible)) Text(entry.displayText(resources), style = MaterialTheme.typography.bodySmall)
        if (visible < journal.entries.size) {
            OutlinedButton(onClick = { visible += 15 }) { Text(stringResource(R.string.transport_show_more)) }
        }
    }
    if (preparing) Text(stringResource(R.string.transport_loading))
}
