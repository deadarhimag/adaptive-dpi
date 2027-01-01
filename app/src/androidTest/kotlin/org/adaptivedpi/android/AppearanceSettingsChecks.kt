package org.adaptivedpi.android

import android.content.Context
import android.content.SharedPreferences
import androidx.test.platform.app.InstrumentationRegistry
import kotlinx.coroutines.Job
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.adaptivedpi.android.designsystem.Appearance
import org.adaptivedpi.android.designsystem.Palette
import org.adaptivedpi.android.designsystem.ThemeMode
import org.adaptivedpi.android.designsystem.isDark
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger

internal object AppearanceSettingsChecks {
    // Этот запуск не читает и не очищает настройки настоящего экземпляра приложения.
    fun verify(context: Context) {
        val owner = context.applicationContext
        val name = "appearance-test-${UUID.randomUUID()}"
        val stored = owner.getSharedPreferences(name, Context.MODE_PRIVATE)
        try {
            AppearanceSettingsCases(stored).verify()
        } finally {
            owner.deleteSharedPreferences(name)
        }
    }
}

private class AppearanceSettingsCases(private val stored: SharedPreferences) {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()

    fun verify() {
        val cases = listOf(
            ::oldThemeAndMalformedAppearanceFieldsAreReadIndependently,
            ::themeChangePreservesUnknownPaletteUntilExplicitChoice,
            ::rapidChoicesPreviewImmediatelyAndRestoreTogether,
            ::newestFailureRestoresAllThemeFieldsAndPreservesUnrelatedSettings,
            ::intermediateFailureKeepsNewestPreviewAndConfirmation,
            ::failedFirstWriteRestoresAbsentAndMalformedFields,
            ::consecutiveFailedWritesRestoreConfirmedPaletteAfterFailedCompensation,
            ::unavailableReadIsRetriedBeforeAnyWrite,
            ::systemLightingChangesOnlyTheEffectiveMode,
        )
        for (case in cases) {
            assertTrue(stored.edit().clear().commit())
            case()
        }
    }

    private fun oldThemeAndMalformedAppearanceFieldsAreReadIndependently() {
        assertEquals(Appearance(), open().appearance.value.value)
        for (mode in ThemeMode.entries) {
            assertTrue(stored.edit().putString("theme", mode.name).commit())
            assertEquals(Appearance(mode), open().appearance.value.value)
        }
        assertTrue(stored.edit().putInt("theme", 7).putString(PALETTE, "lavender").putInt(BLACK, 1).commit())
        assertEquals(Appearance(ThemeMode.System, Palette.Lavender), open().appearance.value.value)
        assertTrue(stored.edit().putString("theme", "Dark").putString(PALETTE, "future").putBoolean(BLACK, true).commit())
        assertEquals(Appearance(ThemeMode.Dark, Palette.Classic, true), open().appearance.value.value)
        assertEquals("future", stored.all[PALETTE])
    }

    private fun themeChangePreservesUnknownPaletteUntilExplicitChoice() {
        assertTrue(stored.edit().putString("theme", "Light").putString(PALETTE, "future").commit())
        val owner = open()
        assertEquals(Appearance(ThemeMode.Light, Palette.Classic), owner.appearance.value.value)

        complete { owner.saveTheme(ThemeMode.Dark) }
        assertFalse(owner.appearance.value.writeFailed)
        assertEquals("Dark", stored.all["theme"])
        assertEquals("future", stored.all[PALETTE])

        val reopened = open()
        assertEquals(Appearance(ThemeMode.Dark, Palette.Classic), reopened.appearance.value.value)
        complete { reopened.savePalette(Palette.Classic) }
        assertFalse(reopened.appearance.value.writeFailed)
        assertEquals("classic", stored.all[PALETTE])
        assertEquals(Appearance(ThemeMode.Dark, Palette.Classic), open().appearance.value.value)
    }

