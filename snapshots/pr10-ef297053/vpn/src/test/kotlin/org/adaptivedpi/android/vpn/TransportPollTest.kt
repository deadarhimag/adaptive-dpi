package org.adaptivedpi.android.vpn

import org.junit.Rule
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Test
import java.util.concurrent.CountDownLatch

class TransportPollTest {
    @get:Rule(order = Int.MIN_VALUE)
    internal val evidence = VpnTestEvidence()

    @Test(timeout = 8_000)
    fun warnsOnOwnerContextWhileIoIsBlockedThenReturnsActualResult() = runBlocking {
        val entered = CompletableDeferred<Unit>()
        val warned = CompletableDeferred<Thread>()
        val allowReturn = CountDownLatch(1)
        val ownerThread = Thread.currentThread()
        var warnings = 0
        val result = async {
            observeTransportPoll(30, { warnings++; warned.complete(Thread.currentThread()) }) {
                withContext(Dispatchers.IO) {
                    entered.complete(Unit)
                    check(evidence.awaitLatch("release-blocked-poll", allowReturn, 4))
                    42
                }
            }
        }
        try {
            evidence.watch(
                "warn-on-poll-owner", mapOf("pollEntered" to true, "warningDelivered" to true), 2_000,
                { mapOf("pollEntered" to entered.isCompleted, "warningDelivered" to warned.isCompleted) },
            ) {
                withTimeout(2_000) {
                    entered.await()
                    assertEquals("warning must be delivered on the owning context", ownerThread, warned.await())
                }
            }
            assertFalse(result.isCompleted)
        } finally {
            allowReturn.countDown()
        }
        var returned: Int? = null
        evidence.watch(
            "return-value-after-poll-release", mapOf("value" to 42),
            observed = { mapOf("value" to returned, "completed" to result.isCompleted) },
        ) {
            returned = result.await()
            assertEquals(42, returned)
        }
        assertEquals(1, warnings)
    }

    @Test
    fun fastPollCancelsWarning() = runBlocking {
        var warnings = 0
        assertEquals(7, observeTransportPoll(1_000, { warnings++ }) { 7 })
        assertEquals(0, warnings)
    }
}
