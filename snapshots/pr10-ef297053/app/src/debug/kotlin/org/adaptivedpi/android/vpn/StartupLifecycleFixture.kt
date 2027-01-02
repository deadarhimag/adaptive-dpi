package org.adaptivedpi.android.vpn

import java.util.UUID

/** App debug fixture. The instrumentation does not access the package-private probe directly. */
internal class StartupLifecycleFixture(session: UUID, mode: Mode) : AutoCloseable {
    enum class Mode { NONE, RECHECK, THREAD_LAUNCH }

    private val probe = StartupLifecycleProbe.arm(session, StartupLifecycleProbe.Fault.valueOf(mode.name))
    private val receipt = try {
        TransportTestHooks.armS1TerminalReceipt(session)
    } catch (failure: Throwable) {
        probe.close()
        throw failure
    }

    val workerStarts get() = probe.count(StartupLifecycleProbe.Stage.WORKER)
    val aborts get() = probe.count(StartupLifecycleProbe.Stage.ABORT)
    val finishes get() = probe.count(StartupLifecycleProbe.Stage.FINISH)
    val terminalCount get() = probe.terminals.get()
    val fullyReleased get() = probe.fullyReleased
    val hasOriginalFailure get() = probe.injectedFailure?.let { it === probe.primaryFailure } == true

    override fun close() {
        receipt.close()
        probe.close()
    }
}
