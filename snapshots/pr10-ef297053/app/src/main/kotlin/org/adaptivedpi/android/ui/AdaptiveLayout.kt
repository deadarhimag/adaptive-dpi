package org.adaptivedpi.android.ui

import androidx.compose.foundation.ScrollState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxScope
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.movableContentOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Alignment
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.testTagsAsResourceId
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import kotlin.math.ceil
import kotlinx.coroutines.flow.collect
import org.adaptivedpi.android.designsystem.Spacing

private val paneBase = 320.dp
private val paneGrowth = 64.dp
private val regularPanel = 360.dp
private val shortHeight = 480.dp
private val railShortStart = 520.dp
private val railStart = 640.dp
private val railWidth = 96.dp
private val touchTarget = 48.dp

// Вычисляется из текущих ограничений. Не сохранять в Bundle.
internal fun paneMinimum(fontScale: Float): Dp =
    paneBase + ceil((fontScale - 1f).coerceAtLeast(0f) * paneGrowth.value).dp

internal fun useRail(width: Dp, height: Dp): Boolean =
    width >= if (height < shortHeight) railShortStart else railStart

internal fun fitsPair(remaining: Dp, fontScale: Float): Boolean =
    remaining >= paneMinimum(fontScale) * 2f + Spacing.lg

@Composable
internal fun WindowFrame(
    screen: Screen,
    navigate: (Screen) -> Unit,
    body: @Composable BoxScope.(canPair: Boolean) -> Unit,
) {
    BoxWithConstraints(Modifier.fillMaxSize()) {
        val rail = useRail(maxWidth, maxHeight)
        Scaffold(
            bottomBar = {
                if (!rail) NavigationBar(Modifier.testTag("adaptive-bottom-navigation")) {
                    for (item in navigationItems) {
                        NavigationBarItem(
                            selected = screen.tab() == item.screen,
                            onClick = { navigate(item.screen) },
                            modifier = Modifier.diagnosticsNavigation(item.screen),
                            icon = { Icon(painterResource(item.icon), contentDescription = null) },
                            label = { Text(stringResource(item.label), textAlign = TextAlign.Center) },
                        )
                    }
                }
            },
        ) { insets ->
            Row(Modifier.fillMaxSize().padding(insets)) {
                if (rail) {
                    Surface(
                        modifier = Modifier.width(railWidth).fillMaxHeight().testTag("adaptive-rail-navigation"),
                        color = MaterialTheme.colorScheme.surfaceContainer,
                    ) {
                        Column(
                            modifier = Modifier.verticalScroll(rememberScrollState())
                                .selectableGroup().padding(vertical = Spacing.lg),
                            verticalArrangement = Arrangement.spacedBy(Spacing.sm),
                        ) {
                            for (item in navigationItems) {
                                val active = screen.tab() == item.screen
                                Surface(
                                    shape = MaterialTheme.shapes.medium,
                                    color = if (active) MaterialTheme.colorScheme.secondaryContainer
                                        else MaterialTheme.colorScheme.surfaceContainer,
                                    contentColor = if (active) MaterialTheme.colorScheme.onSecondaryContainer
                                        else MaterialTheme.colorScheme.onSurface,
                                ) {
                                    Column(
                                        modifier = Modifier.fillMaxWidth().heightIn(min = touchTarget)
                                            .diagnosticsNavigation(item.screen)
                                            .selectable(active, role = Role.Tab, onClick = { navigate(item.screen) })
                                            .padding(horizontal = Spacing.xs, vertical = Spacing.sm),
                                        horizontalAlignment = Alignment.CenterHorizontally,
                                    ) {
                                        Icon(painterResource(item.icon), contentDescription = null)
                                        Text(stringResource(item.label), style = MaterialTheme.typography.labelMedium, textAlign = TextAlign.Center)
                                    }
                                }
                            }
                        }
                    }
                }
                BoxWithConstraints(Modifier.weight(1f).fillMaxHeight(), contentAlignment = Alignment.TopCenter) {
                    val pair = rail && fitsPair(maxWidth, LocalDensity.current.fontScale)
                    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.TopCenter) { body(pair) }
                }
            }
        }
    }
}

@OptIn(ExperimentalComposeUiApi::class)
private fun Modifier.diagnosticsNavigation(screen: Screen): Modifier =
    if (screen == Screen.Diagnostics) {
        testTag("diagnostics-navigation").semantics { testTagsAsResourceId = true }
    } else {
        this
    }

