package org.adaptivedpi.android.ui

import androidx.activity.compose.BackHandler
import androidx.annotation.StringRes
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.relocation.BringIntoViewRequester
import androidx.compose.foundation.relocation.bringIntoViewRequester
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.Dp
import org.adaptivedpi.android.R
import org.adaptivedpi.android.designsystem.AdaptivePanel
import org.adaptivedpi.android.designsystem.Spacing
import org.adaptivedpi.android.vpn.diagnostics.VpnEventHistoryState
import org.adaptivedpi.android.vpn.diagnostics.VpnEventLevel
import org.adaptivedpi.android.vpn.diagnostics.VpnJournalEvent
import org.adaptivedpi.android.vpn.diagnostics.descriptionRes
import org.adaptivedpi.android.vpn.diagnostics.displayDetails
import java.time.format.DateTimeFormatter
import java.time.format.DateTimeFormatterBuilder
import java.time.format.FormatStyle
import java.util.Locale

/** Обе панели различают отсутствие записей и неполное чтение. */
@StringRes
internal fun journalPlaceholder(history: VpnEventHistoryState): Int? = when {
    !history.loaded -> R.string.vpn_journal_loading
    history.entries.isNotEmpty() -> null
    history.storageError || history.unreadableRecords > 0 ||
        history.droppedInformational > 0 || history.droppedCritical > 0 -> R.string.vpn_journal_unavailable
    else -> R.string.vpn_journal_empty
}

@Composable
internal fun JournalPanes(
    pair: Boolean,
    history: VpnEventHistoryState,
    onClear: () -> Unit,
    modalAbove: Boolean,
    page: @Composable (journal: @Composable () -> Unit) -> Unit,
) {
    var selectedId by rememberSaveable { mutableStateOf<String?>(null) }
    var confirmClear by rememberSaveable { mutableStateOf(false) }
    val selected = history.entries.firstOrNull { it.id.toString() == selectedId }
    val closeDetails: () -> Unit = { selectedId = null }
    val showDetails = selected != null && !modalAbove && !confirmClear
    val detailScroll = key(selectedId) { rememberScrollState() }

    LaunchedEffect(history.loaded, selectedId, selected?.id) {
        if (history.loaded && selected == null) selectedId = null
    }
    if (selected != null) PreserveScrollEnd(detailScroll)
    BackHandler(enabled = pair && showDetails, onBack = closeDetails)

    BoxWithConstraints(Modifier.fillMaxSize()) {
        val density = LocalDensity.current
        val viewport = JournalViewport(maxWidth, maxHeight, pair, density.density, density.fontScale)
        PaneRow(
            pair = pair,
            primary = {
                page {
                    JournalList(
                        history = history,
                        selectedId = selectedId,
                        onSelect = { selectedId = it },
                        onClear = { confirmClear = true },
                        viewport = viewport,
                    )
                }
            },
            secondary = {
                val event = selected.takeIf { showDetails }
                if (event != null) {
                    ContentColumn(detailScroll) {
                        TextButton(onClick = closeDetails) { Text(stringResource(R.string.diagnostic_close)) }
                        Text(
                            stringResource(R.string.diagnostic_technical),
                            Modifier.semantics { heading() },
                            style = MaterialTheme.typography.headlineMedium,
                        )
                        JournalEventDetails(event)
                    }
                } else {
                    ContentColumn(rememberScrollState()) {
                        AdaptivePanel {
                            Text(stringResource(R.string.diagnostic_technical), style = MaterialTheme.typography.titleMedium)
                            Text(stringResource(journalPlaceholder(history) ?: R.string.journal_select_event))
                        }
                    }
                }
            },
        )
    }

    if (!pair && showDetails) {
        ScrollableWindow(
            dismiss = closeDetails,
            title = stringResource(R.string.diagnostic_technical),
            scroll = detailScroll,
            body = { JournalEventDetails(selected) },
            trackEnd = false,
            actions = { TextButton(onClick = closeDetails) { Text(stringResource(R.string.diagnostic_close)) } },
        )
    }
    if (confirmClear) {
        val confirmScroll = rememberScrollState()
        if (!modalAbove) {
            val cancel: () -> Unit = { confirmClear = false }
            ScrollableWindow(
                dismiss = cancel,
                title = stringResource(R.string.vpn_journal_clear_title),
                scroll = confirmScroll,
                body = { Text(stringResource(R.string.vpn_journal_clear_message)) },
                actions = {
                    TextButton(onClick = cancel) { Text(stringResource(R.string.cancel)) }
                    TextButton(onClick = {
                        confirmClear = false
                        onClear()
                    }) { Text(stringResource(R.string.vpn_journal_clear)) }
                },
            )
        }
    }
}

