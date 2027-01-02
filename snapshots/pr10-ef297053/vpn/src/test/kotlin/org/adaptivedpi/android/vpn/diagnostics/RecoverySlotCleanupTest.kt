package org.adaptivedpi.android.vpn.diagnostics

import org.adaptivedpi.android.vpn.VpnTestEvidence
import org.adaptivedpi.android.vpn.VpnState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.IOException
import java.nio.file.Files
import java.util.UUID

class RecoverySlotCleanupTest {
    @get:Rule(order = Int.MIN_VALUE)
    internal val evidence = VpnTestEvidence()

    @get:Rule val folder = TemporaryFolder()

    private val crashId = UUID(0, 52)
    private val activeId = UUID(0, 53)
    private val running = VpnSnapshot(VpnState.TestSessionRunning)
    private val idle = VpnSnapshot(VpnState.Idle)
    private val crashFile = "last-crash"
    private val activeFile = "active-vpn"
    private val offers = mutableListOf<UUID>()

    @Test
    fun retriesOnlyTheCrashSlotWhenItsCleanupFails() {
        verifySingleFailedSlot(crashFile, activeFile, running, setOf(crashId))
    }

    @Test
    fun retriesOnlyTheActiveSlotWhenItsCleanupFails() {
        verifySingleFailedSlot(activeFile, crashFile, idle, setOf(crashId, activeId))
    }

    @Test
    fun retryRetiresBothReplacedSlotsEvenWithTheSameUuids() {
        seed(running)
        val disk = journal()
        val crash = checkNotNull(disk.readCrash())
        val marker = checkNotNull(disk.readActive())
        val center = withBlockedWrite(crashFile) {
            withBlockedWrite(activeFile) {
                assertThrows(IOException::class.java) { disk.clearCrashIfUnchanged(crash) }
                assertThrows(IOException::class.java) { disk.clearActiveIfUnchanged(marker) }
                open().also {
                    assertEquals(crash, disk.read().single())
                    assertEquals(crash, disk.readCrash())
                    assertEquals(marker, disk.readActive())
                }
            }
        }

        val replacementCrash = crash.copy(vpn = idle)
        val replacementMarker = marker.copy(vpn = VpnSnapshot(VpnState.EngineRunning))
        disk.writeCrash(replacementCrash)
        disk.markActive(replacementMarker)
        center.acknowledge(crashId)
        assertTrue(disk.read().single().acknowledged)
        assertEquals(replacementCrash, disk.readCrash())
        assertEquals(replacementMarker, disk.readActive())

        // Строго те же исходные записи отличают завершённую сверку от отложенного повтора.
        disk.writeCrash(crash)
        disk.markActive(marker)
        center.acknowledge(crashId)
        assertEquals(crash, disk.readCrash())
        assertEquals(marker, disk.readActive())
    }

    private fun verifySingleFailedSlot(
        failed: String,
        cleared: String,
        crashVpn: VpnSnapshot,
        selectedIds: Set<UUID>,
    ) {
        seed(crashVpn)
        val disk = journal()
        val crash = checkNotNull(disk.readCrash())
        val marker = checkNotNull(disk.readActive())
        val failedBytes = folder.root.resolve(failed).readBytes()
        val clearedBytes = folder.root.resolve(cleared).readBytes()
        val center = withBlockedWrite(failed) {
            assertThrows(IOException::class.java) {
                if (failed == crashFile) disk.clearCrashIfUnchanged(crash) else disk.clearActiveIfUnchanged(marker)
            }
            open().also {
                assertEquals(selectedIds, disk.read().map { event -> event.id }.toSet())
                assertEquals(null, readSlot(disk, cleared))
                assertEquals(if (failed == crashFile) crash else marker, readSlot(disk, failed))
                it.notifyOnce(crashId)
                assertEquals(listOf(crashId), offers)
                assertTrue(disk.read().single { event -> event.id == crashId }.notified)
            }
        }

        withBlockedWrite("journal") {
            center.acknowledge(crashId)
            assertEquals(if (failed == crashFile) crash else marker, readSlot(disk, failed))
            assertTrue(disk.read().none { it.acknowledged })
        }

        folder.root.resolve(cleared).writeBytes(clearedBytes)
        center.acknowledge(crashId)
        val saved = disk.read().single { it.id == crashId }
        assertTrue(saved.acknowledged && saved.notified)
        assertNull("После записи нужно очистить только оставшийся слот", readSlot(disk, failed))
        assertEquals(if (cleared == crashFile) crash else marker, readSlot(disk, cleared))

        folder.root.resolve(failed).writeBytes(failedBytes)
        center.acknowledge(crashId)
        assertEquals(if (failed == crashFile) crash else marker, readSlot(disk, failed))
        assertEquals(if (cleared == crashFile) crash else marker, readSlot(disk, cleared))
        open().notifyOnce(crashId)
        assertEquals(listOf(crashId), offers)
    }

    private fun seed(crashVpn: VpnSnapshot) {
        // При очистке с потерями слот переписывается атомарно на Windows и POSIX.
        listOf(crashFile, activeFile).forEach { folder.root.resolve(it).writeText("loss\t1\n") }
        open().also {
            it.markActive(running, activeId)
            it.captureCrash(crashVpn, IOException(), crashId)
        }
    }

    private fun readSlot(disk: DiagnosticJournal, slot: String) =
        if (slot == crashFile) disk.readCrash() else disk.readActive()

    private fun journal() = DiagnosticJournal(folder.root, clock = { 1_000L }, monotonicMillis = { 1_000L })

    private fun open() = DiagnosticCenter(journal(), "0.1.0", 36, "16") { offers.add(it.id) }

    private fun <T> withBlockedWrite(name: String, block: () -> T): T {
        val temp = Files.createDirectory(folder.root.resolve("$name.tmp").toPath())
        val guard = Files.createFile(temp.resolve("busy"))
        var primary: Throwable? = null
        try {
            return evidence.perform("check-blocked-slot-write", action = block)
        } catch (error: Throwable) {
            primary = error
            throw error
        } finally {
            try {
                evidence.perform("remove-blocked-slot-fixture") {
                    Files.delete(guard)
                    Files.delete(temp)
                }
            } catch (cleanup: Throwable) {
                val original = primary ?: throw cleanup
                original.addSuppressed(cleanup)
            }
        }
    }
}
