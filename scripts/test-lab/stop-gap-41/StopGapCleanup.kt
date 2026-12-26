package org.adaptivedpi.android

import org.adaptivedpi.android.vpn.VpnState
import java.io.Closeable
import java.util.UUID

internal data class StopGapResources(val state: VpnState, val owner: UUID?, val resourcesBlocked: Boolean) {
    val controllerReleased: Boolean get() = state.canStart && owner == null && !resourcesBlocked
}

internal fun withStopGapCleanup(
    stopAndWait: () -> Unit,
    snapshot: () -> StopGapResources,
    report: (String) -> Unit,
    scenario: () -> Unit,
) {
    // use сохраняет первичное исключение и прикрепляет отказы очистки через suppressed.
    // Внешняя проверка выполняется и после исключения или тайм-аута внутренней.
    Closeable {
        val result = snapshot()
        val message = "cleanup $result controllerReleased=${result.controllerReleased}"
        report(message)
        check(result.controllerReleased && result.state == VpnState.Idle) { message }
    }.use {
        Closeable { stopAndWait() }.use { scenario() }
    }
}
