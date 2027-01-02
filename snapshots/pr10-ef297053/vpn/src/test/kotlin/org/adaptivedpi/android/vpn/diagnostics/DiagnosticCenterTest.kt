package org.adaptivedpi.android.vpn.diagnostics

import org.adaptivedpi.android.vpn.VpnTestEvidence
import android.app.ApplicationExitInfo
import org.adaptivedpi.android.vpn.VpnState
import org.adaptivedpi.android.engine.RelayShutdownStatus
import org.adaptivedpi.android.engine.SocketCloseSummary
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.io.IOException
import java.nio.file.Files
import java.util.UUID

class DiagnosticCenterTest {
    @get:Rule(order = Int.MIN_VALUE)
    internal val evidence = VpnTestEvidence()

    @get:Rule val temporary = TemporaryFolder()
    private val idle = VpnSnapshot(VpnState.Idle)
    private val running = VpnSnapshot(VpnState.TestSessionRunning, KnownFlag.Yes, KnownFlag.Yes)

    @Test
    fun publishesSlotFailureAndRecoveryWithoutChangingPublishedEntries() {
        val directory = temporary.newFolder()
        val activeSlot = File(directory, "active-vpn")
        val id = UUID.randomUUID()
        val snapshots = mutableListOf<DiagnosticErrorReportSnapshot>()
        val center = DiagnosticCenter(
            DiagnosticJournal(directory), null, 36, "16",
            onErrorHistoryChanged = { snapshots.add(it) },
        ) { false }

        val empty = DiagnosticErrorReportSnapshot(historyRead = true)
        assertEquals(listOf(empty), snapshots)
        assertTrue(activeSlot.mkdir())
        center.clearActive(id)
        val unreadable = empty.copy(recoveryReadFailed = true)
        assertEquals(listOf(empty, unreadable), snapshots)
        assertEquals(empty.entries, center.events.value)

        assertTrue(activeSlot.delete())
        center.clearActive(id)
        assertEquals(listOf(empty, unreadable, empty), snapshots)
        assertEquals(empty.entries, center.events.value)
    }

    @Test
    fun writesAndReadsAnEventWithItsMetadataAndAcknowledgement() {
        val journal = DiagnosticJournal(temporary.root)
        val original = center(journal)
        val event = original.record(DiagnosticCode.TunnelFailed, running, IOException())
        original.acknowledge(event.id)

        val read = center(DiagnosticJournal(temporary.root)).events.value.single()
        assertEquals(event.id, read.id)
        assertEquals(event.time, read.time)
        assertEquals(DiagnosticCode.TunnelFailed, read.code)
        assertEquals("0.1.0", read.appVersion)
        assertEquals("16", read.androidVersion)
        assertEquals(running, read.vpn)
        assertTrue(read.acknowledged)
    }

    @Test
    fun recoveryWriteFailurePreservesCrashSlotUntilItCanBeRecovered() {
        val directory = temporary.root
        val journal = DiagnosticJournal(directory)
        center(journal).captureCrash(running, IllegalStateException())
        val crash = checkNotNull(journal.readCrash())
        assertTrue(File(directory, "journal.tmp").mkdir())

        val firstRecovery = center(journal)
        assertEquals(crash.id, firstRecovery.events.value.single().id)
        assertEquals(crash.id, journal.readCrash()?.id)
        assertTrue(journal.read().isEmpty())

        val nextRecovery = center(journal)
        assertEquals(crash.id, nextRecovery.events.value.single().id)
        assertEquals(crash.id, journal.read().single().id)
        assertEquals(null, journal.readCrash())
    }

    @Test
    fun recoveryKeepsReplacementsWrittenAfterReadingTheSlots() {
        val journal = DiagnosticJournal(temporary.root)
        val sessionId = UUID(0, 1)
        val crashId = UUID(0, 2)
        center(journal).apply {
            markActive(running, sessionId)
            captureCrash(idle, IOException(), crashId)
        }
        val active = checkNotNull(journal.readActive())
        val crash = checkNotNull(journal.readCrash())
        val newActive = active.copy(vpn = VpnSnapshot(VpnState.EngineRunning))
        val newCrash = crash.copy(timeMillis = crash.timeMillis + 1)

        DiagnosticCenter(journal, "0.1.0", 37, "16", completedStop = {
            journal.markActive(newActive)
            journal.writeCrash(newCrash)
            false
        }) { false }

        assertEquals(listOf(crashId, sessionId), journal.read().map { it.id })
        assertEquals(newCrash, journal.readCrash())
        assertEquals(newActive, journal.readActive())
    }

    @Test
    fun confirmedStopSuppressesItsMarkerAndKeepsAReplacement() {
        val journal = DiagnosticJournal(temporary.root)
        val sessionId = UUID(0, 1)
        center(journal).markActive(running, sessionId)
        val nextId = UUID(0, 2)
        val replacement = checkNotNull(journal.readActive()).copy(id = nextId)

        val recovered = DiagnosticCenter(journal, "0.1.0", 37, "16", completedStop = { marker ->
            journal.markActive(replacement)
            marker.id == sessionId
        }) { false }

        assertTrue(recovered.recovered.isEmpty())
        assertEquals(replacement, journal.readActive())
        assertEquals(nextId, center(journal).recovered.single().second)
    }

