package org.adaptivedpi.android.vpn

import org.junit.Rule
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.yield
import org.adaptivedpi.android.vpn.diagnostics.CleanupIssue
import org.adaptivedpi.android.vpn.diagnostics.CleanupStep
import org.adaptivedpi.android.vpn.diagnostics.ExceptionKind
import org.adaptivedpi.android.vpn.diagnostics.VpnCleanupDetails
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.locks.ReentrantLock

class VpnShutdownTest {
    @get:Rule(order = Int.MIN_VALUE)
    internal val evidence = VpnTestEvidence()

    @Test
    fun blockedWorkerDoesNotHoldCommandOrDeadlineAndIsReleasedOnlyOnce() = runBlocking {
        val entered = CompletableDeferred<Unit>()
        val allowRelease = CountDownLatch(1)
        val timedOut = CompletableDeferred<Unit>()
        val completed = CompletableDeferred<Result<Int>>()
        var attempts = 0
        val shutdown = VpnShutdown(
            scope = this,
            delayMillis = 200,
            clock = { System.nanoTime() / 1_000_000 },
            release = {
                attempts++
                withContext(Dispatchers.IO) {
                    entered.complete(Unit)
                    check(evidence.awaitLatch("release-shutdown-worker", allowRelease, 5))
                    42
                }
            },
            onDelay = { timedOut.complete(Unit) },
            onComplete = { completed.complete(it) },
        )
        try {
            shutdown.start()
            shutdown.start()
            assertTrue(shutdown.started)
            awaitSignals("warn-while-shutdown-is-blocked", 3_000, "entered" to entered, "warned" to timedOut) {
                entered.await()
                timedOut.await()
            }
            assertEquals(1, attempts)
            assertFalse(completed.isCompleted)
        } finally {
            allowRelease.countDown()
        }
        assertEquals(42, awaitSignals("complete-shutdown-after-release", 3_000, "completed" to completed) {
            completed.await().getOrThrow()
        })
    }

    @Test
    fun completionCancelsDeadlineObserver() = runBlocking {
        var timedOut = false
        val completed = CompletableDeferred<Result<String>>()
        val shutdown = VpnShutdown(this, 4_000, { 0L }, { "released" }, { timedOut = true }, { completed.complete(it) })
        shutdown.start()
        assertEquals("released", awaitSignals("complete-fast-shutdown", 3_000, "completed" to completed) {
            completed.await().getOrThrow()
        })
        assertFalse(timedOut)
    }

    @Test
    fun idleRequiresBothResourceAndServiceConfirmationAt100ms3sAnd6s() = runBlocking {
        for (elapsed in listOf(100L, 3_000L, 6_000L)) {
            var now = 0L
            var warnings = 0
            val resourcesReleased = CompletableDeferred<Unit>()
            val serviceDestroyed = CompletableDeferred<Unit>()
            val completed = CompletableDeferred<Unit>()
            val lifecycle = VpnLifecycle()
            val id = "session"
            val shutdown = VpnShutdown(this, 4_000, { now }, {
                resourcesReleased.await()
                serviceDestroyed.await()
            }, {
                warnings++
                lifecycle.cleanupDelayed(id, "Android")
                assertEquals(VpnState.Stopping, lifecycle.state.value)
                assertFalse(lifecycle.beginConsent("overlap"))
            }, {
                it.getOrThrow()
                lifecycle.serviceEnded(id, VpnEvent.ServiceDestroyed)
                completed.complete(Unit)
            })
            assertTrue(lifecycle.beginConsent(id))
            lifecycle.update(id, VpnEvent.StartRequested)
            assertTrue(lifecycle.attachService(id, shutdown::start))
            lifecycle.stop()
            resourcesReleased.complete(Unit)
            yield()
            assertFalse(completed.isCompleted)
            assertFalse(lifecycle.beginConsent("still-stopping"))

            now = elapsed
            serviceDestroyed.complete(Unit)
            awaitSignals("complete-after-service-destroyed", 3_000, "completed" to completed) { completed.await() }
            assertEquals(if (elapsed >= 4_000) 1 else 0, warnings)
            assertEquals(VpnState.Idle, lifecycle.state.value)
            assertEquals(null, lifecycle.cleanupDelay.value)
            assertTrue(lifecycle.beginConsent("restart"))
        }
    }