@Composable
private fun JournalEventDetails(event: VpnJournalEvent) {
    SelectionContainer {
        Text(
            "${event.heading(detailsTimeFormat)}\n${stringResource(event.type.descriptionRes)}\n\n" +
                event.displayDetails(diagnosticResources()),
        )
    }
}

private data class JournalViewport(
    val width: Dp,
    val height: Dp,
    val paired: Boolean,
    val density: Float,
    val fontScale: Float,
)

private class JournalResize(var previous: JournalViewport)

@Composable
private fun JournalList(
    history: VpnEventHistoryState,
    selectedId: String?,
    onSelect: (String) -> Unit,
    onClear: () -> Unit,
    viewport: JournalViewport,
) {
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
        if (history.loaded) VpnJournalSummary(history)
        val placeholder = journalPlaceholder(history)
        if (placeholder != null) {
            Text(stringResource(placeholder))
        } else {
            JournalRows(history.entries, selectedId, onSelect, viewport)
        }
        if (history.loaded && (history.entries.isNotEmpty() || history.storageError)) {
            TextButton(onClick = onClear) { Text(stringResource(R.string.vpn_journal_clear)) }
        }
    }
}

@Composable
private fun VpnJournalSummary(history: VpnEventHistoryState) {
    var expanded by rememberSaveable { mutableStateOf(false) }
    TextButton(onClick = { expanded = !expanded }) {
        Text(stringResource(if (expanded) R.string.vpn_journal_hide_summary else R.string.vpn_journal_show_summary))
    }
    if (!expanded) return

    val incomplete = history.storageError || history.droppedInformational > 0 ||
        history.droppedCritical > 0 || history.unreadableRecords > 0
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

internal fun List<VpnJournalEvent>.indexForResize(selectedId: String): Int =
    indexOfFirst { it.id.toString() == selectedId }

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun JournalRows(
    rows: List<VpnJournalEvent>,
    selectedId: String?,
    onSelect: (String) -> Unit,
    viewport: JournalViewport,
) {
    val list = rememberLazyListState()
    val reveal = remember { BringIntoViewRequester() }
    val resize = remember { JournalResize(viewport) }
    val currentRows by rememberUpdatedState(rows)
    val timeFormat = eventTimeFormat()
    // Размер окна и масштаб текста меняются независимо от состава журнала.
    LaunchedEffect(viewport, selectedId) {
        val changed = resize.previous != viewport
        resize.previous = viewport
        if (!changed || selectedId == null) return@LaunchedEffect

        withFrameNanos { }
        val index = currentRows.indexForResize(selectedId)
        if (index < 0 || list.layoutInfo.viewportSize.height <= 0 || list.isScrollInProgress) return@LaunchedEffect
        if (list.layoutInfo.visibleItemsInfo.none { it.key == selectedId }) {
            list.scrollToItem(index)
            withFrameNanos { }
        }
        if (!list.isScrollInProgress && list.layoutInfo.visibleItemsInfo.any { it.key == selectedId } &&
            currentRows.any { it.id.toString() == selectedId }
        ) {
            // Запрос проходит через ограниченный список к внешней прокрутке страницы.
            reveal.bringIntoView()
        }
    }
    LazyColumn(
        state = list,
        modifier = Modifier.fillMaxWidth().heightIn(max = Spacing.journalMaxHeight),
        verticalArrangement = Arrangement.spacedBy(Spacing.xs),
    ) {
        items(rows, key = { it.id.toString() }) { event ->
            val id = event.id.toString()
            val rowModifier = if (id == selectedId) Modifier.bringIntoViewRequester(reveal) else Modifier
            OutlinedButton(onClick = { onSelect(id) }, modifier = rowModifier.fillMaxWidth()) {
                Column(modifier = Modifier.fillMaxWidth()) {
                    Text(stringResource(event.type.descriptionRes))
                    Text(event.heading(timeFormat), style = MaterialTheme.typography.bodySmall)
                }
            }
        }
    }
}

@Composable
private fun eventTimeFormat(): DateTimeFormatter {
    val locale = languageFormatLocale()
    return remember(locale) {
        DateTimeFormatterBuilder()
            .appendLocalized(FormatStyle.MEDIUM, FormatStyle.MEDIUM)
            .appendLiteral(' ')
            .appendOffset("+HH:MM", "+00:00")
            .toFormatter(locale)
    }
}

private val detailsTimeFormat = DateTimeFormatter.ofPattern("dd.MM.uuuu HH:mm:ss xxx", Locale.ROOT)

private fun VpnJournalEvent.heading(format: DateTimeFormatter) = "${time.format(format)} · ${type.level.name}"
