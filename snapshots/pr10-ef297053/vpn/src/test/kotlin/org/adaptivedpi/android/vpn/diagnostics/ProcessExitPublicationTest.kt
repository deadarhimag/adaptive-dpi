package org.adaptivedpi.android.vpn.diagnostics

import org.adaptivedpi.android.vpn.VpnTestEvidence
import android.app.ApplicationExitInfo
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
import java.time.Instant

class ProcessExitPublicationTest {
    @get:Rule(order = Int.MIN_VALUE)
    internal val evidence = VpnTestEvidence(assumption = "windows-noshare-delete")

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
        // Android-компилятор не видит модуль jdk.jfr. Здесь тест уже выполняется на Windows JVM.
        val recordingType = Class.forName("jdk.jfr.Recording")
        val enable = recordingType.getMethod("enable", String::class.java)
        val settingsType = enable.returnType
        (recordingType.getConstructor().newInstance() as AutoCloseable).use { recording ->
            settingsType.getMethod("withThreshold", Duration::class.java)
                .invoke(enable.invoke(recording, "jdk.FileWrite"), Duration.ZERO)
            settingsType.getMethod("withStackTrace")
                .invoke(enable.invoke(recording, "jdk.JavaExceptionThrow"))
            recordingType.getMethod("start").invoke(recording)
            write()
            recording.jfr("stop")
            recordingType.getMethod("dump", Path::class.java).invoke(recording, trace)
        }
        System.getProperty("j04.trace")?.let { Files.copy(trace, Path.of(it)) }
        val readAllEvents = Class.forName("jdk.jfr.consumer.RecordingFile").getMethod("readAllEvents", Path::class.java)
        val events = (readAllEvents.invoke(null, trace) as List<*>).map { checkNotNull(it) }
        val eventClass = Class.forName("jdk.jfr.consumer.RecordedEvent")
        val getClass = eventClass.getMethod("getClass", String::class.java)
        val getString = eventClass.getMethod("getString", String::class.java)
        val getLong = eventClass.getMethod("getLong", String::class.java)

        val denied = events.filter { event ->
            event.jfr("getEventType").jfr("getName") == "jdk.JavaExceptionThrow" &&
                getClass.invoke(event, "thrownClass").jfr("getName") == "java.nio.file.AccessDeniedException"
        }
        val moveFailures = denied.filter { event ->
            val frames = event.jfr("getStackTrace").jfr("getFrames") as List<*>
            val methods = frames.map { checkNotNull(it).jfr("getMethod") }
            methods.any { it.jfr("getType").jfr("getName") == "java.nio.file.Files" && it.jfr("getName") == "move" } &&
                methods.any { it.jfr("getName") == "writeDiagnosticFile" } &&
                methods.any { it.jfr("getName") == "recordProcessExits" }
        }
        evidence.assertObserved(
            "verify-journal-replace-failure-event", mapOf("matchingMoveFailures" to 1),
            mapOf("matchingMoveFailures" to moveFailures.size),
        ) { mapOf("accessDeniedEvents" to denied.size) }
        val moveFailure = moveFailures.single()
        val stagedWrites = events.filter { event ->
            event.jfr("getEventType").jfr("getName") == "jdk.FileWrite" &&
                getString.invoke(event, "path") == staged.toString()
        }
        val sameThread = stagedWrites.filter {
            it.jfr("getThread").jfr("getJavaThreadId") == moveFailure.jfr("getThread").jfr("getJavaThreadId")
        }
        val wroteBytes = sameThread.filter { (getLong.invoke(it, "bytesWritten") as Long) > 0 }
        val beforeFailure = wroteBytes.filter {
            (it.jfr("getEndTime") as Instant) <= (moveFailure.jfr("getStartTime") as Instant)
        }
        evidence.assertObserved(
            "verify-journal-staging-write-event", mapOf("matchingStagedWrites" to 1),
            mapOf("matchingStagedWrites" to beforeFailure.size),
        ) { mapOf("stagedWrites" to stagedWrites.size, "sameThreadWrites" to sameThread.size,
            "positiveByteWrites" to wroteBytes.size) }
        val stagedWrite = beforeFailure.single()
        println("J04 injection: ${getLong.invoke(stagedWrite, "bytesWritten")} bytes written to journal.tmp before " +
            "Files.move failed with ${getClass.invoke(moveFailure, "thrownClass").jfr("getName")}")
    }

    private fun Any?.jfr(method: String): Any {
        val target = checkNotNull(this)
        return checkNotNull(target.javaClass.getMethod(method).invoke(target))
    }
}
