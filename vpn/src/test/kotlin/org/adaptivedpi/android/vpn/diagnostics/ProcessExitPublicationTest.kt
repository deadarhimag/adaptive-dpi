package org.adaptivedpi.android.vpn.diagnostics

import android.app.ApplicationExitInfo
import jdk.jfr.Recording
import jdk.jfr.consumer.RecordingFile
import org.adaptivedpi.android.vpn.VpnState
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.nio.file.Files
import java.nio.file.OpenOption
import java.nio.file.Path
import java.nio.file.StandardOpenOption.READ
import java.time.Duration

class ProcessExitPublicationTest {
    @get:Rule
    val temporary = TemporaryFolder()

    @Test
    fun mixedExitBatchSurvivesDeniedReplacementAndNewOwnerRetry() {
        assumeTrue("Для отказа замены нужен Windows NOSHARE_DELETE", System.getProperty("os.name").orEmpty().startsWith("Windows"))
        val noShareDelete = Class.forName("com.sun.nio.file.ExtendedOpenOption")
            .getField("NOSHARE_DELETE").get(null) as OpenOption
        val now = 1_000_000L
        val version = "1.0"
        val api = 36
        val androidVersion = "16"
        val idle = VpnSnapshot(VpnState.Idle)
        fun journal() = DiagnosticJournal(temporary.root, clock = { now }, monotonicMillis = { 100L }, bootCount = 1)
        fun center(journal: DiagnosticJournal) = DiagnosticCenter(journal, version, api, androidVersion) { false }
        fun exit(pid: Int, reason: Int) = ProcessExitRecord(pid, now - pid, reason, "example.invalid:fixture")
        fun event(record: ProcessExitRecord, code: DiagnosticCode) = journal().stamp(
            DiagnosticEvent.create(code, version, api, idle, id = ExitReasonReader.idOf(record),
                timeMillis = record.timestampMillis, androidVersion = androidVersion),
        )

        val a = exit(101, ApplicationExitInfo.REASON_ANR)
        val b = exit(102, ApplicationExitInfo.REASON_LOW_MEMORY)
        val c = exit(103, ApplicationExitInfo.REASON_SIGNALED)
        val initial = center(journal())
        val control = initial.record(DiagnosticCode.SaveFailed, idle)
        initial.recordProcessExits(listOf(a))
        val oldRows = listOf(event(a, DiagnosticCode.ProcessExitAnr), control)
        val oldKeys = listOf(ExitReasonReader.idOf(a))
        val mixed = listOf(a, b, c, b)
        val newRows = listOf(event(b, DiagnosticCode.ProcessExitLowMemory), event(c, DiagnosticCode.ProcessExitSignaled))
        val expectedRows = newRows + oldRows
        val expectedKeys = oldKeys + newRows.map { it.id }

        val file = temporary.root.toPath().resolve("journal")
        val staged = file.resolveSibling("journal.tmp")
        val oldBytes = Files.readAllBytes(file)
        val oldLines = Files.readAllLines(file)
        val failedJournal = journal()
        val failed = center(failedJournal)
        assertEquals(oldRows, failed.events.value)
        assertEquals(oldKeys, failedJournal.processExitIds)

        Files.newByteChannel(file, READ, noShareDelete).use {
            recordReplacementFailure(staged) { failed.recordProcessExits(mixed) }
            assertArrayEquals("Готовый файл при отказе", oldBytes, Files.readAllBytes(file))
            assertEquals("Ключи у владельца после отказа", oldKeys, failedJournal.processExitIds)
            val reopened = journal()
            assertEquals("Строки при новом чтении после отказа", oldRows, reopened.read())
            assertEquals("Ключи при новом чтении после отказа", oldKeys, reopened.processExitIds)
            assertEquals(0L, reopened.unreadableRecords)
            assertFalse("Временный файл убран", Files.exists(staged))
            assertEquals("Предварительные строки видимы только в памяти владельца", expectedRows, failed.events.value)
            println("J04 rollback: original bytes, old rows and keys preserved; pending rows visible in memory")
        }

        val retryJournal = journal()
        val retry = center(retryJournal)
        assertEquals(oldRows, retry.events.value)
        retry.recordProcessExits(mixed)
        val published = journal()
        assertEquals("События после повтора", expectedRows, published.read())
        assertEquals("Ключи на диске после повтора", expectedKeys, published.processExitIds)
        assertEquals(expectedKeys, retryJournal.processExitIds)
        assertEquals(0L, published.unreadableRecords)
        assertEquals("Прежние строки не изменились", oldLines.drop(1), Files.readAllLines(file).takeLast(2))
        assertFalse(Files.exists(staged))
        val publishedBytes = Files.readAllBytes(file)
        println("J04 retry: all four rows and exactly three processed keys reloaded together")

        val last = center(journal())
        last.recordProcessExits(mixed)
        assertEquals(expectedRows, last.events.value)
        val finalRead = journal()
        assertEquals(expectedRows, finalRead.read())
        assertEquals(expectedKeys, finalRead.processExitIds)
        assertArrayEquals("Повтор после открытия побайтово идемпотентен", publishedBytes, Files.readAllBytes(file))
        println("J04 replay: exact rows, keys and bytes unchanged")
    }

    private fun recordReplacementFailure(staged: Path, write: () -> Unit) {
        val trace = temporary.root.toPath().resolve("j04.jfr")
        Recording().use { recording ->
            recording.enable("jdk.FileWrite").withThreshold(Duration.ZERO)
            recording.enable("jdk.JavaExceptionThrow").withStackTrace()
            recording.start()
            write()
            recording.stop()
            recording.dump(trace)
        }
        System.getProperty("j04.trace")?.let { Files.copy(trace, Path.of(it)) }
        val events = RecordingFile.readAllEvents(trace)
        val moveFailure = events.single { event ->
            event.eventType.name == "jdk.JavaExceptionThrow" &&
                event.getClass("thrownClass").name == "java.nio.file.AccessDeniedException" &&
                event.stackTrace.frames.any { it.method.type.name == "java.nio.file.Files" && it.method.name == "move" } &&
                event.stackTrace.frames.any { it.method.name == "writeDiagnosticFile" } &&
                event.stackTrace.frames.any { it.method.name == "recordProcessExits" }
        }
        val stagedWrite = events.single { event ->
            event.eventType.name == "jdk.FileWrite" && event.getString("path") == staged.toString() &&
                event.thread.javaThreadId == moveFailure.thread.javaThreadId &&
                event.getLong("bytesWritten") > 0 && event.endTime <= moveFailure.startTime
        }
        println("J04 injection: ${stagedWrite.getLong("bytesWritten")} bytes written to journal.tmp before " +
            "Files.move failed with ${moveFailure.getClass("thrownClass").name}")
    }
}
