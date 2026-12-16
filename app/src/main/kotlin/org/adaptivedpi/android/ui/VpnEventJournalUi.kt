package org.adaptivedpi.android.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import org.adaptivedpi.android.R
import org.adaptivedpi.android.designsystem.AdaptivePanel
import org.adaptivedpi.android.vpn.diagnostics.VpnEventHistoryState
import org.adaptivedpi.android.vpn.diagnostics.VpnEventLevel
import org.adaptivedpi.android.vpn.diagnostics.VpnJournalEvent
import java.time.format.DateTimeFormatter
import java.util.Locale

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun VpnEventJournal(history: VpnEventHistoryState, onClear: () -> Unit) {
    var selectedId by rememberSaveable { mutableStateOf<String?>(null) }
    var selectedLevel by rememberSaveable { mutableStateOf<VpnEventLevel?>(null) }
    var confirmClear by rememberSaveable { mutableStateOf(false) }
    val incomplete = history.storageError || history.droppedInformational > 0 ||
        history.droppedCritical > 0 || history.unreadableRecords > 0
    AdaptivePanel {
        Text(stringResource(R.string.vpn_journal_title), style = MaterialTheme.typography.titleMedium)
        if (history.storageError) {
            Text(stringResource(R.string.vpn_journal_storage_error), color = MaterialTheme.colorScheme.error)
        }
        if (history.droppedInformational > 0 || history.droppedCritical > 0) {
            Text(stringResource(R.string.vpn_journal_drops, history.droppedInformational, history.droppedCritical))
        }
        if (history.unreadableRecords > 0) {
            Text(stringResource(R.string.vpn_journal_unreadable, history.unreadableRecords), color = MaterialTheme.colorScheme.error)
        }
        if (history.loaded) VpnJournalSummary(history, incomplete)
        if (!history.loaded) {
            Text(stringResource(R.string.vpn_journal_loading))
        } else if (history.entries.isEmpty()) {
            if (!incomplete) Text(stringResource(R.string.vpn_journal_empty))
        } else {
            val visibleEntries = selectedLevel?.let { level -> history.entries.filter { it.type.level == level } }
                ?: history.entries
            FlowRow(
                modifier = Modifier.selectableGroup(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                FilterChip(
                    selected = selectedLevel == null,
                    onClick = { selectedLevel = null },
                    label = { Text(stringResource(R.string.vpn_journal_filter_all)) },
                )
                for (level in VpnEventLevel.entries) {
                    FilterChip(
                        selected = selectedLevel == level,
                        onClick = { selectedLevel = level },
                        label = { Text(stringResource(level.labelResource())) },
                    )
                }
            }
            if (selectedLevel != null) {
                val status = if (visibleEntries.isEmpty()) {
                    stringResource(R.string.vpn_journal_filter_empty)
                } else {
                    stringResource(R.string.vpn_journal_filter_count, visibleEntries.size, history.entries.size)
                }
                Text(status)
            }
            key(selectedLevel) {
                LazyColumn(
                    modifier = Modifier.fillMaxWidth().heightIn(max = 360.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    items(visibleEntries, key = { it.id.toString() }) { event ->
                        OutlinedButton(onClick = { selectedId = event.id.toString() }, modifier = Modifier.fillMaxWidth()) {
                            Column(modifier = Modifier.fillMaxWidth()) {
                                Text(event.type.description)
                                Text(event.heading(), style = MaterialTheme.typography.bodySmall)
                            }
                        }
                    }
                }
            }
        }
        if (history.loaded && (history.entries.isNotEmpty() || history.storageError || history.unreadableRecords > 0)) {
            TextButton(onClick = { confirmClear = true }) { Text(stringResource(R.string.vpn_journal_clear)) }
        }
    }

    history.entries.firstOrNull { it.id.toString() == selectedId }?.let { event ->
        val heading = event.heading()
        AlertDialog(
            onDismissRequest = { selectedId = null },
            title = { Text(stringResource(R.string.diagnostic_technical)) },
            text = {
                SelectionContainer {
                    Text("$heading\n${event.type.description}\n\n${event.details()}")
                }
            },
            confirmButton = {
                TextButton(onClick = { selectedId = null }) { Text(stringResource(R.string.diagnostic_close)) }
            },
        )
    }
    if (confirmClear) {
        AlertDialog(
            onDismissRequest = { confirmClear = false },
            title = { Text(stringResource(R.string.vpn_journal_clear_title)) },
            text = { Text(stringResource(R.string.vpn_journal_clear_message)) },
            confirmButton = {
                TextButton(onClick = {
                    confirmClear = false
                    onClear()
                }) { Text(stringResource(R.string.vpn_journal_clear)) }
            },
            dismissButton = {
                TextButton(onClick = { confirmClear = false }) { Text(stringResource(R.string.cancel)) }
            },
        )
    }
}

private fun VpnEventLevel.labelResource() = when (this) {
    VpnEventLevel.INFO -> R.string.vpn_journal_filter_info
    VpnEventLevel.WARNING -> R.string.vpn_journal_filter_warning
    VpnEventLevel.ERROR -> R.string.vpn_journal_filter_error
}

@Composable
private fun VpnJournalSummary(history: VpnEventHistoryState, incomplete: Boolean) {
    var expanded by rememberSaveable { mutableStateOf(false) }
    TextButton(onClick = { expanded = !expanded }) {
        Text(stringResource(if (expanded) R.string.vpn_journal_hide_summary else R.string.vpn_journal_show_summary))
    }
    if (!expanded) return

    if (incomplete && history.entries.isEmpty()) {
        Text(stringResource(R.string.vpn_journal_summary_unknown))
        return
    }

    val counts = history.entries.groupingBy { it.type.level }.eachCount()
    Text(
        stringResource(if (incomplete) R.string.vpn_journal_summary_partial else R.string.vpn_journal_summary_scope),
        style = MaterialTheme.typography.bodyMedium,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
    )
    Text(stringResource(R.string.vpn_journal_summary_total, history.entries.size))
    Text(stringResource(R.string.vpn_journal_summary_info, counts[VpnEventLevel.INFO] ?: 0))
    Text(stringResource(R.string.vpn_journal_summary_warning, counts[VpnEventLevel.WARNING] ?: 0))
    Text(stringResource(R.string.vpn_journal_summary_error, counts[VpnEventLevel.ERROR] ?: 0))
}

@Composable
internal fun DiagnosticExport(
    ready: Boolean,
    buildReport: () -> String,
    onSave: (String) -> Unit,
    onShare: (String) -> Unit,
) {
    var report by remember { mutableStateOf<String?>(null) }
    OutlinedButton(onClick = { report = buildReport() }, enabled = ready, modifier = Modifier.fillMaxWidth()) {
        Text(stringResource(R.string.diagnostic_export_all))
    }
    report?.let { snapshot ->
        DiagnosticExportDialog(
            R.string.diagnostic_preview,
            onSave = { onSave(snapshot) },
            onShare = { onShare(snapshot) },
            onCancel = { report = null },
            preview = snapshot,
        )
    }
}

private val eventTimeFormat = DateTimeFormatter.ofPattern("dd.MM.uuuu HH:mm:ss xxx", Locale.ROOT)

@Composable
private fun VpnJournalEvent.heading() = "${time.format(eventTimeFormat)} · ${stringResource(type.level.labelResource())}"