    @Test
    fun savedAcknowledgementDoesNotReplayAfterAnInitialRecoveryWriteFailure() {
        val directory = temporary.root
        val id = UUID(0, 52)
        val fresh = UUID(0, 53)
        val offers = mutableListOf<UUID>()
        fun journal() = DiagnosticJournal(directory)
        fun open() = center(journal()) { offers.add(it.id) }.also { it.recordProcessExits(emptyList()) }

        center(journal()).apply {
            markActive(running, id)
            captureCrash(running, IOException(), id)
        }
        Files.createDirectory(directory.resolve("journal.tmp").toPath())
        val retry = open()
        assertTrue(journal().read().isEmpty())
        assertEquals(id, journal().readCrash()?.id)
        assertEquals(id, journal().readActive()?.id)

        retry.notifyOnce(id)
        assertEquals(listOf(id), offers)
        assertTrue(journal().read().single().notified)
        assertEquals(null, journal().readCrash())
        assertEquals(null, journal().readActive())

        retry.acknowledge(id)
        val saved = journal().read().single()
        assertEquals(id, saved.id)
        assertEquals(DiagnosticCode.AppCrash, saved.code)
        assertTrue(saved.acknowledged && saved.notified)

        val history = directory.resolve("journal").toPath()
        val backup = Files.move(history, history.resolveSibling("saved-history"))
        Files.createDirectory(history)
        evidence.withCleanup("verify-blocked-diagnostic-history", "restore-diagnostic-history-fixture", cleanup = {
            Files.delete(history)
            Files.move(backup, history)
        }) {
            val blocked = open()
            assertEquals(false, blocked.errorReport.historyRead)
            assertTrue(blocked.events.value.isEmpty())
            blocked.notifyOnce(id)

            blocked.captureCrash(idle, IOException(), fresh)
            val next = open()
            assertEquals(false, next.errorReport.historyRead)
            next.notifyOnce(fresh)
            assertEquals(listOf(id, fresh), offers)
        }
    }

    @Test
    fun deferredCleanupRetainsAnIndependentMarkerEvictedBeforePersistence() {
        val journal = DiagnosticJournal(temporary.root, maxEntries = 2)
        center(journal).apply {
            markActive(running)
            captureCrash(idle, IOException())
        }
        val marker = checkNotNull(journal.readActive())
        val crash = checkNotNull(journal.readCrash())
        val history = Files.createDirectory(temporary.root.resolve("journal").toPath())
        val retry = center(journal)
        assertEquals(listOf(crash.id, marker.id), retry.events.value.map { it.id })

        val newer = retry.record(DiagnosticCode.SaveFailed, idle)
        assertEquals(false, retry.errorReport.historyRead)
        assertEquals(marker, journal.readActive())
        Files.delete(history)
        retry.acknowledge(crash.id)

        assertEquals(listOf(newer, crash.copy(acknowledged = true)), journal.read())
        assertEquals(null, journal.readCrash())
        assertEquals(marker, journal.readActive())
        val restored = center(DiagnosticJournal(temporary.root)).recovered.single()
        assertEquals(marker.id, restored.second)
        assertEquals(DiagnosticCode.VpnInterrupted, restored.first.code)
    }

    @Test
    fun deferredCleanupDoesNotDeleteReplacementsOfRecoveredSlots() {
        val journal = DiagnosticJournal(temporary.root)
        val activeId = UUID(0, 1)
        val crashId = UUID(0, 2)
        center(journal).apply {
            markActive(running, activeId)
            captureCrash(idle, IOException(), crashId)
        }
        val history = Files.createDirectory(temporary.root.resolve("journal").toPath())
        val retry = center(journal)
        assertEquals(listOf(crashId, activeId), retry.events.value.map { it.id })

        retry.markActive(VpnSnapshot(VpnState.EngineRunning), activeId)
        retry.captureCrash(running, IllegalStateException(), crashId)
        val replacements = listOf(checkNotNull(journal.readActive()), checkNotNull(journal.readCrash()))
        Files.delete(history)
        retry.acknowledge(crashId)

        assertEquals(listOf(crashId, activeId), journal.read().map { it.id })
        assertEquals(replacements, listOf(journal.readActive(), journal.readCrash()))
    }

    @Test
    fun importRetryClearsACoveredMarkerOnlyAfterTheCrashIsWritten() {
        val journal = DiagnosticJournal(temporary.root)
        val markerId = UUID(0, 1)
        val crashId = UUID(0, 2)
        center(journal).apply {
            markActive(running, markerId)
            captureCrash(running, IOException(), crashId)
        }
        val marker = checkNotNull(journal.readActive())
        val crash = checkNotNull(journal.readCrash())
        val history = Files.createDirectory(temporary.root.resolve("journal").toPath())
        val retry = center(journal)
        assertEquals(listOf(crash), retry.errorReport.entries)
        assertEquals(false, retry.errorReport.historyRead)
        Files.delete(history)

        retry.recordProcessExits(emptyList())
        assertEquals(true, retry.errorReport.historyRead)
        assertEquals(listOf(crash), retry.errorReport.entries)
        assertTrue(journal.read().isEmpty())
        assertEquals(marker, journal.readActive())
        assertEquals(crash, journal.readCrash())

        val exit = ProcessExitRecord(7, 100, ApplicationExitInfo.REASON_ANR, "app")
        retry.recordProcessExits(listOf(exit))
        val saved = journal.read()
        assertEquals(listOf(ExitReasonReader.idOf(exit), crashId), saved.map { it.id })
        assertEquals(saved, retry.errorReport.entries)
        assertEquals(null, journal.readActive())
        assertEquals(null, journal.readCrash())
    }

