package org.adaptivedpi.android.vpn

import android.content.Context
import android.content.Intent
import android.net.VpnService
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.withTimeoutOrNull
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticCode
import org.adaptivedpi.android.vpn.diagnostics.VpnDiagnostics
import org.adaptivedpi.android.vpn.diagnostics.VpnEventHistory
import org.adaptivedpi.android.vpn.diagnostics.VpnEventType
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import java.util.UUID

data class VpnConsentRequest(val id: String, val intent: Intent)

object VpnController {
    /** Действие Intent из уведомления «VPN отключён системой»: `MainActivity` запускает обычный путь согласия. */
    const val ACTION_RESTART = "org.adaptivedpi.android.VPN_RESTART"

    private val processId = UUID.randomUUID().toString()
    private val lifecycle = VpnLifecycle(VpnEventHistory::record)
    val state = lifecycle.state
    val resourcesBlocked = lifecycle.resourcesBlocked
    val cleanupDelay = lifecycle.cleanupDelay
    /** Идентификатор текущей операции VPN. Читать только в главном потоке. */
    val currentSessionId: UUID? get() = lifecycle.currentSessionId
    private val transportSnapshot = MutableStateFlow<TransportSnapshot?>(null)
    val transport = transportSnapshot.asStateFlow()
    val processIdentity get() = processId

    private val terminal = MutableStateFlow<VpnSessionTerminal?>(null)
    val sessionTerminal = terminal.asStateFlow()

    @Volatile
    var startupFailure: VpnStartupFailure? = null
        private set

    internal fun publishStartupFailure(value: VpnStartupFailure) {
        if (value.sessionId == currentSessionId) startupFailure = value
    }

    internal class PollRequest(
        val sessionId: UUID,
        val requestedAtNanos: Long,
        val includeBaselineFailures: Boolean,
    ) {
        val result = CompletableDeferred<VpnSessionPoll>()

        fun accepts(sample: VpnSessionPoll, activeId: UUID?, state: VpnState): Boolean =
            activeId == sessionId && state == VpnState.EngineRunning &&
                sample.snapshot.sessionId == sessionId && sample.snapshot.running &&
                sample.sampledAtNanos > requestedAtNanos &&
                (sample.baselineFailures == null || includeBaselineFailures && sample.baselineFailures.sessionId == sessionId)
    }

    private var pollRequest: PollRequest? = null

    /** Main. Ждём обычный опрос, начатый после запроса, без дополнительного обращения к движку. */
    suspend fun captureSessionPoll(id: UUID, requestedAtNanos: Long, includeBaselineFailures: Boolean): VpnSessionPoll? {
        if (pollRequest != null || !canReadSession(id)) return null
        val request = PollRequest(id, requestedAtNanos, includeBaselineFailures)
        pollRequest = request
        return try {
            withTimeoutOrNull(7_000) { request.result.await() }?.takeIf { canReadSession(id) }
        } finally {
            pollRequest = null
        }
    }

    private fun canReadSession(id: UUID) = currentSessionId == id && state.value == VpnState.EngineRunning

    internal fun pendingSessionPoll(id: String): PollRequest? =
        pollRequest?.takeIf { it.sessionId == id.toSessionUuid() }

    internal fun finishSessionPoll(request: PollRequest, sample: VpnSessionPoll) {
        if (pollRequest === request && request.accepts(sample, currentSessionId, state.value)) {
            request.result.complete(sample)
        }
    }

    internal fun publishSessionTerminal(value: VpnSessionTerminal) {
        terminal.value = value
    }

    fun activityRestored(previousProcessIdentity: String) {
        lifecycle.activityRestored(previousProcessIdentity == processId)
    }

    fun availability(context: Context): VpnAvailability = runCatching {
        if (resourcesBlocked.value) VpnAvailability.Unknown else observeVpnAvailability(context, state.value)
    }.getOrDefault(VpnAvailability.Unknown)

    // Запросы Activity и события службы обрабатываются в главном потоке.
    fun requestStart(context: Context, target: String? = null, applicationPackage: String? = null): VpnConsentRequest? {
        require(target == null || applicationPackage == null)
        val id = "$processId:${UUID.randomUUID()}"
        if (!lifecycle.beginConsent(id)) return null
        transportSnapshot.value = null
        startupFailure = null

        return try {
            val intent = VpnService.prepare(context)
            if (intent == null) {
                lifecycle.permissionResult(id, VpnEventType.PermissionAlreadyGranted)
                start(context, id, target, applicationPackage)
                null
            } else {
                VpnConsentRequest(id, intent)
            }
        } catch (exception: RuntimeException) {
            consentLaunchFailed(id, exception)
            null
        }
    }

