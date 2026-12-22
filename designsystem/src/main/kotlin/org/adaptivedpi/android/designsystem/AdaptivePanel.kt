package org.adaptivedpi.android.designsystem

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.wrapContentWidth
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp

@Composable
fun AdaptivePanel(content: @Composable ColumnScope.() -> Unit) {
    AdaptivePanel(contentModifier = Modifier.padding(horizontal = Spacing.xl), content = content)
}

/** Карточка данных оставляет больше места тексту в узкой колонке. */
@Composable
fun AdaptiveDataPanel(content: @Composable ColumnScope.() -> Unit) {
    BoxWithConstraints(Modifier.fillMaxWidth()) {
        val compactWidth = maxWidth - Spacing.md * 2
        val regularWidth = maxWidth - Spacing.xl * 2
        // На переходе ширина текста постоянна. Округляем её целиком, чтобы
        // округление двух полей по отдельности не сужало текст при росте окна.
        val textWidth = compactWidth.coerceAtMost(TRANSITION_TEXT_WIDTH)
            .coerceAtLeast(regularWidth).coerceAtLeast(0.dp)
        AdaptivePanel(
            contentModifier = Modifier.fillMaxWidth().wrapContentWidth().width(textWidth),
            content = content,
        )
    }
}

@Composable
private fun AdaptivePanel(contentModifier: Modifier, content: @Composable ColumnScope.() -> Unit) {
    Surface(
        modifier = Modifier.fillMaxWidth(),
        shape = MaterialTheme.shapes.large,
        color = MaterialTheme.colorScheme.surfaceContainer,
    ) {
        Column(
            modifier = contentModifier.padding(vertical = Spacing.xl),
            verticalArrangement = Arrangement.spacedBy(Spacing.md),
            content = content,
        )
    }
}

private val TRANSITION_TEXT_WIDTH = 356.dp