    @Test
    fun coveredMarkerSurvivesWhenTheCrashExpiresDuringTheWrite() {
        var elapsed = 0L
        var advanceAfterNextRead = false
        val journal = DiagnosticJournal(temporary.root, maxAgeMillis = 10, monotonicMillis = {
            val now = elapsed
            if (advanceAfterNextRead) {
                elapsed += 10
                advanceAfterNextRead = false
            }
            now
        })
        val crashId = UUID(0, 2)
        center(journal).apply {
            markActive(running, UUID(0, 1))
            captureCrash(running, IOException(), crashId)
        }
        val marker = checkNotNull(journal.readActive())
        Files.createDirectory(temporary.root.resolve("journal.tmp").toPath())
        val retry = center(journal)
        assertEquals(crashId, retry.events.value.single().id)

        // Возраст достигает предела между ограничением снимка и записью журнала.
        advanceAfterNextRead = true
        retry.acknowledge(crashId)

        assertEquals("", temporary.root.resolve("journal").readText())
        assertEquals(marker, journal.readActive())
        assertEquals(marker.id, center(journal).recovered.single().second)
    }

    @Test
    fun unreadableHistoryIsRetriedAndMergedBeforeNewEventsReplaceIt() {
        val directory = temporary.root
        val journal = DiagnosticJournal(directory)
        val original = center(journal)
        val old = original.record(DiagnosticCode.SaveFailed, idle)
        original.captureCrash(running, IOException())
        val crash = checkNotNull(journal.readCrash())
        val history = File(directory, "journal").toPath()
        val backup = File(directory, "journal-test-original").toPath()
        Files.move(history, backup)
        Files.createDirectory(history)

        val recovering = center(journal)
        assertEquals(crash.id, recovering.events.value.single().id)
        assertEquals(crash.id, journal.readCrash()?.id)
        Files.delete(history)
        Files.move(backup, history)
        val fresh = recovering.record(DiagnosticCode.ShareFailed, idle)

        assertEquals(listOf(fresh.id, crash.id, old.id), journal.read().map { it.id })
        val reloaded = center(journal)
        assertEquals(setOf(fresh.id, crash.id, old.id), reloaded.events.value.map { it.id }.toSet())
        assertEquals(null, journal.readCrash())
    }

    @Test
    fun recoveringActiveMarkerDoesNotDiscardAnUnreadCrashSlot() {
        val directory = temporary.root
        val journal = DiagnosticJournal(directory)
        val prior = center(journal)
        val session = UUID.randomUUID()
        prior.markActive(running, session)
        prior.captureCrash(running, IOException(), session)
        val crash = checkNotNull(journal.readCrash())
        val crashSlot = File(directory, "last-crash").toPath()
        val backup = File(directory, "last-crash-test-original").toPath()
        Files.move(crashSlot, backup)
        Files.createDirectory(crashSlot)

        assertEquals(DiagnosticCode.VpnInterrupted, center(journal).events.value.single().code)
        assertTrue(Files.isDirectory(crashSlot))
        Files.delete(crashSlot)
        Files.move(backup, crashSlot)
        val recovered = center(journal).events.value.single()
        assertEquals(crash.id, recovered.id)
        assertEquals(DiagnosticCode.AppCrash, recovered.code)
        assertEquals(null, journal.readCrash())
    }

    @Test
    fun theDeadlineAndFinalRelayStateAreIndependentAndSurviveJournalReload() {
        val journal = DiagnosticJournal(temporary.root)
        val details = VpnCleanupDetails(UUID.randomUUID(), 4_031, true, true, 2,
            RelayShutdownStatus(0, 0, 0, 0, 0), 0, 0, emptyList())
        assertFalse(details.incomplete)
        assertFalse(details.copy(issues = listOf(CleanupIssue(CleanupStep.ForegroundNotification, ExceptionKind.SecurityException))).incomplete)
        assertTrue(details.copy(issues = listOf(CleanupIssue(CleanupStep.ServiceStop, ExceptionKind.SecurityException))).incomplete)
        assertTrue(details.copy(relay = RelayShutdownStatus(4, 0, 0, 1, 0)).incomplete)
        assertTrue(details.copy(issues = listOf(CleanupIssue(CleanupStep.TunClose, ExceptionKind.IOException))).incomplete)
        center(journal).record(DiagnosticCode.VpnCleanupDelayed, idle, cleanup = details)

        val read = center(DiagnosticJournal(temporary.root)).events.value.single()
        assertEquals(details, read.cleanup)
        assertTrue(read.report().contains("RELAY_STOP, пул запросов"))
        assertTrue(read.report().contains("Релей при завершении службы: завершён"))
        assertTrue(read.report().contains(details.session.toString()))
    }