    @Test
    fun blockedTransportPollDoesNotDelayStopSignalOrReleaseOwnershipEarly() = runBlocking {
        val pollingIo = Dispatchers.IO.limitedParallelism(1)
        val stopIo = Dispatchers.IO.limitedParallelism(1)
        val pollEntered = CompletableDeferred<Unit>()
        val stopReached = CompletableDeferred<Unit>()
        val releasePoll = CountDownLatch(1)
        val poll = launch(pollingIo) {
            pollEntered.complete(Unit)
            check(evidence.awaitLatch("release-transport-poll", releasePoll, 5))
        }
        try {
            awaitSignals("enter-transport-poll", 3_000, "entered" to pollEntered) { pollEntered.await() }
            val stopping = launch {
                requestStopAndAwaitPoll(poll) {
                    withContext(stopIo) { stopReached.complete(Unit) }
                }
            }
            awaitSignals("reach-stop-with-poll-still-running", 3_000, "stopReached" to stopReached) { stopReached.await() }
            assertFalse(stopping.isCompleted)
            releasePoll.countDown()
            awaitSignals("finish-stop-after-poll-release", 3_000, "stopping" to stopping) { stopping.join() }
            assertTrue(poll.isCompleted)
        } finally {
            releasePoll.countDown()
        }
    }

    @Test(timeout = 12_000)
    fun sharedBridgeLockModelDelaysStopSignalUntilPollUnlocksWithoutReleasingOwnershipEarly() = runBlocking {
        // Модель общей блокировки bridge.c. JNI и рабочий цикл HEV здесь не запущены.
        val bridgeLock = ReentrantLock()
        val pollHasLock = CompletableDeferred<Unit>()
        val allowPollExit = CountDownLatch(1)
        val stopFoundBusyLock = CompletableDeferred<Boolean>()
        val stopSent = CompletableDeferred<Unit>()
        val warned = CompletableDeferred<Unit>()
        val completed = CompletableDeferred<Result<Unit>>()
        val lifecycle = VpnLifecycle()
        val id = "process:00000000-0000-0000-0000-000000000001"
        val pollIo = Dispatchers.IO.limitedParallelism(1)
        val stopIo = Dispatchers.IO.limitedParallelism(1)
        val poll = launch(pollIo) {
            evidence.perform("poll-holds-bridge-lock") {
                check(bridgeLock.tryLock(5, TimeUnit.SECONDS))
                try {
                    pollHasLock.complete(Unit)
                    check(evidence.awaitLatch("release-bridge-poll", allowPollExit, 5))
                } finally {
                    bridgeLock.unlock()
                }
            }
        }
        val shutdown = VpnShutdown(
            scope = this,
            delayMillis = 100,
            clock = { System.nanoTime() / 1_000_000 },
            release = {
                requestStopAndAwaitPoll(poll) {
                    withContext(stopIo) {
                        val immediatelyAcquired = bridgeLock.tryLock()
                        if (immediatelyAcquired) bridgeLock.unlock()
                        stopFoundBusyLock.complete(!immediatelyAcquired)
                        evidence.perform("stop-uses-bridge-lock", 5_000) {
                            check(bridgeLock.tryLock(5, TimeUnit.SECONDS))
                            try {
                                stopSent.complete(Unit)
                            } finally {
                                bridgeLock.unlock()
                            }
                        }
                    }
                }
            },
            onDelay = {
                lifecycle.cleanupDelayed(id, CleanupStep.NativeStop.title)
                warned.complete(Unit)
            },
            onComplete = {
                it.onSuccess { lifecycle.serviceEnded(id, VpnEvent.ServiceDestroyed) }
                completed.complete(it)
            },
        )
        try {
            awaitSignals("poll-owns-bridge-lock", 3_000, "pollHasLock" to pollHasLock) { pollHasLock.await() }
            assertTrue(lifecycle.beginConsent(id))
            lifecycle.update(id, VpnEvent.StartRequested)
            assertTrue(lifecycle.attachService(id, shutdown::start))
            lifecycle.update(id, VpnEvent.ServiceStarted)
            val sessionId = checkNotNull(lifecycle.currentSessionId)
            lifecycle.stop()
            lifecycle.stop()

            awaitSignals("warn-while-bridge-lock-is-owned", 3_000, "busyObserved" to stopFoundBusyLock, "warned" to warned) {
                assertTrue("stop must find the bridge lock held by poll", stopFoundBusyLock.await())
                warned.await()
            }
            assertEquals(CleanupStep.NativeStop.title, lifecycle.cleanupDelay.value)
            assertEquals(VpnState.Stopping, lifecycle.state.value)
            assertEquals(sessionId, lifecycle.currentSessionId)
            assertFalse(stopSent.isCompleted)
            assertFalse(completed.isCompleted)
            assertFalse(lifecycle.beginConsent("overlap"))
            allowPollExit.countDown()

            awaitSignals("finish-stop-and-cleanup", 3_000, "stopSent" to stopSent, "completed" to completed) {
                stopSent.await()
                completed.await().getOrThrow()
            }
            assertTrue(poll.isCompleted)
            assertEquals(VpnState.Idle, lifecycle.state.value)
            assertEquals(null, lifecycle.currentSessionId)
            assertTrue(lifecycle.beginConsent("restart"))
        } finally {
            allowPollExit.countDown()
        }
    }

