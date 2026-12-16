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
import org.adaptivedpi.android.designsystem.ThemeMode

/** Один владелец настроек на процесс приложения. Запись переживает пересоздание Activity. */
internal class AppSettings(
    private val preferences: SharedPreferences,
    private val onThemeWriteFailed: () -> Unit,
    private val onNotificationStorageFailed: () -> Unit,
) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val writes = Mutex()
    private val currentTheme = MutableStateFlow(
        (readSettings()?.get(THEME) as? String).let { stored ->
            ThemeMode.entries.firstOrNull { it.name == stored } ?: ThemeMode.System
        },
    )
    val theme = currentTheme.asStateFlow()
    private var confirmedTheme = currentTheme.value
    private var latestThemeRequest = 0L
    private var notificationLaunched = false

    @MainThread
    fun saveTheme(mode: ThemeMode): Job {
        val request = ++latestThemeRequest
        currentTheme.value = mode
        return scope.launch {
            writes.withLock {
                val saved = withContext(Dispatchers.IO) { persistTheme(mode) }
                if (saved) {
                    confirmedTheme = mode
                } else if (request == latestThemeRequest) {
                    currentTheme.value = confirmedTheme
                    onThemeWriteFailed()
                }
            }
        }
    }

    private fun readSettings(): Map<String, *>? = try {
        preferences.all
    } catch (_: RuntimeException) {
        null
    }

    private fun persistTheme(mode: ThemeMode): Boolean {
        val settings = readSettings() ?: return false
        val previous = settings[THEME]
        val saved = try {
            preferences.edit().putString(THEME, mode.name).commit()
        } catch (_: RuntimeException) {
            false
        }
        if (!saved) {
            // commit обновляет память даже при false. Вернуть только затронутый ключ.
            try {
                val editor = preferences.edit()
                when (previous) {
                    is String -> editor.putString(THEME, previous)
                    is Boolean -> editor.putBoolean(THEME, previous)
                    is Int -> editor.putInt(THEME, previous)
                    is Long -> editor.putLong(THEME, previous)
                    is Float -> editor.putFloat(THEME, previous)
                    is Set<*> -> editor.putStringSet(THEME, previous.filterIsInstance<String>().toSet())
                    else -> editor.remove(THEME)
                }.apply()
            } catch (_: RuntimeException) {
                // На диске остаётся неопределённый результат. В UI вернётся подтверждённая тема.
            }
        }
        return saved
    }

    /** Отметка говорит только о вызове Android, фактическое разрешение проверяет Activity. */
    @MainThread
    fun requestNotificationsOnce(launch: () -> Unit): Job? {
        if (notificationLaunched) return null
        val settings = readSettings()
        if (settings == null) {
            onNotificationStorageFailed()
            return null
        }
        if (settings[NOTIFICATION_REQUESTED] == true) return null
        launch()
        notificationLaunched = true
        return scope.launch {
            writes.withLock {
                val saved = withContext(Dispatchers.IO) {
                    try {
                        preferences.edit().putBoolean(NOTIFICATION_REQUESTED, true).commit()
                    } catch (_: RuntimeException) {
                        false
                    }
                }
                if (!saved) onNotificationStorageFailed()
            }
        }
    }

    companion object {
        const val FILE_NAME = "settings"
        private const val THEME = "theme"
        private const val NOTIFICATION_REQUESTED = "notification_requested"
    }
}