    @Test
    fun socketCloseWarningDoesNotBlockWhenTheRetryConfirmedRelease() {
        val base = VpnCleanupDetails(UUID.randomUUID(), 10, true, true, null,
            RelayShutdownStatus(0, 0, 0, 0, 0), 0, 0, emptyList())
        val retried = base.copy(sockets = SocketCloseSummary(closed = 3, failed = 1, unconfirmed = 0))
        assertFalse(retried.incomplete)
        assertEquals(retried, VpnCleanupDetails.decode(retried.encode()))
        assertTrue(retried.text().contains("ошибки закрытия 1"))
        assertTrue(base.copy(sockets = SocketCloseSummary(failed = 1, unconfirmed = 1)).incomplete)

        // Запись старого формата без пятого поля: ошибка закрытия по-прежнему считается неподтверждённой.
        val legacy = retried.encode().replace(";3,0,1,0,0;", ";3,0,1,0;")
        assertTrue(VpnCleanupDetails.decode(legacy).incomplete)
    }

    @Test
    fun recordWrittenBeforeCodeCleanupWithRetainedValuesIsStillReadable() {
        // Строка в формате журнала до очистки 1.2: значения EngineHung и EngineMonitor сохранены ради неё.
        val id = UUID.randomUUID()
        val cleanup = "-;4100;true;true;-;0;0;-;EngineMonitor:IOException,EngineTunnel:Other"
        File(temporary.root, "journal").writeText(listOf(
            "1", id, System.currentTimeMillis(), "EngineHung", "0.1.0", 34, "14", "Stopping", "Yes", "No",
            "IOException", false, true, "", cleanup,
        ).joinToString("\t") + "\n")

        val read = DiagnosticJournal(temporary.root).read().single()
        assertEquals(id, read.id)
        assertEquals(DiagnosticCode.EngineHung, read.code)
        assertEquals(listOf(CleanupStep.EngineMonitor, CleanupStep.EngineTunnel), read.cleanup?.issues?.map { it.step })
        assertTrue(read.report().contains("EngineMonitor"))
    }

    @Test
    fun rotatesByCountAndPreservesTheMostRecentItems() {
        val journal = DiagnosticJournal(temporary.root, maxEntries = 3)
        val center = center(journal)
        val ids = List(6) { center.record(DiagnosticCode.ConsentFailed, idle).id }
        assertEquals(ids.takeLast(3).reversed(), journal.read().map(DiagnosticEvent::id))
    }

    @Test
    fun rotatesByByteSizeAndKeepsTheLatestEntry() {
        val journal = DiagnosticJournal(temporary.root, maxBytes = 360)
        val center = center(journal)
        val ids = List(8) { center.record(DiagnosticCode.VpnCleanupFailed, running).id }
        assertTrue(File(temporary.root, "journal").length() in 1L..360L)
        assertEquals(ids.last(), journal.read().first().id)
        assertTrue(journal.read().size < ids.size)
    }

    @Test
    fun persistenceAndNotificationFailuresDoNotCrashTheRecorder() {
        val journal = DiagnosticJournal(temporary.newFile())
        val center = center(journal) { throw SecurityException("Запрет отправки") }
        val event = center.record(DiagnosticCode.VpnUnexpectedStop, running)
        assertEquals(event.id, center.events.value.single().id)
        assertFalse(center.events.value.single().notified)

        center.acknowledge(event.id)
        assertTrue(center.events.value.single().acknowledged)
        assertNotNull(center.record(DiagnosticCode.SaveFailed, idle))
    }

    @Test
    fun crashIsRecoveredOnceAndMatchedWithTheActiveSessionMarker() {
        val journal = DiagnosticJournal(temporary.root)
        var notifications = 0
        val first = center(journal) { notifications++; true }
        first.markActive(running)
        first.captureCrash(running, IllegalStateException("первый crash"))
        first.captureCrash(running, IllegalArgumentException("повторный callback"))
        assertEquals(0, notifications)

        val restarted = center(journal)
        val crash = restarted.events.value.single()
        assertEquals(DiagnosticCode.AppCrash, crash.code)
        assertEquals(ExceptionKind.IllegalStateException, crash.exceptionKind)
        assertTrue(crash.vpnStopped)
        restarted.acknowledge(crash.id)
        assertEquals(crash.id, center(journal).events.value.single().id)
        assertTrue(center(journal).events.value.single().acknowledged)
    }

    @Test
    fun abandonedProcessLeavesMarkerButAnOrdinaryStopDoesNot() {
        val journal = DiagnosticJournal(temporary.root)
        val first = center(journal)
        first.markActive(running)
        first.clearActive()
        assertTrue(center(journal).events.value.isEmpty())

        first.markActive(running)
        val afterKill = center(journal).events.value.single()
        assertEquals(DiagnosticCode.VpnInterrupted, afterKill.code)
        assertTrue(afterKill.connectionNotice().contains("может остаться недоступным"))
        assertEquals(afterKill.id, center(journal).events.value.single().id)
    }

