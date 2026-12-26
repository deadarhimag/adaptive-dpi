package org.adaptivedpi.android.designsystem

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.ColorScheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Shapes
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.ReadOnlyComposable
import androidx.compose.runtime.remember
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.dp

enum class ThemeMode { System, Light, Dark }

enum class Palette(val id: String) {
    Classic("classic"),
    Ocean("ocean"),
    Lavender("lavender"),
    Graphite("graphite"),
    Amber("amber"),
}

@Immutable
data class Appearance(
    val mode: ThemeMode = ThemeMode.System,
    val palette: Palette = Palette.Classic,
    val blackInDark: Boolean = false,
)

fun ThemeMode.isDark(systemDark: Boolean): Boolean = when (this) {
    ThemeMode.System -> systemDark
    ThemeMode.Light -> false
    ThemeMode.Dark -> true
}

private val classicLight = lightColorScheme(
    primary = Color(0xFF0C6256),
    onPrimary = Color(0xFFFFFFFF),
    primaryContainer = Color(0xFFB0F0DF),
    onPrimaryContainer = Color(0xFF07382F),
    secondary = Color(0xFF405F57),
    secondaryContainer = Color(0xFFD6E9E2),
    onSecondaryContainer = Color(0xFF223C35),
    surface = Color(0xFFF6FAF8),
    surfaceContainerLow = Color(0xFFF0F5F2),
    surfaceContainer = Color(0xFFEAF1ED),
    onSurface = Color(0xFF15221E),
    onSurfaceVariant = Color(0xFF465651),
    outline = Color(0xFF6F807A),
    error = Color(0xFFB3261E),
    onError = Color(0xFFFFFFFF),
    errorContainer = Color(0xFFF9DEDC),
    onErrorContainer = Color(0xFF410E0B),
)

private val classicDark = darkColorScheme(
    primary = Color(0xFF8DD6C6),
    onPrimary = Color(0xFF00382F),
    primaryContainer = Color(0xFF164D43),
    onPrimaryContainer = Color(0xFFC1F2E5),
    secondary = Color(0xFFB0CEC4),
    secondaryContainer = Color(0xFF304943),
    onSecondaryContainer = Color(0xFFDAEEE7),
    surface = Color(0xFF101916),
    surfaceContainerLow = Color(0xFF18231F),
    surfaceContainer = Color(0xFF202D28),
    onSurface = Color(0xFFE1ECE6),
    onSurfaceVariant = Color(0xFFB3C6BD),
    outline = Color(0xFF8CA097),
    error = Color(0xFFFFB4AB),
    onError = Color(0xFF690005),
    errorContainer = Color(0xFF8C1D18),
    onErrorContainer = Color(0xFFF9DEDC),
)

private val oceanLight = lightColorScheme(
    primary = Color(0xFF075BA8),
    onPrimary = Color(0xFFFFFFFF),
    primaryContainer = Color(0xFFCBE6FF),
    onPrimaryContainer = Color(0xFF002F55),
    secondary = Color(0xFF345779),
    secondaryContainer = Color(0xFFD8E9FA),
    onSecondaryContainer = Color(0xFF143650),
    surface = Color(0xFFF4F9FF),
    surfaceContainerLow = Color(0xFFEAF3FF),
    surfaceContainer = Color(0xFFE0EDFB),
    onSurface = Color(0xFF101F31),
    onSurfaceVariant = Color(0xFF405469),
    outline = Color(0xFF64788D),
    error = Color(0xFFB3261E),
    onError = Color(0xFFFFFFFF),
    errorContainer = Color(0xFFF9DEDC),
    onErrorContainer = Color(0xFF410E0B),
)

private val oceanDark = darkColorScheme(
    primary = Color(0xFF92CBFF),
    onPrimary = Color(0xFF003258),
    primaryContainer = Color(0xFF104978),
    onPrimaryContainer = Color(0xFFCBEAFF),
    secondary = Color(0xFFB3CEE9),
    secondaryContainer = Color(0xFF253F59),
    onSecondaryContainer = Color(0xFFD5EAFF),
    surface = Color(0xFF0B1521),
    surfaceContainerLow = Color(0xFF111F30),
    surfaceContainer = Color(0xFF192C42),
    onSurface = Color(0xFFE2EFFF),
    onSurfaceVariant = Color(0xFFAFC5DE),
    outline = Color(0xFF829CB6),
    error = Color(0xFFFFB4AB),
    onError = Color(0xFF690005),
    errorContainer = Color(0xFF8C1D18),
    onErrorContainer = Color(0xFFF9DEDC),
)

