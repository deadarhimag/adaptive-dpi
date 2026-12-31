package org.adaptivedpi.android

import android.content.SharedPreferences
import androidx.annotation.MainThread
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.adaptivedpi.android.designsystem.Appearance
import org.adaptivedpi.android.designsystem.Palette
import org.adaptivedpi.android.designsystem.ThemeMode

internal data class AppearanceState(
    val value: Appearance = Appearance(),
    val readFailed: Boolean = false,
    val saving: Boolean = false,
    val writeFailed: Boolean = false,
)

/** Один владелец настроек на процесс приложения. Запись переживает пересоздание Activity. */
internal class AppSettings(
    private val preferences: SharedPreferences,
    private val onThemeWriteFailed: () -> Unit,
) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val writes = Mutex()
    private var confirmedAppearance = readAppearance()
    private var requestedAppearance = confirmedAppearance
    private val currentAppearance = MutableStateFlow(confirmedAppearance.toState())
    val appearance = currentAppearance.asStateFlow()
    // Совместимый поток режима для существующих наблюдателей.
    private val currentTheme = MutableStateFlow(currentAppearance.value.value.mode)
    val theme = currentTheme.asStateFlow()
    private var latestThemeRequest = 0L

    @MainThread
    fun saveTheme(mode: ThemeMode): Job = changeAppearance(THEME, mode.name)

    @MainThread
    fun savePalette(palette: Palette): Job = changeAppearance(PALETTE, palette.id)

    @MainThread
    fun saveBlackInDark(blackInDark: Boolean): Job = changeAppearance(BLACK_IN_DARK, blackInDark)

    @MainThread
    fun retryAppearanceRead(): Job = retryAppearanceRead(reportWriteFailure = false)

    private fun retryAppearanceRead(reportWriteFailure: Boolean): Job = scope.launch {
        writes.withLock {
            if (!currentAppearance.value.readFailed) return@withLock
            val loaded = withContext(Dispatchers.IO) { readAppearance() }
            if (loaded != null) {
                confirmedAppearance = loaded
                requestedAppearance = loaded
                showAppearance(loaded.toState())
            } else if (reportWriteFailure) {
                onThemeWriteFailed()
            }
        }
    }

    private fun changeAppearance(key: String, choice: Any): Job {
        if (currentAppearance.value.readFailed) return retryAppearanceRead(reportWriteFailure = true)
        val candidate = checkNotNull(requestedAppearance).withChoice(key, choice)
        val request = ++latestThemeRequest
        requestedAppearance = candidate
        showAppearance(AppearanceState(candidate.value, saving = true))
        return scope.launch {
            writes.withLock {
                val previous = checkNotNull(confirmedAppearance)
                val saved = withContext(Dispatchers.IO) { persistAppearance(candidate, previous) }
                val confirmed = if (saved) candidate else previous
                if (saved) confirmedAppearance = candidate
                if (request == latestThemeRequest) {
                    requestedAppearance = confirmed
                    showAppearance(confirmed.toState(writeFailed = !saved))
                    if (!saved) onThemeWriteFailed()
                }
            }
        }
    }

    private fun showAppearance(state: AppearanceState) {
        currentAppearance.value = state
        currentTheme.value = state.value.mode
    }

    private fun readSettings(): Map<String, *>? = try {
        preferences.all
    } catch (_: RuntimeException) {
        null
    }

    private fun readAppearance(): AppearanceSnapshot? {
        val stored = readSettings() ?: return null
        return AppearanceSnapshot(buildMap {
            for (key in APPEARANCE_KEYS) {
                val value = stored[key] ?: continue
                put(key, if (value is Set<*>) value.toSet() else value)
            }
        })
    }

    private fun AppearanceSnapshot?.toState(writeFailed: Boolean = false): AppearanceState =
        if (this == null) AppearanceState(readFailed = true)
        else AppearanceState(value, writeFailed = writeFailed)

    private class AppearanceSnapshot(private val stored: Map<String, Any>) {
        val value: Appearance
            get() {
                val mode = ThemeMode.entries.firstOrNull { it.name == stored[THEME] } ?: ThemeMode.System
                val palette = Palette.entries.firstOrNull { it.id == stored[PALETTE] } ?: Palette.Classic
                return Appearance(mode, palette, stored[BLACK_IN_DARK] as? Boolean ?: false)
            }

        fun withChoice(key: String, choice: Any): AppearanceSnapshot {
            val appearance = value
            val defaults = mapOf(
                THEME to appearance.mode.name,
                PALETTE to appearance.palette.id,
                BLACK_IN_DARK to appearance.blackInDark,
            )
            // Заполняем отсутствующие поля, сохраняя исходные значения полей без явного выбора.
            return AppearanceSnapshot(defaults + stored + (key to choice))
        }

        fun writeTo(editor: SharedPreferences.Editor): SharedPreferences.Editor {
            for (key in APPEARANCE_KEYS) {
                when (val value = stored[key]) {
                    is String -> editor.putString(key, value)
                    is Boolean -> editor.putBoolean(key, value)
                    is Int -> editor.putInt(key, value)
                    is Long -> editor.putLong(key, value)
                    is Float -> editor.putFloat(key, value)
                    is Set<*> -> editor.putStringSet(key, value.filterIsInstance<String>().toSet())
                    else -> editor.remove(key)
                }
            }
            return editor
        }
    }

    private fun persistAppearance(candidate: AppearanceSnapshot, previous: AppearanceSnapshot): Boolean {
        val saved = try {
            candidate.writeTo(preferences.edit()).commit()
        } catch (_: RuntimeException) {
            false
        }
        if (!saved) {
            // Неудачный commit может изменить карту в памяти. Восстанавливаем подтверждённый снимок.
            try {
                previous.writeTo(preferences.edit()).apply()
            } catch (_: RuntimeException) {
                // Постоянная запись компенсации не подтверждена. Интерфейс использует подтверждённый снимок.
            }
        }
        return saved
    }

    companion object {
        const val FILE_NAME = "settings"
        private const val THEME = "theme"
        private const val PALETTE = "appearance_palette"
        private const val BLACK_IN_DARK = "appearance_black_in_dark"
        private val APPEARANCE_KEYS = listOf(THEME, PALETTE, BLACK_IN_DARK)
    }
}
