package org.adaptivedpi.android.vpn.diagnostics

import android.content.res.Resources
import org.adaptivedpi.android.engine.TransportCategory
import org.adaptivedpi.android.vpn.R

// Ресурсы для интерфейса. Технические отчёты используют собственное представление.
val DiagnosticCode.descriptionRes: Int
    get() = when (this) {
        DiagnosticCode.ConsentFailed -> R.string.diagnostic_code_consent_failed
        DiagnosticCode.VpnStartFailed -> R.string.diagnostic_code_vpn_start_failed
        DiagnosticCode.ForegroundFailed -> R.string.diagnostic_code_foreground_failed
        DiagnosticCode.TunnelFailed -> R.string.diagnostic_code_tunnel_failed
        DiagnosticCode.TransportApplicationUnavailable -> R.string.diagnostic_code_transport_application_unavailable
        DiagnosticCode.TransportIpv4Unavailable -> R.string.diagnostic_code_transport_ipv4_unavailable
        DiagnosticCode.VpnCleanupFailed -> R.string.diagnostic_code_vpn_cleanup_failed
        DiagnosticCode.VpnCleanupDelayed -> R.string.diagnostic_code_vpn_cleanup_delayed
        DiagnosticCode.VpnUnexpectedStop -> R.string.diagnostic_code_vpn_unexpected_stop
        DiagnosticCode.VpnInterrupted -> R.string.diagnostic_code_vpn_interrupted
        DiagnosticCode.EngineFailed -> R.string.diagnostic_code_engine_failed
        DiagnosticCode.EngineHung -> R.string.diagnostic_code_engine_hung
        DiagnosticCode.AppCrash -> R.string.diagnostic_code_app_crash
        DiagnosticCode.ProcessExitNative -> R.string.diagnostic_code_process_exit_native
        DiagnosticCode.ProcessExitAnr -> R.string.diagnostic_code_process_exit_anr
        DiagnosticCode.ProcessExitLowMemory -> R.string.diagnostic_code_process_exit_low_memory
        DiagnosticCode.ProcessExitMemoryLimiter -> R.string.diagnostic_code_process_exit_memory_limiter
        DiagnosticCode.ProcessExitResources -> R.string.diagnostic_code_process_exit_resources
        DiagnosticCode.ProcessExitSignaled -> R.string.diagnostic_code_process_exit_signaled
        DiagnosticCode.NotificationSettingsFailed -> R.string.diagnostic_code_notification_settings_failed
        DiagnosticCode.SaveFailed -> R.string.diagnostic_code_save_failed
        DiagnosticCode.ShareFailed -> R.string.diagnostic_code_share_failed
    }

val VpnEventType.descriptionRes: Int
    get() = when (this) {
        VpnEventType.PermissionRequested -> R.string.diagnostic_event_permission_requested
        VpnEventType.PermissionGranted -> R.string.diagnostic_event_permission_granted
        VpnEventType.PermissionDenied -> R.string.diagnostic_event_permission_denied
        VpnEventType.PermissionAbandoned -> R.string.diagnostic_event_permission_abandoned
        VpnEventType.PermissionAlreadyGranted -> R.string.diagnostic_event_permission_already_granted
        VpnEventType.PermissionUnavailable -> R.string.diagnostic_event_permission_unavailable
        VpnEventType.PermissionError -> R.string.diagnostic_event_permission_error
        VpnEventType.StartRequested -> R.string.diagnostic_event_start_requested
        VpnEventType.Started -> R.string.diagnostic_event_started
        VpnEventType.StopFromApp -> R.string.diagnostic_event_stop_from_app
        VpnEventType.StopFromNotification -> R.string.diagnostic_event_stop_from_notification
        VpnEventType.Stopped -> R.string.diagnostic_event_stopped
        VpnEventType.SystemRevoked -> R.string.diagnostic_event_system_revoked
        VpnEventType.StartError -> R.string.diagnostic_event_start_error
        VpnEventType.StopError -> R.string.diagnostic_event_stop_error
        VpnEventType.UnexpectedStop -> R.string.diagnostic_event_unexpected_stop
        VpnEventType.ProcessCrash -> R.string.diagnostic_event_process_crash
        VpnEventType.InterruptedSession -> R.string.diagnostic_event_interrupted_session
        VpnEventType.ActivityRestored -> R.string.diagnostic_event_activity_restored
        VpnEventType.ProcessStateRestored -> R.string.diagnostic_event_process_state_restored
        VpnEventType.TransportTunCreated -> R.string.diagnostic_event_transport_tun_created
        VpnEventType.ApplicationRoutesConfigured -> R.string.diagnostic_event_application_routes_configured
        VpnEventType.TransportInitializing -> R.string.diagnostic_event_transport_initializing
        VpnEventType.TransportStarted -> R.string.diagnostic_event_transport_started
        VpnEventType.TransportTraffic -> R.string.diagnostic_event_transport_traffic
        VpnEventType.TransportOperationFailed -> R.string.diagnostic_event_transport_operation_failed
        VpnEventType.TransportNetworkLost -> R.string.diagnostic_event_transport_network_lost
        VpnEventType.TransportNetworkChanged -> R.string.diagnostic_event_transport_network_changed
        VpnEventType.TransportStopped -> R.string.diagnostic_event_transport_stopped
        VpnEventType.TransportTunClosed -> R.string.diagnostic_event_transport_tun_closed
        VpnEventType.TransportPollDelayed -> R.string.diagnostic_event_transport_poll_delayed
    }

