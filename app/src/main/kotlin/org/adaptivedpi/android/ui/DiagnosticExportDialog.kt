package org.adaptivedpi.android.ui

import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import org.adaptivedpi.android.R
import org.adaptivedpi.android.designsystem.Spacing

@Composable
internal fun DiagnosticExportDialog(
    title: Int,
    onSave: () -> Unit,
    onShare: () -> Unit,
    onCancel: () -> Unit,
    preview: List<String>,
) {
    val closed = remember { mutableStateOf(false) }
    fun close(action: (() -> Unit)? = null) {
        if (closed.value) return
        closed.value = true
        onCancel()
        action?.invoke()
    }

    val previewScroll = rememberScrollState()
    val linesScroll = rememberLazyListState()
    if (preview.size == 1) PreserveScrollEnd(previewScroll)
    ScrollableWindow(
        dismiss = { close() },
        title = stringResource(title),
        scroll = rememberScrollState(),
        body = {
            SelectionContainer {
                if (preview.size == 1) {
                    Text(
                        preview.single(),
                        Modifier.heightIn(max = Spacing.exportPreviewMaxHeight).verticalScroll(previewScroll),
                        style = MaterialTheme.typography.bodySmall,
                    )
                } else {
                    LazyColumn(Modifier.fillMaxWidth().heightIn(max = Spacing.exportPreviewMaxHeight), state = linesScroll) {
                        items(preview.size) { index ->
                            Text(preview[index], style = MaterialTheme.typography.bodySmall)
                        }
                    }
                }
            }
            OutlinedButton(onClick = { close(onSave) }, modifier = Modifier.fillMaxWidth()) {
                Text(stringResource(R.string.diagnostic_save))
            }
            OutlinedButton(onClick = { close(onShare) }, modifier = Modifier.fillMaxWidth()) {
                Text(stringResource(R.string.diagnostic_share))
            }
        },
        actions = { TextButton(onClick = { close() }) { Text(stringResource(R.string.cancel)) } },
    )
}