private val lavenderLight = lightColorScheme(
    primary = Color(0xFF6840AB),
    onPrimary = Color(0xFFFFFFFF),
    primaryContainer = Color(0xFFE9DAFF),
    onPrimaryContainer = Color(0xFF381568),
    secondary = Color(0xFF574575),
    secondaryContainer = Color(0xFFEADBFA),
    onSecondaryContainer = Color(0xFF39294E),
    surface = Color(0xFFFBF7FF),
    surfaceContainerLow = Color(0xFFF6F0FF),
    surfaceContainer = Color(0xFFEFE6FC),
    onSurface = Color(0xFF251B35),
    onSurfaceVariant = Color(0xFF56496A),
    outline = Color(0xFF80728E),
    error = Color(0xFFB3261E),
    onError = Color(0xFFFFFFFF),
    errorContainer = Color(0xFFF9DEDC),
    onErrorContainer = Color(0xFF410E0B),
)

private val lavenderDark = darkColorScheme(
    primary = Color(0xFFD1B4FF),
    onPrimary = Color(0xFF38156B),
    primaryContainer = Color(0xFF503176),
    onPrimaryContainer = Color(0xFFEEDFFF),
    secondary = Color(0xFFD5C4EB),
    secondaryContainer = Color(0xFF483659),
    onSecondaryContainer = Color(0xFFEFE0FD),
    surface = Color(0xFF19131F),
    surfaceContainerLow = Color(0xFF231B30),
    surfaceContainer = Color(0xFF30253E),
    onSurface = Color(0xFFF3E9FF),
    onSurfaceVariant = Color(0xFFCCBDDB),
    outline = Color(0xFFA393B4),
    error = Color(0xFFFFB4AB),
    onError = Color(0xFF690005),
    errorContainer = Color(0xFF8C1D18),
    onErrorContainer = Color(0xFFF9DEDC),
)

private val graphiteLight = lightColorScheme(
    primary = Color(0xFF38414D),
    onPrimary = Color(0xFFFFFFFF),
    primaryContainer = Color(0xFFDAE1E9),
    onPrimaryContainer = Color(0xFF1B2530),
    secondary = Color(0xFF474F59),
    secondaryContainer = Color(0xFFE1E5E9),
    onSecondaryContainer = Color(0xFF292D34),
    surface = Color(0xFFFAFBFC),
    surfaceContainerLow = Color(0xFFF2F4F6),
    surfaceContainer = Color(0xFFE9ECF0),
    onSurface = Color(0xFF191D22),
    onSurfaceVariant = Color(0xFF4E555D),
    outline = Color(0xFF727880),
    error = Color(0xFFB3261E),
    onError = Color(0xFFFFFFFF),
    errorContainer = Color(0xFFF9DEDC),
    onErrorContainer = Color(0xFF410E0B),
)

private val graphiteDark = darkColorScheme(
    primary = Color(0xFFD0D8E1),
    onPrimary = Color(0xFF222931),
    primaryContainer = Color(0xFF414B57),
    onPrimaryContainer = Color(0xFFEAF0F7),
    secondary = Color(0xFFC3C9D0),
    secondaryContainer = Color(0xFF393F46),
    onSecondaryContainer = Color(0xFFE5E9EF),
    surface = Color(0xFF151619),
    surfaceContainerLow = Color(0xFF1E2023),
    surfaceContainer = Color(0xFF282B2F),
    onSurface = Color(0xFFEEEFF1),
    onSurfaceVariant = Color(0xFFC1C6CE),
    outline = Color(0xFF959BA1),
    error = Color(0xFFFFB4AB),
    onError = Color(0xFF690005),
    errorContainer = Color(0xFF8C1D18),
    onErrorContainer = Color(0xFFF9DEDC),
)

private val amberLight = lightColorScheme(
    primary = Color(0xFF943908),
    onPrimary = Color(0xFFFFFFFF),
    primaryContainer = Color(0xFFFFDCC3),
    onPrimaryContainer = Color(0xFF501B00),
    secondary = Color(0xFF774933),
    secondaryContainer = Color(0xFFF5E2D4),
    onSecondaryContainer = Color(0xFF4F3021),
    surface = Color(0xFFFFF8F2),
    surfaceContainerLow = Color(0xFFFCF0E5),
    surfaceContainer = Color(0xFFF8E8D9),
    onSurface = Color(0xFF2F1E17),
    onSurfaceVariant = Color(0xFF664C3E),
    outline = Color(0xFF8D7466),
    error = Color(0xFFB3261E),
    onError = Color(0xFFFFFFFF),
    errorContainer = Color(0xFFF9DEDC),
    onErrorContainer = Color(0xFF410E0B),
)

private val amberDark = darkColorScheme(
    primary = Color(0xFFFFAA76),
    onPrimary = Color(0xFF542000),
    primaryContainer = Color(0xFF743411),
    onPrimaryContainer = Color(0xFFFFE1CE),
    secondary = Color(0xFFE7C1A9),
    secondaryContainer = Color(0xFF54392B),
    onSecondaryContainer = Color(0xFFFFE8DB),
    surface = Color(0xFF1E150F),
    surfaceContainerLow = Color(0xFF2B1E16),
    surfaceContainer = Color(0xFF38271E),
    onSurface = Color(0xFFFFF0E7),
    onSurfaceVariant = Color(0xFFD9BDAE),
    outline = Color(0xFFB39686),
    error = Color(0xFFFFB4AB),
    onError = Color(0xFF690005),
    errorContainer = Color(0xFF8C1D18),
    onErrorContainer = Color(0xFFF9DEDC),
)

