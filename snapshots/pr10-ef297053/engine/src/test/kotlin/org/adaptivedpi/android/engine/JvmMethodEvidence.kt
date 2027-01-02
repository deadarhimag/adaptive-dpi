package org.adaptivedpi.android.engine

import org.adaptivedpi.android.testing.JvmMethodJournal
import java.nio.file.Path
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Future
import java.util.concurrent.TimeUnit
import java.util.concurrent.TimeoutException

internal class JvmMethodEvidence(private val journal: JvmMethodJournal) {
    constructor(experimentId: String, root: Path, methodId: String) :
        this(JvmMethodJournal.engineFixture(experimentId, root, methodId))

    fun await(
        operation: String,
        latch: CountDownLatch,
        limitMs: Long,
        assertion: Boolean = true,
        expectInterrupt: Boolean = false,
    ) {
        val started = journal.start(operation, limitMs, expectInterrupt)
        val released = try {
            latch.await(limitMs, TimeUnit.MILLISECONDS)
        } catch (failure: InterruptedException) {
            journal.finishWait(started, expectInterrupt, "interrupted")
            throw failure
        }
        val elapsedMs = journal.finishWait(started, released && !expectInterrupt,
            if (released) "assertion" else "timeout")
        if (!released) {
            val message = "$operation expected=released observed=waiting elapsedMs=$elapsedMs limitMs=$limitMs"
            if (assertion) throw AssertionError(message)
            error(message)
        }
    }

    fun <T> result(operation: String, future: Future<T>, limitMs: Long): T {
        val started = journal.start(operation, limitMs, false)
        val value = try {
            future.get(limitMs, TimeUnit.MILLISECONDS)
        } catch (failure: Exception) {
            val kind = when (failure) {
                is TimeoutException -> "timeout"
                is InterruptedException -> "interrupted"
                else -> "future-failed"
            }
            val elapsedMs = journal.finishWait(started, false, kind)
            if (failure is TimeoutException) {
                val timeout = TimeoutException(
                    "$operation expected=completed observed=pending elapsedMs=$elapsedMs limitMs=$limitMs"
                )
                timeout.initCause(failure)
                throw timeout
            }
            throw failure
        }
        journal.finishWait(started, true, "other")
        return value
    }

    fun start(operation: String, limitMs: Long) = journal.start(operation, limitMs, false)
}