    fun consentLaunched(id: String) = lifecycle.permissionResult(id, VpnEventType.PermissionRequested)

    fun completeConsent(context: Context, id: String, granted: Boolean, target: String? = null, applicationPackage: String? = null) {
        // В новом процессе восстанавливается только запрос, для которого Android доставил результат.
        if (!id.startsWith("$processId:")) lifecycle.beginConsent(id, restoring = true)
        if (!lifecycle.isAwaitingConsent(id)) return

        if (!granted) {
            lifecycle.update(id, VpnEvent.ConsentDenied)
            return
        }

        lifecycle.permissionResult(id, VpnEventType.PermissionGranted)
        try {
            // После диалога Android право могло уже перейти другому приложению.
            if (VpnService.prepare(context) == null) {
                start(context, id, target, applicationPackage)
            } else {
                lifecycle.update(id, VpnEvent.ConsentRevoked)
            }
        } catch (exception: RuntimeException) {
            consentLaunchFailed(id, exception)
        }
    }

    fun abandonConsent(id: String) {
        if (lifecycle.isAwaitingConsent(id)) lifecycle.update(id, VpnEvent.ConsentAbandoned)
    }

    fun consentLaunchFailed(id: String, exception: RuntimeException) {
        if (lifecycle.isAwaitingConsent(id)) {
            lifecycle.update(id, VpnEvent.ServiceFailed, DiagnosticCode.ConsentFailed)
            VpnDiagnostics.recordAsync(DiagnosticCode.ConsentFailed, exception)
        }
    }

    fun stop() = lifecycle.stop()

    internal fun stopFromNotification(id: String) = lifecycle.stop(id, fromNotification = true)
    internal fun attachService(id: String, stop: (userStopAccepted: Boolean) -> Unit) =
        lifecycle.attachService(id) { stop(lifecycle.acceptedUserStop(id)) }
    internal fun serviceStarted(id: String) = lifecycle.update(id, VpnEvent.ServiceStarted)
    internal fun selectNetwork(id: String) = lifecycle.selectNetwork(id)
    internal fun onSelectedNetworkEvent(context: SelectedNetworkContext, action: () -> Unit) =
        lifecycle.onSelectedNetworkEvent(context, action)
    internal fun clearSelectedNetwork(id: String) = lifecycle.clearSelectedNetwork(id)

    internal fun transportTunCreated(id: String) = lifecycle.update(id, VpnEvent.TransportTunCreated)
    internal fun updateTransport(snapshot: TransportSnapshot) { transportSnapshot.value = snapshot }
    internal fun engineConfirmed(id: String) = lifecycle.update(id, VpnEvent.EngineConfirmed)
    internal fun serviceStopping(id: String) = lifecycle.update(id, VpnEvent.StopRequested)
    internal fun cleanupDelayed(id: String, step: String) = lifecycle.cleanupDelayed(id, step)
    internal fun serviceEnded(id: String, event: VpnEvent, code: DiagnosticCode?, released: Boolean = true) =
        lifecycle.serviceEnded(id, event, code, released)

    private fun start(context: Context, id: String, target: String?, applicationPackage: String?) {
        lifecycle.update(id, VpnEvent.StartRequested)
        val intent = Intent(context, AdaptiveVpnService::class.java)
            .setAction(AdaptiveVpnService.ACTION_START)
            .putExtra(AdaptiveVpnService.EXTRA_SESSION_ID, id)
            .putExtra(AdaptiveVpnService.EXTRA_TARGET, target)
            .putExtra(AdaptiveVpnService.EXTRA_APPLICATION, applicationPackage)
        try {
            if (target != null) TransportTestHooks.recordFixtureStartupDefault(context, id)
            checkNotNull(context.startForegroundService(intent))
        } catch (exception: RuntimeException) {
            if (target != null) TransportTestHooks.takeFixtureStartupDefault(id)
            lifecycle.update(id, VpnEvent.ServiceFailed, DiagnosticCode.VpnStartFailed)
            VpnDiagnostics.recordAsync(DiagnosticCode.VpnStartFailed, exception)
        }
    }

}