    @Test
    fun anEventRemainsUnreadWhenNotificationsAreDeniedAndIsPostedOnlyOnceAfterPermission() {
        val journal = DiagnosticJournal(temporary.root)
        var posted = 0
        val denied = center(journal) { false }
        val event = denied.record(DiagnosticCode.EngineHung, running)
        assertFalse(denied.events.value.single().acknowledged)
        assertFalse(denied.events.value.single().notified)

        val allowed = center(journal) { posted++; true }
        allowed.notifyOnce(event.id)
        allowed.notifyOnce(event.id)
        center(journal) { posted++; true }.notifyOnce(event.id)
        assertEquals(1, posted)
    }

    @Test
    fun reportAndJournalExcludeExceptionMessagesFileNamesAndUntrustedFrames() {
        val message = "https://private.example/path password=hunter cookie=abc token=secret"
        val cause = IOException(message).apply {
            stackTrace = arrayOf(
                StackTraceElement("org.adaptivedpi.android.vpn.AdaptiveVpnService", "startTestSession", "private-path", 24),
                StackTraceElement("com.private.application", "tokenSecret", "Cookie123", 42),
            )
        }
        val journal = DiagnosticJournal(temporary.root)
        val event = DiagnosticCenter(journal, "token-secret", 36, "release-secret") { false }
            .record(DiagnosticCode.TunnelFailed, running, cause)
        val report = journal.read().single().report()
        assertTrue(report.contains(event.id.toString()))
        assertTrue(report.contains("AdaptiveVpnService.startTestSession:24"))
        assertTrue(report.contains("кадр скрыт:42"))
        assertTrue(report.contains("Версия Android"))
        assertTrue(report.contains("Дата и время"))
        val bytesOnDisk = File(temporary.root, "journal").readText()
        for (secret in listOf("private.example", "hunter", "token=secret", "private-path",
            "com.private.application", "tokenSecret", "Cookie123", "token-secret", "release-secret")) {
            assertFalse(report.contains(secret))
            assertFalse(bytesOnDisk.contains(secret))
        }
    }

    @Test
    fun expiredRecordsAndCrashSlotAreDeletedFromTheDisk() {
        var now = 10_000L
        fun sameBoot() = DiagnosticJournal(temporary.root, maxAgeMillis = 500, clock = { now },
            monotonicMillis = { now }, bootCount = 1)
        val journal = sameBoot()
        val first = center(journal)
        val expired = first.record(DiagnosticCode.ConsentFailed, idle)
        first.captureCrash(idle, IllegalStateException())
        now += 400
        val fresh = first.record(DiagnosticCode.SaveFailed, idle)
        now += 100

        val reloaded = center(sameBoot())
        assertEquals(listOf(fresh.id), reloaded.events.value.map(DiagnosticEvent::id))
        assertFalse(File(temporary.root, "last-crash").exists())
        assertFalse(File(temporary.root, "journal").readText().contains(expired.id.toString()))

        now += 500
        reloaded.prune()
        assertTrue(reloaded.events.value.isEmpty())
        assertEquals("", File(temporary.root, "journal").readText())
    }

    @Test
    fun clockJumpForwardAcrossProcessRestartKeepsCrashAndJournal() {
        var clock = 10_000L
        val journal = DiagnosticJournal(temporary.root, maxAgeMillis = 500, clock = { clock })
        val first = center(journal)
        val recent = first.record(DiagnosticCode.SaveFailed, idle)
        first.captureCrash(idle, IllegalStateException())
        clock += 10_000
        val restarted = DiagnosticJournal(temporary.root, maxAgeMillis = 500, clock = { clock })
        assertEquals(listOf(recent.id), restarted.read().map(DiagnosticEvent::id))
        assertNotNull(restarted.readCrash())
        clock -= 10_000
        assertEquals(listOf(recent.id), journal.read().map(DiagnosticEvent::id))
    }

    @Test
    fun unreadableErrorsRemainRecordedAfterRewriteAndRestart() {
        val journal = DiagnosticJournal(temporary.root)
        val first = center(journal).record(DiagnosticCode.SaveFailed, idle)
        val file = File(temporary.root, "journal")
        file.appendText("оборванная строка\n")
        val restarted = center(DiagnosticJournal(temporary.root))
        assertEquals(listOf(first.id), restarted.events.value.map(DiagnosticEvent::id))
        restarted.record(DiagnosticCode.ShareFailed, idle)
        assertTrue(file.readText().contains("loss\t1\n"))
        center(DiagnosticJournal(temporary.root)).record(DiagnosticCode.SaveFailed, idle)
        assertEquals(1, file.readLines().count { it == "loss\t1" })
    }

    @Test
    fun clockMovedBackwardsKeepsRecentRecordsAndCrashSlot() {
        var now = 10_000L
        var elapsed = 0L
        val journal = DiagnosticJournal(temporary.root, maxAgeMillis = 500, clock = { now }, monotonicMillis = { elapsed })
        val first = center(journal)
        val recent = first.record(DiagnosticCode.SaveFailed, idle)
        first.captureCrash(idle, IllegalStateException())
        now -= 1_000

        assertEquals(listOf(recent.id), journal.read().map(DiagnosticEvent::id))
        assertNotNull(journal.readCrash())
        now += 1_000
        assertEquals(listOf(recent.id), journal.read().map(DiagnosticEvent::id))

        elapsed += 500
        assertTrue(journal.read().isEmpty())
    }

