package org.adaptivedpi.android.ui

import org.adaptivedpi.android.vpn.diagnostics.DiagnosticCode
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticEvent
import org.adaptivedpi.android.vpn.diagnostics.VpnEventHistoryState
import org.adaptivedpi.android.vpn.diagnostics.VpnEventType

/** События для плашки на главном экране. */
internal val DiagnosticEvent.isCrashNotice: Boolean
    get() = code == DiagnosticCode.AppCrash || code == DiagnosticCode.VpnInterrupted ||
        code == DiagnosticCode.ProcessExitNative || code == DiagnosticCode.ProcessExitAnr

internal data class CrashBannerNotice(val event: DiagnosticEvent, val explainsVpnStop: Boolean)

internal fun crashBannerNotice(
    events: List<DiagnosticEvent>,
    history: VpnEventHistoryState,
    canStartVpn: Boolean,
): CrashBannerNotice? {
    val notices = events.filter { it.isCrashNotice && !it.acknowledged }
    val currentCrash = if (canStartVpn) currentVpnCrash(notices, history) else null
    return if (currentCrash != null) {
        CrashBannerNotice(currentCrash, explainsVpnStop = true)
    } else {
        (notices.firstOrNull { it.vpnStopped } ?: notices.firstOrNull())
            ?.let { CrashBannerNotice(it, explainsVpnStop = false) }
    }
}

private fun currentVpnCrash(
    notices: List<DiagnosticEvent>,
    history: VpnEventHistoryState,
): DiagnosticEvent? {
    if (!history.loaded || history.storageError || history.unreadableRecords > 0 ||
        history.droppedCritical > 0 || history.droppedInformational > 0
    ) return null
    // Восстановленные ProcessCrash/InterruptedSession могут быть записаны позже другого сеанса.
    val latest = history.entries.firstOrNull {
        it.sessionId != null && (it.type in sessionStarted || it.type in sessionEnding)
    } ?: return null
    if (latest.type !in sessionStarted) return null
    return notices.firstOrNull { notice ->
        notice.code == DiagnosticCode.AppCrash && notice.vpnStopped && history.entries.any {
            it.id == notice.id && it.sessionId == latest.sessionId && it.type == VpnEventType.ProcessCrash
        }
    }
}

private val sessionStarted = setOf(
    VpnEventType.StartRequested, VpnEventType.Started, VpnEventType.TransportTunCreated,
)

private val sessionEnding = setOf(
    VpnEventType.StopFromApp, VpnEventType.StopFromNotification, VpnEventType.Stopped,
    VpnEventType.StartError, VpnEventType.StopError, VpnEventType.SystemRevoked, VpnEventType.UnexpectedStop,
    VpnEventType.TransportStopped, VpnEventType.TransportTunClosed,
)

internal fun diagnosticDialogEvent(events: List<DiagnosticEvent>, selectedEventId: String?): DiagnosticEvent? {
    if (selectedEventId != null) return events.firstOrNull { it.id.toString() == selectedEventId }
    return events.firstOrNull {
        !it.acknowledged && it.code != DiagnosticCode.VpnCleanupDelayed && !it.isCrashNotice
    }
}
