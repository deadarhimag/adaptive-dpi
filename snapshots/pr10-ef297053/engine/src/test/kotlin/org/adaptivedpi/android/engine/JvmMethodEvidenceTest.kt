package org.adaptivedpi.android.engine

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Assert.assertSame
import org.junit.AssumptionViolatedException
import org.junit.Rule
import org.junit.runner.Description
import org.junit.runners.model.Statement
import org.adaptivedpi.android.testing.JvmMethodJournal
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.nio.file.Files
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

class JvmMethodEvidenceTest {
    @get:Rule(order = Int.MIN_VALUE) val methodJournal = JvmMethodJournal.forEngine()

    @get:Rule val folder = TemporaryFolder()

    @Test
    fun equalTimeoutsRemainDistinctAndUnfinishedInstancesHaveOnlyAStart() {
        val root = folder.root.toPath()
        val attempt = "a".repeat(32)
        val method = "org.adaptivedpi.android.engine.FlowGenerationTest#sample[0]"
        val trace = JvmMethodEvidence(attempt, root, method)
        for (operation in listOf("await-sample", "resume-sample")) {
            val failure = assertThrows(AssertionError::class.java) {
                trace.await(operation, CountDownLatch(1), 0)
            }
            assertTrue(failure.message.orEmpty().startsWith("$operation expected=released observed=waiting "))
        }
        trace.await("ready", CountDownLatch(0), 0)
        JvmMethodEvidence(attempt, root, method).start("await-sample", 0)

        val files = Files.list(root.resolve("engine")).use { stream ->
            stream.map { Files.readAllLines(it) }.toList().sortedBy { it.size }
        }
        assertEquals(listOf(1, 6), files.map { it.size })
        assertTrue(files[0].single().contains("\"phase\":\"start\""))
        assertFalse(files[0].single().contains("elapsedMs"))
        assertEquals(listOf("await-sample", "resume-sample"), files[1]
            .filter { it.contains("\"failureType\":\"timeout\"") }
            .map { it.substringAfter("\"operation\":\"").substringBefore('"') })
        assertEquals(listOf(1, 1, 3, 3, 5, 5), files[1].map {
            it.substringAfter("\"operationSequence\":").substringBefore(',').toInt()
        })
        assertTrue(files[1].last().contains("\"phase\":\"passed\""))
        assertTrue(files[1].last().contains("\"limitMs\":0,\"elapsedMs\":"))
        assertTrue(files.flatten().all { it.contains("\"methodId\":\"$method\"") })
    }

    @Test
    fun lifecycleKeepsTheOpenStartAndSeparatesParameterizedInstances() {
        val root = folder.root.toPath()
        val attempt = "a".repeat(32)
        val label = "org.adaptivedpi.android.engine.JvmMethodEvidenceTest"
        val rule = JvmMethodJournal.engineFixture(attempt, root, "$label#fixture")
        fun lines(): List<List<String>> =
            Files.list(root.resolve("engine")).use { stream -> stream.map { Files.readAllLines(it) }.toList() }
        val test = object : Statement() {
            override fun evaluate() {
                val open = lines().single { it.size == 1 }.single()
                assertTrue(open.contains("\"operation\":\"method\",\"phase\":\"start\""))
                assertTrue(open.contains("\"methodId\":\"$label#sample[2]\""))
                assertFalse(open.contains("fixture-value"))
                assertFalse(open.contains("elapsedMs"))
                assertFalse(open.contains("limitMs"))
            }
        }
        val description = Description.createTestDescription(label, "sample[2:fixture-value]")
        repeat(2) { rule.apply(test, description).evaluate() }
        val completed = lines()
        assertEquals(2, completed.size)
        assertTrue(completed.all { it.size == 2 && it.last().contains("\"phase\":\"passed\"") })
        assertTrue(completed[0].first() != completed[1].first())
    }

    @Test
    fun expectedInterruptIsObservedAndTimeoutAndAssumptionKeepTheirOutcomes() {
        val root = folder.root.toPath()
        val rule = JvmMethodJournal.engineFixture("b".repeat(32), root, "Example#fixture")
        val evidence = JvmMethodEvidence(rule)
        val forcedInterrupt = InterruptedException()
        val latch = object : CountDownLatch(1) {
            override fun await(timeout: Long, unit: TimeUnit): Boolean = throw forcedInterrupt
        }
        val fake = object : Statement() {
            override fun evaluate() {
                assertSame(forcedInterrupt, assertThrows(InterruptedException::class.java) {
                    evidence.await("release-worker-wait", latch, 0, assertion = false, expectInterrupt = true)
                })
                assertThrows(IllegalStateException::class.java) {
                    evidence.await("release-worker-wait", CountDownLatch(1), 0,
                        assertion = false, expectInterrupt = true)
                }
                throw AssumptionViolatedException("fixture detail should stay private")
            }
        }
        val description = Description.createTestDescription("Example", "consume")
        assertThrows(AssumptionViolatedException::class.java) { rule.apply(fake, description).evaluate() }
        val lines = Files.list(root.resolve("engine")).use { stream -> Files.readAllLines(stream.toList().single()) }
        assertEquals(6, lines.size)
        assertTrue(lines[2].contains("\"phase\":\"passed\""))
        assertTrue(lines[2].contains("\"observed\":{\"interrupted\":true}"))
        assertTrue(lines[4].contains("\"phase\":\"failed\""))
        assertTrue(lines[4].contains("\"observed\":{\"interrupted\":false}"))
        assertTrue(lines[4].contains("\"failureType\":\"timeout\""))
        assertTrue(lines.last().contains("\"phase\":\"skipped\""))
        assertTrue(lines.last().contains("\"skipReason\":\"junit-assumption\""))
        assertFalse(lines.joinToString().contains("fixture detail"))
    }
}
