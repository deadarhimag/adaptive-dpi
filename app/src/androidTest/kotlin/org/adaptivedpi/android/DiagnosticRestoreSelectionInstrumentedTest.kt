package org.adaptivedpi.android

import android.Manifest
import android.app.NotificationManager
import android.content.Context
import android.content.ContextWrapper
import android.content.pm.PackageManager
import android.os.Build
import android.util.Log
import androidx.activity.result.ActivityResultLauncher
import androidx.activity.result.contract.ActivityResultContracts
import androidx.test.core.app.ActivityScenario
import androidx.test.platform.app.InstrumentationRegistry
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Deferred
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticEvent
import org.adaptivedpi.android.vpn.diagnostics.VpnDiagnostics
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.File
import java.nio.file.Files
import java.util.UUID

class DiagnosticRestoreSelectionInstrumentedTest {
    @Test
    fun restorePublishesOnlySecondUnacknowledgedJournalRecord() {
        val arguments = InstrumentationRegistry.getArguments()
        assumeTrue(
            "Адресный запуск в отдельном процессе на чистом API 34",
            arguments.getString("restoreSelectionFixture") == "true",
        )
        assertEquals(34, Build.VERSION.SDK_INT)
        val app = InstrumentationRegistry.getInstrumentation().targetContext.applicationContext
        val manager = checkNotNull(app.getSystemService(NotificationManager::class.java))
        if (app.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED &&
            arguments.getString("restoreSelectionPrompt") == "true"
        ) {
            requestNotificationPermissionInGuest()
        }
        assertEquals(
            "Нет разрешения на уведомления. Для штатного диалога гостя задайте restoreSelectionPrompt=true",
            PackageManager.PERMISSION_GRANTED,
            app.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS),
        )
        assertTrue("Уведомления приложения должны быть включены", manager.areNotificationsEnabled())

        val type = VpnDiagnostics::class.java
        val startup = checkNotNull(type.getDeclaredField("startup").apply { isAccessible = true }
            .get(VpnDiagnostics) as? Deferred<*>)
        runBlocking { withTimeout(5_000) { startup.await() } }
        val channel = checkNotNull(manager.getNotificationChannel(VpnDiagnostics.CHANNEL_ID))
        assertTrue("Канал критических ошибок должен быть включён", channel.importance > NotificationManager.IMPORTANCE_NONE)
        assertTrue("Перед тестом канал должен быть пуст", criticalTags(manager).isEmpty())

        val restore = type.getDeclaredMethod("restore", Context::class.java).apply { isAccessible = true }
        val savedFields = listOf("center", "notifications", "readExits")
            .map { type.getDeclaredField(it).apply { isAccessible = true } }
            .associateWith { it.get(VpnDiagnostics) }
        @Suppress("UNCHECKED_CAST")
        val current = type.getDeclaredField("current").apply { isAccessible = true }
            .get(VpnDiagnostics) as MutableStateFlow<List<DiagnosticEvent>>
        val savedEvents = current.value
        val savedHandler = Thread.getDefaultUncaughtExceptionHandler()

        val first = UUID.randomUUID()
        val second = UUID.randomUUID()
        val root = Files.createTempDirectory(app.cacheDir.toPath(), "diagnostic-restore-selection-").toFile()
        try {
            val expected = VpnJournalFixture.seedRestoreNotificationJournal(File(root, "diagnostics"), first, second)
            var beforeSelection: List<DiagnosticEvent>? = null
            var exitHistoryExcluded = false
            val fixture = object : ContextWrapper(app) {
                override fun getNoBackupFilesDir(): File = root

                override fun getSystemService(name: String): Any? {
                    // Изолируем внешний источник системной истории; restore обработает его недоступность.
                    if (name == Context.ACTIVITY_SERVICE) {
                        exitHistoryExcluded = true
                        return null
                    }
                    // Первый запрос менеджера в restore — ensureChannel после чтения журнала, перед отбором.
                    if (name == Context.NOTIFICATION_SERVICE && beforeSelection == null) {
                        beforeSelection = VpnDiagnostics.events.value.toList()
                    }
                    return super.getSystemService(name)
                }
            }

            val restored = checkNotNull(restore.invoke(VpnDiagnostics, fixture))
            assertTrue("Системная история исключена из входа", exitHistoryExcluded)
            assertEquals("Порядок, acknowledged и notified перед выбором", expected, beforeSelection)
            val restoredEvents = VpnJournalFixture.restoredDiagnosticEvents(restored)
            assertEquals(listOf(first, second), restoredEvents.map { it.id })
            assertEquals(listOf(true, false), restoredEvents.map { it.acknowledged })

            val tags = runBlocking {
                withTimeout(5_000) {
                    var observed = criticalTags(manager)
                    while (observed.isEmpty()) {
                        delay(50)
                        observed = criticalTags(manager)
                    }
                    observed
                }
            }
            assertEquals("Системой принято ровно уведомление второй записи", listOf(second.toString()), tags)
            Log.i("DiagRestoreSelection", "ordered=$first,$second acknowledged=true,false notified=false,false posted=${tags.single()}")
        } finally {
            Thread.setDefaultUncaughtExceptionHandler(savedHandler)
            savedFields.forEach { (field, value) -> field.set(VpnDiagnostics, value) }
            current.value = savedEvents
            // Отменяем только уведомления этого сценария.
            manager.cancel(first.toString(), 2)
            manager.cancel(second.toString(), 2)
            check(root.deleteRecursively()) { "Не удалось удалить синтетический журнал" }
        }
    }

    private fun requestNotificationPermissionInGuest() {
        val granted = CompletableDeferred<Boolean>()
        ActivityScenario.launch(TransportTestActivity::class.java).use { scenario ->
            var launcher: ActivityResultLauncher<String>? = null
            try {
                scenario.onActivity { activity ->
                    launcher = activity.activityResultRegistry.register(
                        "diagnostic-restore-selection-permission",
                        ActivityResultContracts.RequestPermission(),
                    ) { granted.complete(it) }
                    Log.i("DiagRestoreSelection", "RESTORE_SELECTION_PERMISSION_WAIT")
                    checkNotNull(launcher).launch(Manifest.permission.POST_NOTIFICATIONS)
                }
                assertTrue(
                    "На одноразовом госте разрешите уведомления",
                    runBlocking { withTimeout(60_000) { granted.await() } },
                )
            } finally {
                scenario.onActivity { launcher?.unregister() }
            }
        }
    }

    private fun criticalTags(manager: NotificationManager): List<String?> =
        manager.activeNotifications.filter { it.notification.channelId == VpnDiagnostics.CHANNEL_ID }.map { it.tag }
}