    @Test
    fun aPersistedCriticalReasonReplacesTheInterruptedSessionMarker() {
        val journal = DiagnosticJournal(temporary.root)
        val first = center(journal)
        first.markActive(running)
        val marker = checkNotNull(journal.readActive())
        val id = first.persistCritical(DiagnosticCode.EngineHung, running, null, marker.id)
        assertEquals(marker.id, id)

        val recovered = center(journal).events.value.single()
        assertEquals(DiagnosticCode.EngineHung, recovered.code)
        assertEquals(id, recovered.id)
    }

    @Test
    fun retryingHistoryKeepsTheSpecificReasonOverTheSameSessionMarker() {
        fun verify(retryOnExitImport: Boolean, crashInMemory: Boolean) {
            val directory = temporary.newFolder()
            val journal = DiagnosticJournal(directory)
            val original = center(journal)
            original.markActive(running)
            val marker = checkNotNull(journal.readActive())
            val reason = if (crashInMemory) {
                // Обратный порядок: в истории лишь прерывание, при восстановлении доступна запись сбоя.
                journal.write(listOf(marker))
                original.captureCrash(running, IOException(), marker.id)
                checkNotNull(journal.readCrash())
            } else {
                original.persistCritical(DiagnosticCode.VpnUnexpectedStop, running, null, marker.id)
                // Состояние между записью причины и удалением маркера в persistCritical.
                journal.markActive(marker)
                journal.read().single()
            }
            assertEquals(marker.id, reason.id)
            assertEquals(if (crashInMemory) DiagnosticCode.AppCrash else DiagnosticCode.VpnUnexpectedStop, reason.code)

            val history = File(directory, "journal").toPath()
            val backup = Files.move(history, history.resolveSibling("saved-history"))
            Files.createDirectory(history)
            val recovering = center(DiagnosticJournal(directory))
            val pending = recovering.events.value.single()
            assertEquals(marker.id, pending.id)
            assertEquals(if (crashInMemory) DiagnosticCode.AppCrash else DiagnosticCode.VpnInterrupted, pending.code)
            Files.delete(history)
            Files.move(backup, history)

            if (retryOnExitImport) {
                recovering.recordProcessExits(emptyList())
                assertEquals(reason, recovering.events.value.single())
            }
            val fresh = recovering.record(DiagnosticCode.SaveFailed, idle)
            val expected = listOf(fresh, reason)
            assertEquals(expected, recovering.events.value)
            assertEquals(expected, DiagnosticJournal(directory).read())
            assertEquals(expected, center(DiagnosticJournal(directory)).events.value)
        }
        for (retryOnExitImport in listOf(false, true)) {
            for (crashInMemory in listOf(false, true)) evidence.perform(
                "recover-diagnostic-reason", conditions = mapOf("retryOnExitImport" to retryOnExitImport,
                    "crashInMemory" to crashInMemory),
            ) {
                verify(retryOnExitImport, crashInMemory)
            }
        }
    }

    @Test
    fun retryingHistoryPreservesAcknowledgedAndNotifiedForTheSameId() {
        val mismatches = mutableListOf<String>()
        fun verify(acknowledge: Boolean, crashInMemory: Boolean, priorFlag: Boolean): Unit = evidence.perform(
            "recover-diagnostic-flags", conditions = mapOf(
                "acknowledge" to acknowledge, "crashInMemory" to crashInMemory, "priorFlag" to priorFlag,
            ),
        ) {
            val directory = temporary.newFolder()
            val journal = DiagnosticJournal(directory)
            val original = center(journal)
            original.markActive(running)
            val marker = checkNotNull(journal.readActive())
            val saved = if (crashInMemory) {
                original.captureCrash(running, IOException(), marker.id)
                marker
            } else {
                original.persistCritical(DiagnosticCode.VpnUnexpectedStop, running, null, marker.id)
                journal.markActive(marker)
                journal.read().single()
            }
            // На диске уже могла быть выставлена вторая отметка этого события.
            val prior = saved.copy(acknowledged = priorFlag && !acknowledge, notified = priorFlag && acknowledge)
            journal.write(listOf(prior))
            val history = File(directory, "journal").toPath()
            val backup = Files.move(history, history.resolveSibling("saved-history"))
            Files.createDirectory(history)
            val posted = mutableListOf<UUID>()
            val recovering = center(DiagnosticJournal(directory)) { posted.add(it.id) }
            val pending = recovering.events.value.single()
            assertEquals(marker.id, pending.id)
            assertEquals(if (crashInMemory) DiagnosticCode.AppCrash else DiagnosticCode.VpnInterrupted, pending.code)
            Files.delete(history)
            Files.move(backup, history)

            if (acknowledge) recovering.acknowledge(marker.id) else recovering.notifyOnce(marker.id)
            val calls = if (acknowledge) emptyList() else listOf(marker.id)
            assertEquals(calls, posted)
            val reason = if (crashInMemory) pending else saved
            val expected = reason.copy(acknowledged = acknowledge || priorFlag, notified = !acknowledge || priorFlag)
            val actual = recovering.events.value.single()
            assertEquals(actual, DiagnosticJournal(directory).read().single())
            val reopened = center(DiagnosticJournal(directory)) { posted.add(it.id) }
            assertEquals(actual, reopened.events.value.single())
            reopened.notifyOnce(marker.id)
            if (actual != expected || posted != calls) {
                evidence.begin("compare-recovered-diagnostic-flags", mapOf(
                    "acknowledge" to acknowledge, "crashInMemory" to crashInMemory, "priorFlag" to priorFlag,
                    "acknowledged" to expected.acknowledged, "notified" to expected.notified,
                    "entryMatches" to true, "notificationRecipientsMatch" to true, "notificationCount" to calls.size,
                )).failed(mapOf(
                    "acknowledge" to acknowledge, "crashInMemory" to crashInMemory, "priorFlag" to priorFlag,
                    "acknowledged" to actual.acknowledged, "notified" to actual.notified,
                    "entryMatches" to (actual == expected), "notificationRecipientsMatch" to (posted == calls),
                    "notificationCount" to posted.size,
                ))
                mismatches += "${reason.code} acknowledge=$acknowledge priorFlag=$priorFlag -> ${actual.acknowledged}/${actual.notified}"
            }
        }
        for (acknowledge in listOf(false, true)) {
            verify(acknowledge, crashInMemory = false, priorFlag = false)
            verify(acknowledge, crashInMemory = false, priorFlag = true)
            verify(acknowledge, crashInMemory = true, priorFlag = true)
        }
        assertEquals(emptyList<String>(), mismatches)
    }

