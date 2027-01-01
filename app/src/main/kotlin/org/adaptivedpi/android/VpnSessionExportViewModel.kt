package org.adaptivedpi.android

import android.os.SystemClock
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import org.adaptivedpi.android.vpn.VpnController
import org.adaptivedpi.android.vpn.VpnState

internal class VpnSessionExportViewModel : ViewModel() {
    private val currentReport = MutableStateFlow<VpnSessionExportReport?>(null)
    val report = currentReport.asStateFlow()
    private val waiting = MutableStateFlow(false)
    val pending = waiting.asStateFlow()
    private var capture: Job? = null

    init {
        viewModelScope.launch {
            VpnController.sessionTerminal.collect { terminal ->
                if (terminal != null) currentReport.value = currentReport.value?.withTerminal(terminal)
            }
        }
    }

    fun selectCurrentSession() {
        if (currentReport.value == null) {
            VpnController.currentSessionId?.let { currentReport.value = VpnSessionExportReport(it) }
        }
    }

    fun capture(point: SessionCapturePoint) {
        if (waiting.value) return
        selectCurrentSession()
        val selected = currentReport.value ?: return
        if (point == SessionCapturePoint.Baseline &&
            (selected.baseline?.sample != null || selected.afterEcho?.sample != null) ||
            point == SessionCapturePoint.AfterEcho && selected.afterEcho?.sample != null
        ) return
        val requestedAt = SystemClock.elapsedRealtimeNanos()
        val idAtRequest = VpnController.currentSessionId
        val wasReady = VpnController.state.value == VpnState.EngineRunning
        waiting.value = true
        capture = viewModelScope.launch {
            try {
                val sample = if (wasReady && idAtRequest == selected.sessionId) {
                    VpnController.captureSessionPoll(
                        selected.sessionId, requestedAt,
                        includeBaselineFailures = point == SessionCapturePoint.Baseline,
                    )
                } else null
                val id = if (idAtRequest == selected.sessionId) VpnController.currentSessionId else idAtRequest
                currentReport.value = currentReport.value?.withCapture(point, id, requestedAt, sample, wasReady)
            } finally {
                waiting.value = false
            }
        }
    }

    fun clear() {
        capture?.cancel()
        currentReport.value = null
    }
}