val CleanupStep.labelRes: Int
    get() = when (this) {
        CleanupStep.NativeStop -> R.string.diagnostic_cleanup_step_native_stop
        CleanupStep.NativeRelease -> R.string.diagnostic_cleanup_step_native_release
        CleanupStep.RelayClose -> R.string.diagnostic_cleanup_step_relay_close
        CleanupStep.RelayWait -> R.string.diagnostic_cleanup_step_relay_wait
        CleanupStep.TunClose -> R.string.diagnostic_cleanup_step_tun_close
        CleanupStep.NetworkCallback -> R.string.diagnostic_cleanup_step_network_callback
        CleanupStep.TransportSnapshot -> R.string.diagnostic_cleanup_step_transport_snapshot
        CleanupStep.EngineMonitor -> R.string.diagnostic_cleanup_step_engine_monitor
        CleanupStep.EngineTunnel -> R.string.diagnostic_cleanup_step_engine_tunnel
        CleanupStep.EngineStop -> R.string.diagnostic_cleanup_step_engine_stop
        CleanupStep.ForegroundNotification -> R.string.diagnostic_cleanup_step_foreground_notification
        CleanupStep.ActiveMarker -> R.string.diagnostic_cleanup_step_active_marker
        CleanupStep.ServiceStop -> R.string.diagnostic_cleanup_step_service_stop
        CleanupStep.StartupDrain -> R.string.diagnostic_cleanup_step_startup_drain
        CleanupStep.NativeExit -> R.string.diagnostic_cleanup_step_native_exit
        CleanupStep.PendingTcpClose -> R.string.diagnostic_cleanup_step_pending_tcp_close
    }

val DiagnosticEvent.connectionNoticeRes: Int
    get() = if (vpn.alwaysOn == KnownFlag.Yes && vpn.lockdown == KnownFlag.Yes) {
        R.string.diagnostic_connection_lockdown
    } else {
        R.string.diagnostic_connection_system
    }

private val DiagnosticCode.detailRes: Int
    get() = when (this) {
        DiagnosticCode.ConsentFailed -> R.string.diagnostic_detail_consent_failed
        DiagnosticCode.VpnStartFailed -> R.string.diagnostic_detail_vpn_start_failed
        DiagnosticCode.ForegroundFailed -> R.string.diagnostic_detail_foreground_failed
        DiagnosticCode.TunnelFailed -> R.string.diagnostic_detail_tunnel_failed
        DiagnosticCode.TransportApplicationUnavailable -> R.string.diagnostic_detail_transport_application_unavailable
        DiagnosticCode.TransportIpv4Unavailable -> R.string.diagnostic_detail_transport_ipv4_unavailable
        DiagnosticCode.VpnCleanupFailed -> R.string.diagnostic_detail_vpn_cleanup_failed
        DiagnosticCode.VpnCleanupDelayed -> R.string.diagnostic_detail_vpn_cleanup_delayed
        DiagnosticCode.VpnUnexpectedStop -> R.string.diagnostic_detail_vpn_unexpected_stop
        DiagnosticCode.VpnInterrupted -> R.string.diagnostic_detail_vpn_interrupted
        DiagnosticCode.EngineFailed -> R.string.diagnostic_detail_engine_failed
        DiagnosticCode.EngineHung -> R.string.diagnostic_detail_engine_hung
        DiagnosticCode.AppCrash -> R.string.diagnostic_detail_app_crash
        DiagnosticCode.ProcessExitNative,
        DiagnosticCode.ProcessExitAnr,
        DiagnosticCode.ProcessExitLowMemory,
        DiagnosticCode.ProcessExitMemoryLimiter,
        DiagnosticCode.ProcessExitResources,
        DiagnosticCode.ProcessExitSignaled,
        -> R.string.diagnostic_detail_process_exit
        DiagnosticCode.NotificationSettingsFailed -> R.string.diagnostic_detail_notification_settings_failed
        DiagnosticCode.SaveFailed -> R.string.diagnostic_detail_save_failed
        DiagnosticCode.ShareFailed -> R.string.diagnostic_detail_share_failed
    }