private fun paletteColors(palette: Palette, dark: Boolean): ColorScheme = when (palette) {
    Palette.Classic -> if (dark) classicDark else classicLight
    Palette.Ocean -> if (dark) oceanDark else oceanLight
    Palette.Lavender -> if (dark) lavenderDark else lavenderLight
    Palette.Graphite -> if (dark) graphiteDark else graphiteLight
    Palette.Amber -> if (dark) amberDark else amberLight
}

private fun appearanceColors(palette: Palette, dark: Boolean, blackInDark: Boolean): ColorScheme {
    val colors = paletteColors(palette, dark)
    val background = if (dark && blackInDark) Color.Black else colors.surface
    // Общие поверхности и элементы Material 3 используют оттенки выбранной палитры.
    return colors.copy(
        background = background,
        onBackground = colors.onSurface,
        surface = background,
        surfaceDim = background,
        surfaceBright = colors.surfaceContainerLow,
        surfaceContainerLowest = background,
        surfaceContainerHigh = colors.surfaceContainer,
        surfaceContainerHighest = colors.surfaceContainer,
        surfaceVariant = colors.surfaceContainer,
        surfaceTint = colors.primary,
        outlineVariant = colors.outline,
        onSecondary = colors.onPrimary,
        tertiary = colors.secondary,
        onTertiary = colors.onPrimary,
        tertiaryContainer = colors.secondaryContainer,
        onTertiaryContainer = colors.onSecondaryContainer,
        inverseSurface = colors.onSurface,
        inverseOnSurface = colors.surface,
        inversePrimary = paletteColors(palette, !dark).primary,
    )
}

/** Смысловые цвета состояния: «работает», «чиню», «не помочь». Ошибка - `colorScheme.error`. */
@Immutable
class StatusColors(
    val working: Color,
    val onWorking: Color,
    val workingContainer: Color,
    val onWorkingContainer: Color,
    val fixing: Color,
    val onFixing: Color,
    val fixingContainer: Color,
    val onFixingContainer: Color,
    val unavailable: Color,
    val onUnavailable: Color,
    val unavailableContainer: Color,
    val onUnavailableContainer: Color,
)

private val lightStatusColors = StatusColors(
    working = Color(0xFF1E6B3A),
    onWorking = Color.White,
    workingContainer = Color(0xFFC6EFCF),
    onWorkingContainer = Color(0xFF0A3A1B),
    fixing = Color(0xFF7A5900),
    onFixing = Color.White,
    fixingContainer = Color(0xFFFFE08A),
    onFixingContainer = Color(0xFF3F2E00),
    unavailable = Color(0xFF5F6663),
    onUnavailable = Color.White,
    unavailableContainer = Color(0xFFE1E5E3),
    onUnavailableContainer = Color(0xFF2B312F),
)

private val darkStatusColors = StatusColors(
    working = Color(0xFF8FD9A3),
    onWorking = Color(0xFF00391B),
    workingContainer = Color(0xFF1F5130),
    onWorkingContainer = Color(0xFFAEF2BF),
    fixing = Color(0xFFEBC15B),
    onFixing = Color(0xFF3F2E00),
    fixingContainer = Color(0xFF5A4300),
    onFixingContainer = Color(0xFFFFE08A),
    unavailable = Color(0xFFB7BEBB),
    onUnavailable = Color(0xFF2B312F),
    unavailableContainer = Color(0xFF3A413E),
    onUnavailableContainer = Color(0xFFDDE3E0),
)

private val LocalStatusColors = staticCompositionLocalOf { lightStatusColors }

object AdaptiveDpiTheme {
    /** Цвет фона окна до создания композиции. */
    fun windowBackground(appearance: Appearance, systemDark: Boolean): Color =
        appearanceColors(appearance.palette, appearance.mode.isDark(systemDark), appearance.blackInDark).background

    val statusColors: StatusColors
        @Composable
        @ReadOnlyComposable
        get() = LocalStatusColors.current
}

private val shapes = Shapes(
    small = RoundedCornerShape(10.dp),
    medium = RoundedCornerShape(16.dp),
    large = RoundedCornerShape(24.dp),
)

@Composable
fun AdaptiveDpiTheme(mode: ThemeMode, content: @Composable () -> Unit) {
    AdaptiveDpiTheme(Appearance(mode), content)
}

@Composable
fun AdaptiveDpiTheme(appearance: Appearance, content: @Composable () -> Unit) {
    val darkTheme = appearance.mode.isDark(isSystemInDarkTheme())
    val colors = remember(appearance.palette, darkTheme, appearance.blackInDark) {
        appearanceColors(appearance.palette, darkTheme, appearance.blackInDark)
    }
    CompositionLocalProvider(LocalStatusColors provides if (darkTheme) darkStatusColors else lightStatusColors) {
        MaterialTheme(
            colorScheme = colors,
            shapes = shapes,
            content = content,
        )
    }
}