    private fun rapidChoicesPreviewImmediatelyAndRestoreTogether() {
        assertTrue(stored.edit().putString("theme", "Light").putBoolean(UNRELATED, true).commit())
        val owner = open()
        complete {
            owner.savePalette(Palette.Ocean)
            assertEquals(Appearance(ThemeMode.Light, Palette.Ocean), owner.appearance.value.value)
            owner.saveBlackInDark(true)
            owner.saveTheme(ThemeMode.Dark).also {
                assertEquals(Appearance(ThemeMode.Dark, Palette.Ocean, true), owner.appearance.value.value)
                assertEquals(ThemeMode.Dark, owner.theme.value)
            }
        }
        val snapshot = open().appearance.value
        assertEquals(Appearance(ThemeMode.Dark, Palette.Ocean, true), snapshot.value)
        assertFalse(snapshot.saving)
        assertEquals(true, stored.all[UNRELATED])
    }

    private fun newestFailureRestoresAllThemeFieldsAndPreservesUnrelatedSettings() {
        assertTrue(stored.edit().putString("theme", "Dark").putBoolean(UNRELATED, true).commit())
        val faults = AtomicInteger()
        val owner = AppSettings(rejectWrites { it == 2 }, { faults.incrementAndGet() })
        complete {
            owner.savePalette(Palette.Graphite)
            owner.saveBlackInDark(true).also {
                assertEquals(Appearance(ThemeMode.Dark, Palette.Graphite, true), owner.appearance.value.value)
            }
        }
        val confirmed = Appearance(ThemeMode.Dark, Palette.Graphite)
        assertEquals(confirmed, owner.appearance.value.value)
        assertTrue(owner.appearance.value.writeFailed)
        assertEquals(confirmed, open().appearance.value.value)
        assertEquals(false, stored.all[BLACK])
        assertEquals(true, stored.all[UNRELATED])
        assertEquals(1, faults.get())
    }

    private fun intermediateFailureKeepsNewestPreviewAndConfirmation() {
        val faults = AtomicInteger()
        val choicesQueued = CountDownLatch(1)
        val owner = AppSettings(
            rejectWrites { attempt ->
                // Первый commit должен завершиться после постановки следующих запросов.
                if (attempt != 1) return@rejectWrites false
                choicesQueued.await()
                true
            },
            { faults.incrementAndGet() },
        )
        val expected = Appearance(ThemeMode.Light, Palette.Amber, true)
        complete {
            try {
                owner.savePalette(Palette.Amber)
                owner.saveBlackInDark(true)
                owner.saveTheme(ThemeMode.Light).also {
                    assertEquals(expected, owner.appearance.value.value)
                    assertTrue(owner.appearance.value.saving)
                }
            } finally {
                choicesQueued.countDown()
            }
        }
        assertEquals(expected, owner.appearance.value.value)
        assertEquals(expected, open().appearance.value.value)
        assertFalse(owner.appearance.value.writeFailed)
        assertEquals(0, faults.get())
    }

    private fun failedFirstWriteRestoresAbsentAndMalformedFields() {
        assertTrue(stored.edit().putInt(PALETTE, 17).putString(UNRELATED, "control").commit())
        val before = stored.all
        val owner = AppSettings(rejectWrites { true }, {})
        complete { owner.savePalette(Palette.Lavender) }
        assertEquals(Appearance(), owner.appearance.value.value)
        assertTrue(owner.appearance.value.writeFailed)
        assertEquals(before, stored.all)
    }