    @Test
    fun oneFailedReleaseDoesNotPreventOtherCleanupStepsOrReporting() {
        val steps = mutableListOf<String>()
        releaseVpnResources(
            { step, _ -> steps += "cleanup error ${step.name}" },
            CleanupStep.TunClose to { throw IOException("Тестовый отказ") },
            CleanupStep.ForegroundNotification to { steps += "foreground" },
            CleanupStep.ActiveMarker to { steps += "marker" },
        )
        assertEquals(listOf("foreground", "marker", "cleanup error TunClose"), steps)
    }

    @Test
    fun restartRequiresConfirmationForEachCriticalCleanupStep() = runBlocking {
        val steps = CleanupStep.entries
        val auxiliary = setOf(CleanupStep.ActiveMarker, CleanupStep.TransportSnapshot, CleanupStep.ForegroundNotification)
        for (failed in steps) {
            val lifecycle = VpnLifecycle()
            val completed = CompletableDeferred<VpnCleanupDetails>()
            val visited = mutableListOf<CleanupStep>()
            val shutdown = VpnShutdown(
                scope = this,
                delayMillis = 2_000,
                clock = { System.nanoTime() / 1_000_000 },
                release = {
                    val issues = mutableListOf<CleanupIssue>()
                    val operations = steps.map { step ->
                        step to {
                            visited.add(step)
                            if (step == failed) throw IOException("Тестовый отказ")
                        }
                    }
                    releaseVpnResources(
                        { step, _ -> issues.add(CleanupIssue(step, ExceptionKind.IOException)) },
                        *operations.toTypedArray(),
                    )
                    VpnCleanupDetails(null, 0, true, true, 0, null, 0, 0, issues)
                },
                onDelay = { error("Задержка очистки $failed") },
                onComplete = { result ->
                    val details = result.getOrThrow()
                    val terminal = if (details.incomplete) VpnEvent.CleanupFailed else VpnEvent.ServiceDestroyed
                    lifecycle.serviceEnded("session", terminal, released = !details.incomplete)
                    completed.complete(details)
                },
            )
            assertTrue(lifecycle.beginConsent("session"))
            lifecycle.update("session", VpnEvent.StartRequested)
            assertTrue(lifecycle.attachService("session", shutdown::start))
            lifecycle.stop()
            assertFalse(lifecycle.beginConsent("early"))
            val details = awaitSignals("deliver-cleanup-issues", 2_000, "completed" to completed) { completed.await() }
            assertEquals(steps, visited)
            assertEquals(listOf(failed), details.issues.map { it.step })
            assertEquals(failed in auxiliary, lifecycle.beginConsent("next"))
        }
    }

    @Test
    fun criticalStopMakesManualRestartAvailableAfterTheOldServiceEnds() {
        val lifecycle = VpnLifecycle()
        assertTrue(lifecycle.beginConsent("running"))
        lifecycle.update("running", VpnEvent.StartRequested)
        assertTrue(lifecycle.attachService("running") {})
        lifecycle.update("running", VpnEvent.ServiceStarted)
        lifecycle.serviceEnded("running", VpnEvent.CriticalFailure)
        assertEquals(VpnState.Failed, lifecycle.state.value)
        assertTrue(lifecycle.beginConsent("manual"))
        lifecycle.update("manual", VpnEvent.StartRequested)
        assertEquals(VpnState.Starting, lifecycle.state.value)
    }
    private suspend fun <T> awaitSignals(
        operation: String,
        limitMs: Long,
        vararg signals: Pair<String, kotlinx.coroutines.Job>,
        action: suspend () -> T,
    ): T = evidence.watch(
        operation, signals.associate { (name, _) -> name to true }, limitMs,
        { signals.associate { (name, job) -> name to job.isCompleted } },
    ) { withTimeout(limitMs) { action() } }

}
