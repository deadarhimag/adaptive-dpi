package org.adaptivedpi.android

import androidx.test.core.app.ActivityScenario
import androidx.test.platform.app.InstrumentationRegistry
import kotlinx.coroutines.flow.filterNotNull
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.adaptivedpi.android.vpn.StartupLifecycleFixture
import org.adaptivedpi.android.vpn.VpnController
import org.adaptivedpi.android.vpn.VpnState
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticCode
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.UUID

class StartupOwnershipInstrumentedTest {
    @Test
    fun releasesActualStartupResourcesOnceAndRetainsPrimaryFailure() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val target = checkNotNull(InstrumentationRegistry.getArguments().getString("transportTarget"))
        ActivityScenario.launch(TransportTestActivity::class.java).use { scenario ->
            for (mode in listOf(
                StartupLifecycleFixture.Mode.RECHECK,
                StartupLifecycleFixture.Mode.THREAD_LAUNCH,
                StartupLifecycleFixture.Mode.NONE,
            )) {
                val run = start(scenario, target, mode)
                run.fixture.use { fixture ->
                    try {
                        if (mode == StartupLifecycleFixture.Mode.NONE) {
                            runBlocking {
                                withTimeout(20_000) {
                                    VpnController.state.first { it == VpnState.EngineRunning }
                                }
                            }
                            instrumentation.runOnMainSync { VpnController.stop() }
                        }
                        val terminal = runBlocking {
                            withTimeout(20_000) {
                                VpnController.sessionTerminal.filterNotNull().first { it.sessionId == run.session }
                            }
                        }
                        assertEquals(mode.name, 1, fixture.terminalCount)
                        assertTrue(mode.name, fixture.fullyReleased)
                        assertFalse(mode.name, terminal.cleanupIssue)
                        assertEquals(mode.name, true, terminal.tunInstalled)
                        assertEquals(mode.name, true, terminal.tunClosed)
                        assertEquals(mode.name, 1, fixture.finishes)
                        assertEquals(mode.name, if (mode == StartupLifecycleFixture.Mode.NONE) 1 else 0, fixture.workerStarts)
                        assertEquals(mode.name, if (mode == StartupLifecycleFixture.Mode.RECHECK) 1 else 0, fixture.aborts)
                        if (mode == StartupLifecycleFixture.Mode.NONE) {
                            assertEquals(VpnState.Idle, terminal.state)
                            assertNull(terminal.failure)
                        } else {
                            assertEquals(VpnState.StartFailed, terminal.state)
                            assertEquals(DiagnosticCode.EngineFailed, terminal.failure)
                            assertTrue(mode.name, fixture.hasOriginalFailure)
                        }
                    } finally {
                        instrumentation.runOnMainSync {
                            if (VpnController.currentSessionId == run.session) VpnController.stop()
                        }
                    }
                }
            }
        }
    }

    private data class StartupRun(val session: UUID, val fixture: StartupLifecycleFixture)

    private fun start(
        scenario: ActivityScenario<TransportTestActivity>,
        target: String,
        mode: StartupLifecycleFixture.Mode,
    ): StartupRun {
        lateinit var run: StartupRun
        scenario.onActivity { activity ->
            check(VpnController.state.value.canStart)
            val consent = VpnController.requestStart(activity, target)
            if (consent != null) {
                VpnController.abandonConsent(consent.id)
                error("Requires basic VPN consent")
            }
            check(VpnController.state.value == VpnState.Starting)
            val session = checkNotNull(VpnController.currentSessionId)
            run = StartupRun(session, StartupLifecycleFixture(session, mode))
        }
        return run
    }
}