// Один и тот же вызов primary на обеих ширинах. Внутри каждой панели ровно один
// владелец вертикальной прокрутки страницы. Ограниченный по высоте LazyColumn остаётся внутри него.
@Composable
internal fun PaneRow(
    pair: Boolean,
    primary: @Composable () -> Unit,
    secondary: @Composable () -> Unit,
) {
    Row(
        modifier = Modifier.fillMaxSize(),
        horizontalArrangement = Arrangement.spacedBy(Spacing.lg),
    ) {
        Box(Modifier.weight(1f).fillMaxHeight(), contentAlignment = Alignment.TopCenter) { primary() }
        if (pair) {
            Box(Modifier.weight(1f).fillMaxHeight(), contentAlignment = Alignment.TopCenter) { secondary() }
        }
    }
}

@Composable
internal fun ContentColumn(
    scroll: ScrollState,
    content: @Composable ColumnScope.() -> Unit,
) {
    BoxWithConstraints(Modifier.widthIn(max = Spacing.contentMaxWidth).fillMaxWidth()) {
        val pad = if (maxWidth < regularPanel) Spacing.md else Spacing.xxl
        Column(
            modifier = Modifier.fillMaxWidth().verticalScroll(scroll).padding(pad),
            verticalArrangement = Arrangement.spacedBy(Spacing.lg),
            content = content,
        )
    }
}

// Для аварийной плашки и группы переходов. Внутри одного места вызова
// movableContentOf сохраняет локальное состояние при переносе между родителями.
@Composable
internal fun InlineOrSide(
    pair: Boolean,
    pageScroll: ScrollState,
    sideScroll: ScrollState,
    before: @Composable ColumnScope.() -> Unit,
    movable: @Composable () -> Unit,
    after: @Composable ColumnScope.() -> Unit,
) {
    val move = remember { movableContentOf<@Composable () -> Unit> { block -> block() } }
    PreserveScrollEnd(pageScroll)
    PreserveScrollEnd(sideScroll)
    PaneRow(
        pair = pair,
        primary = {
            ContentColumn(pageScroll) {
                before()
                if (!pair) move(movable)
                after()
            }
        },
        secondary = { ContentColumn(sideScroll) { move(movable) } },
    )
}

// Промежуточная высота без прокрутки не отменяет привязку к концу.
// При уменьшении диапазона сохраняем исходную позицию до следующего движения пользователя.
internal class ScrollAnchor {
    private var previousMax = Int.MAX_VALUE
    private var requested = 0
    private var atEnd = false
    private var autoOffset: Int? = null

    fun update(limit: Int, offset: Int, moving: Boolean): Int {
        if (limit == Int.MAX_VALUE) return offset
        val resized = limit != previousMax && previousMax != Int.MAX_VALUE
        previousMax = limit
        if (limit == 0) return offset
        if (resized && !moving) {
            val target = if (atEnd) limit else requested.coerceAtMost(limit)
            autoOffset = target.takeIf { it != offset }
            return target
        }
        if (offset == autoOffset) {
            autoOffset = null
            return offset
        }
        autoOffset = null
        requested = offset
        atEnd = offset >= limit
        return offset
    }
}

@Composable
internal fun PreserveScrollEnd(scroll: ScrollState) {
    LaunchedEffect(scroll) {
        val anchor = ScrollAnchor()
        snapshotFlow { scroll.maxValue to scroll.value }.collect { (limit, offset) ->
            val target = anchor.update(limit, offset, scroll.isScrollInProgress)
            if (target != offset) scroll.scrollTo(target)
        }
    }
}

@Composable
internal fun HomePanes(
    canPair: Boolean,
    hasNotice: Boolean,
    title: String,
    notice: @Composable () -> Unit,
    home: @Composable ColumnScope.() -> Unit,
) {
    InlineOrSide(
        pair = canPair && hasNotice,
        pageScroll = rememberScrollState(),
        sideScroll = rememberScrollState(),
        before = {
            Text(title, Modifier.semantics { heading() }, style = MaterialTheme.typography.headlineMedium)
        },
        movable = notice,
        after = home,
    )
}

// Подразделы настроек. Поля и кнопка возврата всегда в одном месте композиции.
// Левая колонка на широком окне содержит только переходы и не дублирует форму.
@Composable
internal fun SettingsChild(
    pair: Boolean,
    links: @Composable () -> Unit,
    child: @Composable ColumnScope.() -> Unit,
) {
    val childScroll = rememberScrollState()
    PreserveScrollEnd(childScroll)
    val linksScroll = rememberScrollState()
    PreserveScrollEnd(linksScroll)
    Row(Modifier.fillMaxSize(), horizontalArrangement = Arrangement.spacedBy(Spacing.lg)) {
        if (pair) {
            Box(Modifier.weight(1f).fillMaxHeight(), contentAlignment = Alignment.TopCenter) {
                ContentColumn(linksScroll) { links() }
            }
        }
        Box(Modifier.weight(1f).fillMaxHeight(), contentAlignment = Alignment.TopCenter) {
            ContentColumn(childScroll, child)
        }
    }
}