private val TransportCategory.descriptionRes: Int
    get() = when (this) {
        TransportCategory.TIMEOUT -> R.string.diagnostic_category_timeout
        TransportCategory.REFUSED -> R.string.diagnostic_category_refused
        TransportCategory.RESET -> R.string.diagnostic_category_reset
        TransportCategory.CLOSED -> R.string.diagnostic_category_closed
        TransportCategory.UNREACHABLE -> R.string.diagnostic_category_unreachable
        TransportCategory.DNS -> R.string.diagnostic_category_dns
        TransportCategory.CANCELLED -> R.string.diagnostic_category_cancelled
        TransportCategory.BACKPRESSURE -> R.string.diagnostic_category_backpressure
        TransportCategory.LIMIT -> R.string.diagnostic_category_limit
        TransportCategory.PROTECTION -> R.string.diagnostic_category_protection
        TransportCategory.SOCKET_SETUP -> R.string.diagnostic_category_socket_setup
        TransportCategory.TUN_IO -> R.string.diagnostic_category_tun_io
        TransportCategory.HEV_INIT -> R.string.diagnostic_category_hev_init
        TransportCategory.RELAY_PROTOCOL -> R.string.diagnostic_category_relay_protocol
        TransportCategory.CLEANUP -> R.string.diagnostic_category_cleanup
        TransportCategory.INTERNAL -> R.string.diagnostic_category_internal
        TransportCategory.UNKNOWN -> R.string.diagnostic_category_unknown
    }

private val TransportDropSource.descriptionRes: Int
    get() = when (this) {
        TransportDropSource.NATIVE -> R.string.diagnostic_drop_native
        TransportDropSource.BUSY -> R.string.diagnostic_drop_busy
        TransportDropSource.LIMIT -> R.string.diagnostic_drop_limit
        TransportDropSource.STORAGE -> R.string.diagnostic_drop_storage
    }

fun VpnJournalEvent.displayDetails(resources: Resources): String = buildString {
    appendLine(resources.getString(R.string.diagnostic_field_type, type.name))
    appendLine(resources.getString(R.string.diagnostic_field_event, id))
    sessionId?.let { appendLine(resources.getString(R.string.diagnostic_field_session, it)) }
    code?.let { appendLine(resources.getString(R.string.diagnostic_field_code, it.name, resources.getString(it.detailRes))) }
    state?.let { appendLine(resources.getString(R.string.diagnostic_field_vpn_state, it.name)) }
}.trimEnd()

fun TransportLogEntry.displayText(resources: Resources): String = with(failure) {
    resources.getString(
        R.string.diagnostic_transport_entry,
        firstTime, lastTime, category.level, site.subsystem, site.operation, journalCodeLabel,
        resources.getString(category.descriptionRes), category.name, category.disposition, repeats,
        site.protocol, site.direction, vpnState.name, sessionId,
    )
}

fun TransportSessionSummary.displayText(resources: Resources): String = buildString {
    val session = if (finished) R.string.diagnostic_transport_session_finished else R.string.diagnostic_transport_session_current
    appendLine(resources.getString(session, sessionId))
    appendLine(resources.getString(R.string.diagnostic_transport_failures, total, expected, unexpected, unknown))
    appendLine(resources.getString(R.string.diagnostic_transport_events, merged, dropped))
    if (dropsBySource.isNotEmpty()) {
        val sources = dropsBySource.entries.joinToString { "${resources.getString(it.key.descriptionRes)} ${it.value}" }
        appendLine(resources.getString(R.string.diagnostic_transport_drops, sources))
    }
    appendLine(resources.getString(R.string.diagnostic_transport_last_failure, lastFailure ?: "—"))
    for ((category, count) in byCategory) {
        appendLine("${resources.getString(category.descriptionRes)} (${category.name}) $count")
    }
    // Ранее сохранённые сводки потока уже содержат готовый технический текст.
    flowText?.let {
        appendLine()
        appendLine(it)
    }
}.trimEnd()
