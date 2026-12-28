package org.adaptivedpi.android.vpn.diagnostics

import org.adaptivedpi.android.vpn.VpnState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.IOException
import java.nio.file.Files
import java.util.UUID

class RecoverySlotCleanupTest {
    @get:Rule val folder = TemporaryFolder()
    private val running = VpnSnapshot(VpnState.TestSessionRunning)
    private val a = UUID(0, 52)
    private val offers = mutableListOf<UUID>()
    private val windows = System.getProperty("os.name").orEmpty().startsWith("Windows")

    private fun journal() = DiagnosticJournal(folder.root)
    private fun open() = DiagnosticCenter(journal(), "0.1.0", 36, "16") { offers.add(it.id) }
        .also { it.recordProcessExits(emptyList()) }

    private fun recoverWithLockedSlots(): DiagnosticCenter {
        val crash = folder.root.resolve("last-crash")
        val active = folder.root.resolve("active-vpn")
        val seed = open()
        // На POSIX открытый файл удаляется. Счётчик потерь требует атомарной переписи при очистке.
        if (!windows) for (file in listOf(crash, active)) file.writeText("invalid\n")
        seed.markActive(running, a)
        seed.captureCrash(running, IOException(), a)
        val original = checkNotNull(journal().readCrash())
        val marker = checkNotNull(journal().readActive())
        assertEquals(a, original.id)
        assertEquals(a, marker.id)
        assertEquals(DiagnosticCode.AppCrash, original.code)
        assertEquals(DiagnosticCode.VpnInterrupted, marker.code)
        assertTrue(!original.acknowledged && !original.notified && !marker.acknowledged && !marker.notified)

        fun recover(): DiagnosticCenter {
            val probe = journal()
            for (clear in listOf(probe::clearCrash, probe::clearActive)) {
                val failure = runCatching(clear).exceptionOrNull()
                assertTrue(failure is IOException)
                println("cleanup=${clear.name} failure=${failure?.javaClass?.simpleName}")
            }
            val center = open()
            assertEquals(original, journal().read().single())
            assertEquals(original, journal().readCrash())
            assertEquals(marker, journal().readActive())
            println("transferred=$a acknowledged=${original.acknowledged} notified=${original.notified}")
            center.notifyOnce(a)
            assertEquals(listOf(a), offers)
            assertTrue(journal().read().single().notified)
            assertEquals(original, journal().readCrash())
            assertEquals(marker, journal().readActive())
            return center
        }
        return if (windows) {
            // Дескрипторы допускают чтение обоих файлов, но не их удаление.
            crash.inputStream().use { active.inputStream().use { recover() } }
        } else {
            val dirs = listOf("last-crash.tmp", "active-vpn.tmp").map { folder.newFolder(it).toPath() }
            val guards = dirs.map { Files.createFile(it.resolve("busy")) }
            try {
                recover()
            } finally {
                guards.forEach(Files::delete)
                dirs.forEach(Files::delete)
            }
        }
    }

    @Test
    fun acknowledgedCrashIsNotOfferedAgainAfterTemporaryDeletionFailure() {
        val center = recoverWithLockedSlots()
        center.acknowledge(a)
        val saved = journal().read().single()
        assertEquals(a, saved.id)
        assertTrue(saved.acknowledged && saved.notified)
        assertEquals(listOf(saved), center.errorReport.entries)
        val crash = journal().readCrash()
        val marker = journal().readActive()
        println("saved=$a acknowledged=${saved.acknowledged} notified=${saved.notified} crash=${crash?.id} active=${marker?.id}")

        val file = folder.root.resolve("journal").toPath()
        val backup = Files.move(file, file.resolveSibling("saved-history"))
        Files.createDirectory(file)
        try {
            val blocked = open()
            val before = blocked.errorReport
            val text = errorSection(before)
            println("before notifyOnce(A) ${before.entries.map { listOf(it.id, it.code, it.requiresNotification, it.acknowledged, it.notified) }}\n$text")
            blocked.notifyOnce(a)
            blocked.captureCrash(VpnSnapshot(VpnState.Idle), IllegalStateException())
            val fresh = checkNotNull(journal().readCrash())
            assertTrue(fresh.id != a)
            val next = open()
            val report = next.errorReport
            val freshText = errorSection(report)
            next.notifyOnce(fresh.id)
            println("B=${fresh.id} offers=$offers\n$freshText")
            assertEquals(listOf(a, fresh.id), offers)
            assertEquals(null, crash)
            assertEquals(null, marker)
            val losses = if (windows) 0L else 2L
            val warning = if (windows) "" else "Нечитаемые записи журнала ошибок и слотов восстановления: 2. Журнал неполон.\n"
            val unavailable = warning + "Не удалось прочитать журнал ошибок.\n"
            assertEquals(DiagnosticErrorReportSnapshot(emptyList(), losses, false), before)
            assertEquals(unavailable + "Количество записей неизвестно.\n", text)
            assertEquals(DiagnosticErrorReportSnapshot(listOf(fresh), losses, false), report)
            assertEquals(unavailable + "\n" + fresh.report(), freshText)
        } finally {
            Files.delete(file)
            Files.move(backup, file)
        }
        assertEquals(saved, journal().read().single())
    }

    @Test
    fun retryAfterDeletionFailureKeepsBothReplacementSlots() {
        val center = recoverWithLockedSlots()
        val b = UUID(0, 53)
        center.markActive(running, b)
        center.captureCrash(running, IllegalStateException(), b)
        val crash = checkNotNull(journal().readCrash())
        val marker = checkNotNull(journal().readActive())
        assertEquals(b, crash.id)
        assertEquals(b, marker.id)
        center.acknowledge(a)
        assertTrue(journal().read().single().acknowledged)
        assertEquals(crash, journal().readCrash())
        assertEquals(marker, journal().readActive())
    }

    private fun errorSection(snapshot: DiagnosticErrorReportSnapshot) = combinedDiagnosticReport(
        null, "16", 36, null, VpnState.Idle, VpnEventHistoryState(loaded = true), snapshot.entries,
        unreadableErrors = snapshot.unreadableRecords, errorHistoryRead = snapshot.historyRead,
        errorRecoveryReadFailed = snapshot.recoveryReadFailed,
    ).substringAfter("\nЖурнал ошибок\n", "")
}