    @Test
    fun aLateCriticalWriteCannotClearTheMarkerOfANewerSession() {
        val journal = DiagnosticJournal(temporary.root)
        val first = center(journal)
        first.markActive(running)
        val old = checkNotNull(journal.readActive())
        first.markActive(running)
        val next = checkNotNull(journal.readActive())

        first.persistCritical(DiagnosticCode.EngineHung, running, null, old.id)
        assertEquals(next.id, journal.readActive()?.id)
    }

    @Test
    fun repeatedFaultsKeepJournalEntriesButShareAnAlertCooldown() {
        var now = 100_000L
        var notifications = 0
        val journal = DiagnosticJournal(temporary.root, clock = { now })
        val first = center(journal) { notifications++; true }
        first.record(DiagnosticCode.EngineHung, running)
        now += 1_000
        val second = center(journal) { notifications++; true }
        second.record(DiagnosticCode.EngineHung, running)
        assertEquals(2, second.events.value.size)
        assertEquals(1, notifications)
        now += 61_000
        second.record(DiagnosticCode.EngineHung, running)
        assertEquals(2, notifications)
    }

    @Test
    fun processExitsWithTheSameTimeAreAllRecordedAndRereadingAddsNothing() {
        val now = 1_000_000_000L
        val journal = DiagnosticJournal(temporary.root, clock = { now })
        val records = listOf(
            ProcessExitRecord(11, now - 5_000, ApplicationExitInfo.REASON_CRASH_NATIVE, "app"),
            ProcessExitRecord(12, now - 5_000, ApplicationExitInfo.REASON_CRASH_NATIVE, "app"),
            ProcessExitRecord(11, now - 5_000, ApplicationExitInfo.REASON_ANR, "app"),
        )
        var notifications = 0
        val first = center(journal) { notifications++; true }
        first.recordProcessExits(records)
        first.recordProcessExits(records)

        assertEquals(3, first.events.value.size)
        assertEquals(setOf(now - 5_000), first.events.value.map { it.timeMillis }.toSet())
        assertEquals(3, journal.read().size)
        val restarted = center(DiagnosticJournal(temporary.root, clock = { now }))
        restarted.recordProcessExits(records)
        assertEquals(3, restarted.events.value.size)
        assertEquals(0, notifications)
    }

    @Test
    fun processExitsFilterByReasonButAcceptOldReportedTimestamps() {
        val now = 10L * 24 * 60 * 60 * 1_000
        val week = 7L * 24 * 60 * 60 * 1_000
        val journal = DiagnosticJournal(temporary.root, clock = { now })
        val center = center(journal)
        val wanted = mapOf(
            ApplicationExitInfo.REASON_CRASH_NATIVE to DiagnosticCode.ProcessExitNative,
            ApplicationExitInfo.REASON_ANR to DiagnosticCode.ProcessExitAnr,
            ApplicationExitInfo.REASON_LOW_MEMORY to DiagnosticCode.ProcessExitLowMemory,
            ApplicationExitInfo.REASON_EXCESSIVE_RESOURCE_USAGE to DiagnosticCode.ProcessExitResources,
            ApplicationExitInfo.REASON_SIGNALED to DiagnosticCode.ProcessExitSignaled,
        )
        val ignored = listOf(
            ApplicationExitInfo.REASON_CRASH, ApplicationExitInfo.REASON_EXIT_SELF,
            ApplicationExitInfo.REASON_USER_REQUESTED, ApplicationExitInfo.REASON_UNKNOWN,
        )
        val records = (wanted.keys + ignored).mapIndexed { index, reason ->
            ProcessExitRecord(100 + index, now - 1_000L - index, reason, "app")
        } + ProcessExitRecord(1, now - week - 1, ApplicationExitInfo.REASON_ANR, "app")
        center.recordProcessExits(records)

        assertEquals(wanted.values.toSet(), center.events.value.map { it.code }.toSet())
        assertEquals(wanted.size + 1, center.events.value.size)
        assertTrue(center.events.value.any { it.timeMillis == now - week - 1 })
        assertTrue(center.events.value.none { it.requiresNotification || it.vpnStopped })
    }

