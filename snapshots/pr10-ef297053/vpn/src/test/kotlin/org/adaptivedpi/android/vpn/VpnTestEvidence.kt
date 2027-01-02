package org.adaptivedpi.android.vpn

import org.junit.AssumptionViolatedException
import org.junit.Assert.assertEquals
import org.junit.rules.TestWatcher
import org.junit.runner.Description
import org.junit.Test
import java.io.IOException
import java.nio.file.Files
import java.nio.file.Path
import java.nio.file.StandardOpenOption.APPEND
import java.nio.file.StandardOpenOption.CREATE
import java.time.Instant
import java.util.concurrent.CountDownLatch
import java.util.concurrent.ExecutionException
import java.util.concurrent.Future
import java.util.concurrent.TimeUnit
import java.util.UUID

/** Source events for operations whose final JUnit assertion loses important state. */
internal class VpnTestEvidence(
    private val directory: Path? = System.getenv("ADPI_JVM_METHOD_EVENTS_DIR")?.let { Path.of(it, "vpn") },
    private val experimentId: String? = System.getenv("ADPI_JVM_EXPERIMENT_ID"),
    private val assumption: String = "junit-assumption",
) : TestWatcher() {
    private val instanceId = UUID.randomUUID().toString()
    private lateinit var methodId: String
    private lateinit var method: Operation
    private var sequence = 0L

    override fun starting(description: Description) {
        methodId = "${description.className}#${description.methodName}"
        val timeout = description.getAnnotation(Test::class.java)?.timeout?.takeIf { it > 0 }
        method = begin("method", mapOf("completed" to true), timeout)
    }

    override fun succeeded(description: Description) {
        method.passed(mapOf("completed" to true))
    }

    override fun failed(error: Throwable, description: Description) {
        val line = error.stackTrace.firstOrNull {
            it.className == description.className || it.className.startsWith("${description.className}\$")
        }?.lineNumber?.takeIf { it > 0 }
        val assertion = error.stackTrace.lastOrNull {
            it.className == "org.junit.Assert" && it.methodName in junitAssertions
        }?.methodName
        val comparison = when (assertion) {
            "assertTrue" -> mapOf("expectedPredicate" to true, "actualPredicate" to false)
            "assertFalse" -> mapOf("expectedPredicate" to false, "actualPredicate" to true)
            "assertNull" -> mapOf("expectedNull" to true, "actualNull" to false)
            "assertNotNull" -> mapOf("expectedNull" to false, "actualNull" to true)
            "assertSame", "assertEquals", "assertArrayEquals" -> mapOf("expectedMatch" to true, "actualMatch" to false)
            else -> emptyMap()
        }
        method.failed(mapOf("completed" to false, "sourceLine" to line) + comparison, error, assertion)
    }

    override fun skipped(error: AssumptionViolatedException, description: Description) {
        record(method, "skipped", mapOf("completed" to false), skipReason = assumption)
    }

    fun begin(
        operation: String,
        expected: Map<String, Any?>,
        limitMs: Long? = null,
        expectedFailure: Boolean = false,
    ): Operation {
        val active = Operation(operation, expected, limitMs, expectedFailure)
        active.startSequence = record(active, "start")
        active.startedNs = System.nanoTime()
        return active
    }

    fun awaitLatch(operation: String, latch: CountDownLatch, seconds: Long): Boolean {
        val active = begin(operation, mapOf("released" to true, "remaining" to 0), TimeUnit.SECONDS.toMillis(seconds))
        val released = try {
            latch.await(seconds, TimeUnit.SECONDS)
        } catch (error: InterruptedException) {
            active.failed(mapOf("released" to null, "remaining" to latch.count), error)
            throw error
        }
        val observed = mapOf("released" to released, "remaining" to latch.count)
        if (released) active.passed(observed) else active.failed(observed)
        return released
    }

    fun <T> awaitFuture(operation: String, future: Future<T>, seconds: Long): T {
        val active = begin(operation, mapOf("done" to true, "cancelled" to false), TimeUnit.SECONDS.toMillis(seconds))
        val result = try {
            future.get(seconds, TimeUnit.SECONDS)
        } catch (error: Exception) {
            active.failed(mapOf("done" to future.isDone, "cancelled" to future.isCancelled), error)
            throw error
        }
        active.passed(mapOf("done" to future.isDone, "cancelled" to future.isCancelled))
        return result
    }

    fun <T> perform(
        operation: String,
        limitMs: Long? = null,
        expectedFailure: Boolean = false,
        conditions: Map<String, Any?> = emptyMap(),
        action: () -> T,
    ): T {
        val active = begin(operation, conditions + ("completed" to !expectedFailure), limitMs, expectedFailure)
        val result = try {
            action()
        } catch (error: Throwable) {
            active.failed(conditions + ("completed" to false), error)
            throw error
        }
        active.passed(conditions + ("completed" to true))
        return result
    }

    /** A synchronous check needs a source record only if the existing JUnit verdict would fail. */
    fun assertObserved(
        operation: String,
        expected: Map<String, Any?>,
        observed: Map<String, Any?>,
        conditions: () -> Map<String, Any?> = { emptyMap() },
    ) {
        if (expected == observed) return
        val context = conditions().filterKeys { it !in expected && it !in observed }
        begin(operation, expected + context).failed(observed + context, assertion = "assertEquals")
        assertEquals(operation, expected, observed)
    }

    fun repeatCases(operation: String, count: Int, action: (Int) -> Unit) {
        repeat(count) { index ->
            try {
                action(index)
            } catch (error: Throwable) {
                val context = mapOf("iteration" to index, "caseCount" to count)
                begin(operation, context + ("casePassed" to true))
                    .failed(context + ("casePassed" to false), error)
                throw error
            }
        }
    }

    fun <T> withCleanup(operation: String, cleanupOperation: String, cleanup: () -> Unit, action: () -> T): T {
        var primary: Throwable? = null
        try {
            return perform(operation, action = action)
        } catch (error: Throwable) {
            primary = error
            throw error
        } finally {
            try {
                perform(cleanupOperation, action = cleanup)
            } catch (cleanupError: Throwable) {
                val original = primary ?: throw cleanupError
                if (original !== cleanupError) original.addSuppressed(cleanupError)
            }
        }
    }

    suspend fun <T> watch(
        operation: String,
        expected: Map<String, Any?>,
        limitMs: Long? = null,
        observed: () -> Map<String, Any?>,
        action: suspend () -> T,
    ): T {
        val active = begin(operation, expected, limitMs)
        val result = try {
            action()
        } catch (error: Throwable) {
            active.failed(observed() + ("actionReturned" to false), error)
            throw error
        }
        active.passed(observed() + ("actionReturned" to true))
        return result
    }

    internal inner class Operation(
        val operation: String,
        val expected: Map<String, Any?>,
        val limitMs: Long?,
        val expectedFailure: Boolean,
    ) {
        var startSequence: Long? = null
        var startedNs = 0L

        fun passed(observed: Map<String, Any?>) {
            record(this, "passed", observed, elapsedMs = elapsed())
        }

        fun failed(observed: Map<String, Any?>, error: Throwable? = null, assertion: String? = null) {
            val cause = (error as? ExecutionException)?.cause ?: error
            val type = cause?.let { it.javaClass.simpleName.takeIf(safeIdentifier::matches) ?: "Throwable" }
            record(this, "failed", observed, type, assertion = assertion, elapsedMs = elapsed())
        }

        fun elapsed(): Long = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - startedNs)
    }

    @Synchronized
    private fun record(
        active: Operation,
        phase: String,
        observed: Map<String, Any?>? = null,
        failureType: String? = null,
        skipReason: String? = null,
        assertion: String? = null,
        elapsedMs: Long? = null,
    ): Long? {
        if (directory == null || experimentId == null || !attemptIdentifier.matches(experimentId)) return null
        val number = ++sequence
        val fields = mutableListOf(
            "\"schemaVersion\":1", "\"experimentId\":${token(experimentId)}",
            "\"module\":\"vpn\"", "\"task\":\":vpn:testDebugUnitTest\"",
            "\"methodId\":${token(methodId)}", "\"instanceId\":${token(instanceId)}", "\"sequence\":$number",
            "\"operationSequence\":${active.startSequence ?: number}",
            "\"operation\":${token(active.operation)}", "\"phase\":${token(phase)}",
            "\"at\":\"${Instant.now()}\"", "\"expected\":${observations(active.expected)}",
        )
        active.limitMs?.let { fields.add("\"limitMs\":$it") }
        if (active.expectedFailure) fields.add("\"expectedFailure\":true")
        if (observed != null) {
            fields.add("\"elapsedMs\":${elapsedMs ?: active.elapsed()}")
            fields.add("\"observed\":${observations(observed)}")
        }
        failureType?.let { fields.add("\"failureType\":${token(it)}") }
        skipReason?.let { fields.add("\"skipReason\":${token(it)}") }
        assertion?.let { fields.add("\"assertion\":${token(it)}") }
        try {
            Files.createDirectories(directory)
            val line = fields.joinToString(",", "{", "}\n").toByteArray(Charsets.UTF_8)
            Files.write(directory.resolve("$instanceId.jsonl"), line, CREATE, APPEND)
        } catch (_: IOException) {
            System.err.println("vpn-test-evidence-write-failed")
        }
        return number
    }

    private fun observations(values: Map<String, Any?>): String =
        values.entries.joinToString(",", "{", "}") { (name, value) ->
            require(value == null || value is Boolean || value is Int || value is Long)
            "${token(name)}:$value"
        }

    private fun token(value: String): String {
        require(value.matches(safeIdentifier))
        return "\"$value\""
    }

    private companion object {
        val attemptIdentifier = Regex("[a-f0-9]{32}")
        val safeIdentifier = Regex("[A-Za-z0-9_.#-]+")
        val junitAssertions = setOf("assertTrue", "assertFalse", "assertNull", "assertNotNull", "assertSame", "assertEquals",
            "assertArrayEquals", "assertThrows")
    }
}
