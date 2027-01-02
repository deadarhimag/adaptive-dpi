package org.adaptivedpi.android.vpn

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertSame
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.Description
import org.junit.runners.model.Statement
import java.io.IOException

class VpnTestEvidenceDetailTest {
    @get:Rule(order = Int.MIN_VALUE)
    internal val evidence = VpnTestEvidence()

    @get:Rule val folder = TemporaryFolder()

    @Test
    fun compoundChecksRecordOnlyTheActualDifferencesAndCase() {
        val first = mapOf("indexComplete" to true, "bytesComplete" to false)
        val second = mapOf("indexComplete" to false, "bytesComplete" to true)
        val expected = mapOf("indexComplete" to true, "bytesComplete" to true)
        val rows = capture { source ->
            source.assertObserved("matching-state", expected, expected)
            for ((index, actual) in listOf(first, second).withIndex()) {
                assertThrows(AssertionError::class.java) {
                    source.assertObserved("compare-state", expected, actual) { mapOf("caseIndex" to index) }
                }
            }
        }
        assertFalse(rows.any { "\"operation\":\"matching-state\"" in it })
        val failed = rows.filter { "\"phase\":\"failed\"" in it }
        assertEquals(2, failed.size)
        assertTrue(failed[0].contains("\"observed\":{\"indexComplete\":true,\"bytesComplete\":false,\"caseIndex\":0}"))
        assertTrue(failed[1].contains("\"observed\":{\"indexComplete\":false,\"bytesComplete\":true,\"caseIndex\":1}"))
    }

    @Test
    fun cleanupRecordsItsFailureAndPreservesTheOriginalAssertion() {
        val primary = AssertionError("private fixture message")
        val cleanup = IOException("private cleanup message")
        val rows = capture { source ->
            assertSame(primary, assertThrows(AssertionError::class.java) {
                source.withCleanup("check-fixture", "release-fixture", cleanup = { throw cleanup }) { throw primary }
            })
            assertEquals(listOf(cleanup), primary.suppressed.toList())
            assertSame(cleanup, assertThrows(IOException::class.java) {
                source.withCleanup("check-fixture", "release-fixture", cleanup = { throw cleanup }) { Unit }
            })
        }
        val failures = rows.filter { "\"phase\":\"failed\"" in it }
        assertEquals(3, failures.size)
        assertTrue(failures[0].contains("\"operation\":\"check-fixture\""))
        assertTrue(failures[0].contains("\"failureType\":\"AssertionError\""))
        assertTrue(failures.drop(1).all { it.contains("\"operation\":\"release-fixture\"") })
        assertFalse(rows.any { "private fixture message" in it || "private cleanup message" in it })
    }

    private fun capture(action: (VpnTestEvidence) -> Unit): List<String> {
        val output = folder.newFolder()
        val capture = VpnTestEvidence(output.toPath(), "0".repeat(32))
        capture.apply(object : Statement() {
            override fun evaluate() = action(capture)
        }, Description.createTestDescription(javaClass, "controlledFixture")).evaluate()
        return output.listFiles().orEmpty().single().readLines()
    }
}
