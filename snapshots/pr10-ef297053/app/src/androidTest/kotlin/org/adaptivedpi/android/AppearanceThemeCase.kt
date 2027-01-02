package org.adaptivedpi.android

import android.os.Bundle
import org.adaptivedpi.android.designsystem.ThemeMode

internal enum class SystemTheme { LIGHT, DARK }

internal class FirstAppearanceReturn<A : Any>(private val origin: A, private val taskId: Int) {
    private var stopped = false
    private var firstResume: Pair<A, SystemTheme?>? = null

    fun stopped(activity: A, changingConfigurations: Boolean) {
        if (activity === origin && !changingConfigurations) stopped = true
    }

    fun resumed(activity: A, task: Int, system: SystemTheme?) {
        if (stopped && task == taskId && firstResume == null) firstResume = activity to system
    }

    fun matches(activity: A, expectedSystem: SystemTheme): Boolean =
        firstResume?.let { it.first === activity && it.second == expectedSystem } == true
}
internal enum class ThemeTransition(val id: String) {
    COLD("cold-persisted"), FIRST_LAUNCH("first-launch"), IN_APP("in-app-selection"),
    OS_CHANGE("os-mode-change"), RETURN("return-from-background"), RECREATE("recreate"), SURFACES("surfaces"),
}
internal enum class AppearanceSurface(val id: String, val isDialog: Boolean = false) {
    HOME("home"), DIAGNOSTICS("diagnostics"), SETTINGS("settings"), DEVELOPER("developer"), ABOUT("about"),
    DIAGNOSTIC_ERROR_DIALOG("diagnostic-error-dialog", true), CLEAR_LOGS_DIALOG("clear-logs-dialog", true),
}
internal enum class AppearanceNavigation(val mode: Int) { THREE_BUTTON(0), GESTURAL(2) }

internal data class ThemeCase(
    val mode: ThemeMode,
    val initialMode: ThemeMode,
    val transition: ThemeTransition,
    val vector: String,
    val osBefore: SystemTheme,
    val osAfter: SystemTheme,
    val navigation: AppearanceNavigation,
    val surface: AppearanceSurface,
) {
    companion object {
        fun read(arguments: Bundle): ThemeCase? {
            val scenario = arguments.getString("hostedAppearanceScenario")
            val vector = arguments.getString("hostedAppearanceVector")
            val navigation = arguments.getString("hostedAppearanceNavigation")
            val surface = arguments.getString("hostedAppearanceSurface")
            if (listOf(scenario, vector, navigation, surface).all { it == null }) return null
            return choose(checkNotNull(scenario), checkNotNull(vector), checkNotNull(navigation), checkNotNull(surface))
        }

        fun choose(scenario: String, vector: String, navigation: String, surface: String): ThemeCase {
            val transition = ThemeTransition.entries.single { it.id == scenario }
            val target = AppearanceSurface.entries.single { it.id == surface }
            val nav = AppearanceNavigation.valueOf(navigation)
            val vectors = when (transition) {
                ThemeTransition.COLD, ThemeTransition.RECREATE, ThemeTransition.SURFACES -> persisted
                ThemeTransition.FIRST_LAUNCH -> persisted.filterValues { it.before == ThemeMode.System }
                ThemeTransition.IN_APP -> inApp
                ThemeTransition.OS_CHANGE, ThemeTransition.RETURN -> systemTransitions
            }
            when (transition) {
                ThemeTransition.IN_APP -> check(target == AppearanceSurface.SETTINGS)
                ThemeTransition.SURFACES -> Unit
                else -> check(target == AppearanceSurface.HOME)
            }
            val choice = vectors.getValue(vector)
            return ThemeCase(choice.after, choice.before, transition, vector, choice.osBefore, choice.osAfter, nav, target)
        }

        private data class Vector(
            val before: ThemeMode,
            val after: ThemeMode,
            val osBefore: SystemTheme,
            val osAfter: SystemTheme = osBefore,
        )

        private val persisted = mapOf(
            "light-on-dark" to Vector(ThemeMode.Light, ThemeMode.Light, SystemTheme.DARK),
            "dark-on-light" to Vector(ThemeMode.Dark, ThemeMode.Dark, SystemTheme.LIGHT),
            "system-light" to Vector(ThemeMode.System, ThemeMode.System, SystemTheme.LIGHT),
            "system-dark" to Vector(ThemeMode.System, ThemeMode.System, SystemTheme.DARK),
        )
        private val inApp = mapOf(
            "light-to-dark" to Vector(ThemeMode.Light, ThemeMode.Dark, SystemTheme.LIGHT),
            "dark-to-system" to Vector(ThemeMode.Dark, ThemeMode.System, SystemTheme.DARK),
            "system-to-light" to Vector(ThemeMode.System, ThemeMode.Light, SystemTheme.DARK),
        )
        private val systemTransitions = mapOf(
            "system-to-dark" to Vector(ThemeMode.System, ThemeMode.System, SystemTheme.LIGHT, SystemTheme.DARK),
            "system-to-light" to Vector(ThemeMode.System, ThemeMode.System, SystemTheme.DARK, SystemTheme.LIGHT),
            "light-ignores-dark" to Vector(ThemeMode.Light, ThemeMode.Light, SystemTheme.LIGHT, SystemTheme.DARK),
            "dark-ignores-light" to Vector(ThemeMode.Dark, ThemeMode.Dark, SystemTheme.DARK, SystemTheme.LIGHT),
        )
    }
}