    @Test
    fun aClockJumpCannotDiscardAProcessExitOrReimportItAfterExpiry() {
        var now = 10_000L
        var elapsed = 0L
        fun journal() = DiagnosticJournal(temporary.root, maxAgeMillis = 500, clock = { now },
            monotonicMillis = { elapsed }, bootCount = 1)
        val record = ProcessExitRecord(7, now, ApplicationExitInfo.REASON_LOW_MEMORY, "private.app")
        now += 10_000
        center(journal()).recordProcessExits(listOf(record))
        assertEquals(listOf(ExitReasonReader.idOf(record)), journal().read().map { it.id })
        now -= 12_000
        center(journal()).recordProcessExits(listOf(record))
        assertEquals(1, journal().read().size)
        elapsed += 501
        assertTrue(journal().read().isEmpty())
        center(journal()).recordProcessExits(listOf(record))
        assertTrue(journal().read().isEmpty())
        assertFalse(File(temporary.root, "journal").readText().contains("private.app"))
    }

    @Test
    fun journalReadsBothEventVersionsAlongsideExitIdsAndHonorsItsQuota() {
        val journal = DiagnosticJournal(temporary.root)
        val legacy = DiagnosticEvent.create(DiagnosticCode.SaveFailed, null, 29, idle)
        val stamped = journal.stamp(DiagnosticEvent.create(DiagnosticCode.ShareFailed, null, 36, idle))
        val exitId = UUID.randomUUID()
        journal.write(listOf(legacy, stamped), listOf(exitId))
        val restored = DiagnosticJournal(temporary.root)
        assertEquals(listOf(legacy, stamped), restored.read())
        assertEquals(listOf(exitId), restored.processExitIds)

        val existing = center(restored)
        repeat(40) { existing.record(DiagnosticCode.SaveFailed, idle) }
        assertEquals(32, restored.read().size)
        assertTrue(File(temporary.root, "journal").length() <= 32 * 1024)
        assertEquals(listOf(exitId), restored.processExitIds)
    }

    @Test
    fun corruptedSlotsStayCountedAcrossRecoveryAndReplacement() {
        val first = center(DiagnosticJournal(temporary.root))
        first.markActive(running)
        File(temporary.root, "active-vpn").appendText("private-invalid-marker\n")
        File(temporary.root, "last-crash").writeText("private-invalid-crash\n")
        val recovered = center(DiagnosticJournal(temporary.root))
        assertEquals(listOf(DiagnosticCode.VpnInterrupted), recovered.events.value.map { it.code })
        assertEquals(2L, recovered.unreadableRecords)

        recovered.markActive(running)
        recovered.captureCrash(running, IllegalStateException(), DiagnosticJournal(temporary.root).readActive()?.id)
        val reloaded = center(DiagnosticJournal(temporary.root))
        assertEquals(2L, reloaded.unreadableRecords)
        val notified = mutableListOf<DiagnosticCode>()
        val afterRecovery = center(DiagnosticJournal(temporary.root)) { notified += it.code; true }
        val crash = afterRecovery.events.value.first { it.code == DiagnosticCode.AppCrash }
        afterRecovery.notifyOnce(crash.id)
        afterRecovery.notifyOnce(crash.id)
        assertEquals(listOf(DiagnosticCode.AppCrash), notified)
        assertEquals(2L, afterRecovery.unreadableRecords)
        for (name in listOf("active-vpn", "last-crash", "journal")) {
            assertFalse(File(temporary.root, name).takeIf(File::isFile)?.readText().orEmpty().contains("private-invalid"))
        }
    }

    @Test
    fun processExitIsRecordedOnceEvenWhenTheFirstWriteFailed() {
        val now = 1_000_000_000L
        val journal = DiagnosticJournal(temporary.root, clock = { now })
        val record = ProcessExitRecord(7, now - 100, ApplicationExitInfo.REASON_LOW_MEMORY, "app")
        val blocker = File(temporary.root, "journal.tmp")
        assertTrue(blocker.mkdir())
        center(journal).recordProcessExits(listOf(record))
        assertTrue(journal.read().isEmpty())

        // Неудачная запись сама убирает пустой каталог-помеху (finally в writeDiagnosticFile): дальше путь свободен.
        blocker.delete()
        assertFalse(blocker.exists())
        val retry = center(DiagnosticJournal(temporary.root, clock = { now }))
        retry.recordProcessExits(listOf(record))
        center(DiagnosticJournal(temporary.root, clock = { now })).recordProcessExits(listOf(record))
        assertEquals(listOf(ExitReasonReader.idOf(record)), journal.read().map { it.id })
    }

    private fun center(journal: DiagnosticJournal, notify: (DiagnosticEvent) -> Boolean = { false }) =
        DiagnosticCenter(journal, "0.1.0", 36, "16", notify = notify)
}