    private fun consecutiveFailedWritesRestoreConfirmedPaletteAfterFailedCompensation() {
        assertTrue(stored.edit().putString(PALETTE, "classic").putBoolean(UNRELATED, true).commit())
        val process = stored.all.toMutableMap()
        val attempts = AtomicInteger()
        val compensations = AtomicInteger()
        val faults = AtomicInteger()
        val splitStorage = object : SharedPreferences by stored {
            override fun getAll(): MutableMap<String, *> = process.toMutableMap()

            override fun edit(): SharedPreferences.Editor {
                val persistentEditor = stored.edit()
                val pending = mutableMapOf<String, Any?>()
                return object : SharedPreferences.Editor by persistentEditor {
                    override fun putString(key: String?, value: String?): SharedPreferences.Editor {
                        pending[checkNotNull(key)] = value
                        return this
                    }

                    override fun putBoolean(key: String?, value: Boolean): SharedPreferences.Editor {
                        pending[checkNotNull(key)] = value
                        return this
                    }

                    override fun remove(key: String?): SharedPreferences.Editor {
                        pending[checkNotNull(key)] = null
                        return this
                    }

                    override fun commit(): Boolean {
                        updateProcess()
                        attempts.incrementAndGet()
                        return false
                    }

                    override fun apply() {
                        check(compensations.incrementAndGet() != 1) { "first compensation failed" }
                        updateProcess()
                        for ((key, value) in pending) {
                            when (value) {
                                is String -> persistentEditor.putString(key, value)
                                is Boolean -> persistentEditor.putBoolean(key, value)
                                else -> persistentEditor.remove(key)
                            }
                        }
                        assertTrue(persistentEditor.commit())
                    }

                    private fun updateProcess() {
                        for ((key, value) in pending) {
                            if (value == null) process.remove(key) else process[key] = value
                        }
                    }
                }
            }
        }
        val owner = AppSettings(splitStorage, { faults.incrementAndGet() })
        complete { owner.savePalette(Palette.Ocean) }
        assertTrue(owner.appearance.value.writeFailed)
        assertEquals(Palette.Classic, owner.appearance.value.value.palette)
        assertEquals("ocean", process[PALETTE])
        assertEquals("classic", stored.all[PALETTE])

        complete {
            owner.savePalette(Palette.Amber).also {
                assertEquals(Palette.Amber, owner.appearance.value.value.palette)
            }
        }
        assertTrue(owner.appearance.value.writeFailed)
        assertEquals(Palette.Classic, owner.appearance.value.value.palette)
        assertEquals(Palette.Classic, open().appearance.value.value.palette)
        assertEquals("classic", process[PALETTE])
        assertFalse(stored.contains("theme"))
        assertFalse(stored.contains(BLACK))
        assertEquals(true, stored.all[UNRELATED])
        assertEquals(2, attempts.get())
        assertEquals(2, compensations.get())
        assertEquals(2, faults.get())
    }

    private fun unavailableReadIsRetriedBeforeAnyWrite() {
        assertTrue(stored.edit().putString("theme", "Dark").putString(PALETTE, "ocean").commit())
        val canRead = AtomicBoolean()
        val edits = AtomicInteger()
        val wrapped = object : SharedPreferences by stored {
            override fun getAll(): MutableMap<String, *> {
                check(canRead.get())
                return stored.all
            }

            override fun edit(): SharedPreferences.Editor {
                edits.incrementAndGet()
                return stored.edit()
            }
        }
        val owner = AppSettings(wrapped, {})
        assertTrue(owner.appearance.value.readFailed)
        complete { owner.savePalette(Palette.Graphite) }
        assertEquals(0, edits.get())
        canRead.set(true)
        complete { owner.retryAppearanceRead() }
        assertEquals(0, edits.get())
        assertEquals(Appearance(ThemeMode.Dark, Palette.Ocean), owner.appearance.value.value)
        assertFalse(owner.appearance.value.readFailed)
    }

    private fun systemLightingChangesOnlyTheEffectiveMode() {
        assertTrue(stored.edit().putString(PALETTE, "amber").putBoolean(BLACK, true).commit())
        val appearance = open().appearance.value.value
        assertFalse(appearance.mode.isDark(systemDark = false))
        assertTrue(appearance.mode.isDark(systemDark = true))
        assertFalse(ThemeMode.Light.isDark(systemDark = true))
        assertTrue(ThemeMode.Dark.isDark(systemDark = false))
        assertEquals(Appearance(ThemeMode.System, Palette.Amber, true), appearance)
        assertFalse(stored.contains("theme"))
    }

    private fun complete(action: () -> Job) {
        lateinit var job: Job
        instrumentation.runOnMainSync { job = action() }
        runBlocking { withTimeout(5_000) { job.join() } }
    }

    private fun open(): AppSettings = AppSettings(stored, {})

    private fun rejectWrites(reject: (Int) -> Boolean): SharedPreferences {
        val commits = AtomicInteger()
        return object : SharedPreferences by stored {
            override fun edit(): SharedPreferences.Editor {
                val editor = stored.edit()
                return object : SharedPreferences.Editor by editor {
                    override fun commit(): Boolean {
                        if (!reject(commits.incrementAndGet())) return editor.commit()
                        // При неудаче Android может успеть обновить карту в памяти.
                        editor.apply()
                        return false
                    }
                }
            }
        }
    }

    private companion object {
        const val PALETTE = "appearance_palette"
        const val BLACK = "appearance_black_in_dark"
        const val UNRELATED = "unrelated-setting"
    }
}
