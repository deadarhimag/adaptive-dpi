package org.adaptivedpi.android.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.key
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.testTagsAsResourceId
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.annotation.DrawableRes
import androidx.annotation.StringRes
import org.adaptivedpi.android.DiagnosticExports
import org.adaptivedpi.android.R
import org.adaptivedpi.android.designsystem.AdaptiveIcons
import org.adaptivedpi.android.designsystem.AdaptivePanel
import org.adaptivedpi.android.designsystem.ListRowItem
import org.adaptivedpi.android.designsystem.PowerButton
import org.adaptivedpi.android.designsystem.Spacing
import org.adaptivedpi.android.designsystem.StatusBadge
import org.adaptivedpi.android.designsystem.StatusLevel
import org.adaptivedpi.android.designsystem.ThemeMode
import org.adaptivedpi.android.vpn.VpnState
import org.adaptivedpi.android.vpn.VpnAvailability
import org.adaptivedpi.android.vpn.TransportSnapshot
import org.adaptivedpi.android.vpn.ExperimentalTarget
import org.adaptivedpi.android.vpn.ExperimentalApplication
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticEvent
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticErrorReportSnapshot
import org.adaptivedpi.android.vpn.diagnostics.TransportJournalView
import org.adaptivedpi.android.vpn.diagnostics.VpnEventHistoryState
import java.util.Locale
import java.util.UUID

internal enum class Screen { Home, Diagnostics, Settings, Developer, About }

internal class NavigationItem(val screen: Screen, @DrawableRes val icon: Int, @StringRes val label: Int)

internal val navigationItems = listOf(
    NavigationItem(Screen.Home, AdaptiveIcons.Home, R.string.nav_home),
    NavigationItem(Screen.Diagnostics, AdaptiveIcons.Journal, R.string.diagnostics),
    NavigationItem(Screen.Settings, AdaptiveIcons.Settings, R.string.settings),
)

/** Пункт нижней панели, к которому относится экран. */
internal fun Screen.tab(): Screen = when (this) {
    Screen.Developer, Screen.About -> Screen.Settings
    else -> this
}

@OptIn(ExperimentalComposeUiApi::class)
@Composable
internal fun AdaptiveDpiApp(
    vpnState: VpnState,
    resourcesBlocked: Boolean,
    cleanupDelay: String?,
    vpnAvailability: VpnAvailability,
    themeMode: ThemeMode,
    diagnosticHistory: DiagnosticErrorReportSnapshot,
    diagnosticRequest: UUID?,
    onDiagnosticRequestHandled: () -> Unit,
    onDiagnosticAcknowledge: (UUID) -> Unit,
    onSaveDiagnostic: (DiagnosticEvent) -> Unit,
    onShareDiagnostic: (DiagnosticEvent) -> Unit,
    vpnEventHistory: VpnEventHistoryState,
    onClearVpnEventHistory: () -> Unit,
    onBuildCombinedReport: () -> String,
    onSaveCombinedReport: (String) -> Unit,
    onShareCombinedReport: (String) -> Unit,
    onStartVpn: () -> Unit,
    onStartTransport: (String) -> Unit,
    onStartApplicationTransport: (String) -> Unit,
    transport: TransportSnapshot?,
    transportJournal: TransportJournalView,
    transportPreview: List<String>?,
    transportPreparing: Boolean,
    onPrepareTransportJournal: () -> Unit,
    onSaveTransportJournal: (List<String>) -> Unit,
    onShareTransportJournal: (List<String>) -> Unit,
    onCancelTransportJournal: (List<String>) -> Unit,
    onStopVpn: () -> Unit,
    onVpnSettings: () -> Unit,
    onThemeChange: (ThemeMode) -> Unit,
    onNotificationSettings: () -> Unit,
    phoneLocale: Locale,
    onFollowPhoneLanguage: () -> Unit,
    clearingLogs: Boolean = false,
    logsEpoch: Long = 0,
    onClearLogs: () -> Unit = {},
    onSessionExport: (() -> Unit)? = null,
    sessionExportDialog: @Composable () -> Unit = {},
) {
    val diagnosticEvents = diagnosticHistory.entries
    var screen by rememberSaveable { mutableStateOf(Screen.Home) }
    var selectedEventId by key(logsEpoch) { rememberSaveable { mutableStateOf<String?>(null) } }
    var exportRequest by key(logsEpoch) { rememberSaveable { mutableStateOf<DiagnosticExportRequest?>(null) } }
    fun openExport(id: UUID, returnToReport: Boolean) {
        if (clearingLogs || logsEpoch != DiagnosticExports.epoch) return
        if (returnToReport) selectedEventId = id.toString()
        exportRequest = DiagnosticExportRequest(id)
    }
    LaunchedEffect(diagnosticRequest) {
        if (diagnosticRequest != null) {
            screen = Screen.Diagnostics
            selectedEventId = diagnosticRequest.toString()
            onDiagnosticRequestHandled()
        }
    }
    BackHandler(enabled = screen != Screen.Home) {
        screen = if (screen == Screen.About || screen == Screen.Developer) Screen.Settings else Screen.Home
    }

    val event = selectedDiagnosticEvent(diagnosticEvents, selectedEventId).takeUnless { clearingLogs }

    WindowFrame(screen, navigate = { screen = it }) { pair ->
        val links: @Composable () -> Unit = {
            SettingsLinks(
                onDeveloper = { screen = Screen.Developer },
                onAbout = { screen = Screen.About },
            )
        }
        when (screen) {
            Screen.Home -> {
                val notice = crashBannerNotice(diagnosticEvents, vpnEventHistory, vpnState.canStart).takeUnless { clearingLogs }
                HomePanes(
                    canPair = pair,
                    hasNotice = notice != null,
                    title = stringResource(R.string.app_name),
                    notice = {
                        if (notice != null) {
                            CrashBanner(
                                notice = notice,
                                canStartVpn = vpnState.canStart && !resourcesBlocked,
                                onStartVpn = onStartVpn,
                                onExport = { openExport(it, returnToReport = false) },
                                onClose = { onDiagnosticAcknowledge(notice.event.id) },
                            )
                        }
                    },
                ) {
                    HomeScreen(
                        vpnState = vpnState,
                        resourcesBlocked = resourcesBlocked,
                        cleanupDelay = cleanupDelay,
                        vpnAvailability = vpnAvailability,
                        onStartVpn = onStartVpn,
                        transport = transport,
                        onStopVpn = onStopVpn,
                        onVpnSettings = onVpnSettings,
                    )
                }
            }

            Screen.Settings -> BoxWithConstraints(
                modifier = Modifier.widthIn(max = Spacing.contentMaxWidth).fillMaxWidth(),
            ) {
                val horizontalPadding = if (maxWidth < 360.dp) Spacing.md else Spacing.lg
                ScreenContent(R.string.settings, horizontalPadding = horizontalPadding) {
                    SettingsScreen(
                        themeMode,
                        onThemeChange,
                        onNotificationSettings,
                        phoneLocale = phoneLocale,
                        onFollowPhoneLanguage = onFollowPhoneLanguage,
                        onDeveloper = { screen = Screen.Developer },
                        onAbout = { screen = Screen.About },
                    )
                    ClearLogsPanel(clearingLogs, onClearLogs)
                }
            }

            Screen.Developer -> SettingsChild(pair, links) {
                ScreenHeading(R.string.developer_title, { screen = Screen.Settings }, R.string.back_to_settings)
                DeveloperScreen(
                    canRun = vpnState.canStart && !resourcesBlocked,
                    onStartTransport = onStartTransport,
                    onStartApplicationTransport = onStartApplicationTransport,
                )
            }

            Screen.Diagnostics -> ScreenContent(
                R.string.diagnostics,
                modifier = Modifier
                    .testTag("diagnostics-content")
                    .semantics { testTagsAsResourceId = true },
            ) {
                if (!clearingLogs) key(logsEpoch) {
                    if (onSessionExport != null) {
                        OutlinedButton(onClick = onSessionExport, enabled = selectedEventId == null && exportRequest == null) {
                            Text(stringResource(R.string.session_export_title))
                        }
                    }
                    DiagnosticExport(
                        vpnEventHistory.loaded,
                        onBuildCombinedReport,
                        { if (logsEpoch == DiagnosticExports.epoch) onSaveCombinedReport(it) },
                        { if (logsEpoch == DiagnosticExports.epoch) onShareCombinedReport(it) },
                    )
                    VpnEventJournal(vpnEventHistory, onClearVpnEventHistory)
                }
                DiagnosticsScreen(vpnState, transport, resourcesBlocked)
                if (resourcesBlocked) Text(stringResource(R.string.vpn_cleanup_pending))
                cleanupDelay?.let { Text(stringResource(R.string.vpn_cleanup_delayed, it)) }
                VpnAvailabilityNotice(vpnAvailability, vpnState, onVpnSettings)
                TransportJournalPanel(
                    journal = transportJournal,
                    preview = transportPreview,
                    preparing = transportPreparing || clearingLogs,
                    onPrepare = onPrepareTransportJournal,
                    onSave = onSaveTransportJournal,
                    onShare = onShareTransportJournal,
                    onCancel = onCancelTransportJournal,
                )
                VpnStopHelp(onVpnSettings)
                if (!clearingLogs) DiagnosticHistory(diagnosticHistory) { selectedEventId = it.id.toString() }
            }

            Screen.About -> SettingsChild(pair, links) {
                ScreenHeading(R.string.about_title, { screen = Screen.Settings }, R.string.back_to_settings)
                AboutScreen()
            }
        }
    }
    if (event != null) {
        DiagnosticErrorDialog(
            event = event,
            canStartVpn = vpnState.canStart && !resourcesBlocked,
            canStopVpn = vpnState.canStop,
            onClose = {
                onDiagnosticAcknowledge(event.id)
                selectedEventId = null
            },
            exportOpen = exportRequest != null,
            onExport = { openExport(it, returnToReport = true) },
            onStartVpn = onStartVpn,
            onStopVpn = onStopVpn,
            onVpnSettings = onVpnSettings,
        )
    }
    val request = exportRequest.takeUnless { clearingLogs }
    if (request != null) {
        DiagnosticEventExport(
            request = request,
            events = diagnosticEvents,
            finish = {
                val current = logsEpoch == DiagnosticExports.epoch && exportRequest == request
                if (current) {
                    exportRequest = null
                    if (selectedEventId == request.eventId.toString() && request.resolve(diagnosticEvents) == null) {
                        selectedEventId = null
                    }
                }
                current
            },
            markUnavailable = {
                if (exportRequest == request) exportRequest = request.copy(unavailable = true)
            },
            onSave = onSaveDiagnostic,
            onShare = onShareDiagnostic,
        )
    } else if (!clearingLogs && event == null && selectedEventId != null) {
        DiagnosticUnavailableDialog { selectedEventId = null }
    } else if (!clearingLogs && event == null) {
        sessionExportDialog()
    }
}

@Composable
private fun ClearLogsPanel(clearing: Boolean, onClear: () -> Unit) {
    var confirm by rememberSaveable { mutableStateOf(false) }
    AdaptivePanel {
        OutlinedButton(onClick = { confirm = true }, enabled = !clearing, modifier = Modifier.fillMaxWidth()) {
            Text(stringResource(if (clearing) R.string.logs_clearing else R.string.logs_clear))
        }
    }
    if (confirm && !clearing) {
        AlertDialog(
            onDismissRequest = { confirm = false },
            title = { Text(stringResource(R.string.logs_clear_title)) },
            text = { Text(stringResource(R.string.logs_clear_message)) },
            confirmButton = {
                TextButton(onClick = {
                    confirm = false
                    onClear()
                }) { Text(stringResource(R.string.logs_clear)) }
            },
            dismissButton = {
                TextButton(onClick = { confirm = false }) { Text(stringResource(R.string.cancel)) }
            },
        )
    }
}

@Composable
private fun ScreenContent(
    title: Int,
    onBack: (() -> Unit)? = null,
    backLabel: Int = R.string.back_to_home,
    horizontalPadding: Dp = Spacing.xxl,
    modifier: Modifier = Modifier,
    content: @Composable ColumnScope.() -> Unit,
) {
    Column(
        modifier = modifier
            .widthIn(max = Spacing.contentMaxWidth)
            .fillMaxWidth()
            .verticalScroll(rememberScrollState())
            .padding(horizontal = horizontalPadding, vertical = Spacing.xxl),
        verticalArrangement = Arrangement.spacedBy(Spacing.lg),
    ) {
        ScreenHeading(title, onBack, backLabel)
        content()
    }
}

@Composable
private fun ScreenHeading(title: Int, onBack: (() -> Unit)?, backLabel: Int) {
    if (onBack != null) {
        TextButton(onClick = onBack) { Text(stringResource(backLabel)) }
    }
    Text(
        text = stringResource(title),
        style = MaterialTheme.typography.headlineMedium,
        modifier = Modifier.semantics { heading() },
    )
}

@Composable
private fun HomeScreen(
    vpnState: VpnState,
    resourcesBlocked: Boolean,
    cleanupDelay: String?,
    vpnAvailability: VpnAvailability,
    onStartVpn: () -> Unit,
    transport: TransportSnapshot?,
    onStopVpn: () -> Unit,
    onVpnSettings: () -> Unit,
) {
    val canStop = vpnState.canStop
    Column(
        modifier = Modifier.fillMaxWidth(),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(Spacing.md),
    ) {
        PowerButton(
            label = stringResource(if (canStop) R.string.vpn_stop else R.string.vpn_start),
            active = canStop,
            enabled = canStop || vpnState.canStart && !resourcesBlocked,
            onClick = if (canStop) onStopVpn else onStartVpn,
        )
        StatusBadge(stringResource(vpnTitle(vpnState)), vpnState.statusLevel())
    }

    AdaptivePanel {
        Text(
            text = stringResource(
                when {
                    vpnState == VpnState.TransportStarting -> R.string.vpn_transport_initializing
                    vpnState == VpnState.EngineRunning && transport?.applicationMode == true -> R.string.vpn_app_transport_scope
                    vpnState == VpnState.EngineRunning -> R.string.vpn_transport_scope
                    else -> R.string.vpn_test_scope
                },
            ),
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        if (resourcesBlocked) Text(stringResource(R.string.vpn_cleanup_pending))
        cleanupDelay?.let { Text(stringResource(R.string.vpn_cleanup_delayed, it)) }
    }

    VpnAvailabilityNotice(vpnAvailability, vpnState, onVpnSettings)

    if (cleanupDelay != null || vpnState == VpnState.Stopping || vpnState == VpnState.Failed || vpnState == VpnState.StartFailed) {
        VpnStopHelp(onVpnSettings)
    }

    AdaptivePanel {
        Text(stringResource(R.string.smart_bypass), style = MaterialTheme.typography.titleMedium)
        EngineStatus(vpnState, transport, resourcesBlocked)
    }
}

@Composable
private fun DeveloperScreen(
    canRun: Boolean,
    onStartTransport: (String) -> Unit,
    onStartApplicationTransport: (String) -> Unit,
) {
    if (!canRun) {
        AdaptivePanel { Text(stringResource(R.string.developer_unavailable)) }
        return
    }
    var application by rememberSaveable { mutableStateOf("com.android.chrome") }
    AdaptivePanel {
        Text(stringResource(R.string.vpn_app_transport_title), style = MaterialTheme.typography.titleMedium)
        Text(stringResource(R.string.vpn_app_transport_scope))
        OutlinedTextField(
            value = application,
            onValueChange = { if (it.length <= 223) application = it },
            label = { Text(stringResource(R.string.vpn_app_transport_package)) },
            singleLine = true,
        )
        OutlinedButton(
            onClick = { onStartApplicationTransport(application.trim()) },
            enabled = ExperimentalApplication.isPackageName(application.trim()),
        ) { Text(stringResource(R.string.vpn_app_transport_start)) }
    }
    var target by rememberSaveable { mutableStateOf("") }
    AdaptivePanel {
        Text(stringResource(R.string.vpn_transport_title), style = MaterialTheme.typography.titleMedium)
        Text(stringResource(R.string.vpn_transport_scope))
        OutlinedTextField(
            value = target,
            onValueChange = { if (it.length <= 15) target = it },
            label = { Text(stringResource(R.string.vpn_transport_address)) },
            singleLine = true,
        )
        OutlinedButton(
            onClick = { onStartTransport(target) },
            enabled = ExperimentalTarget.parse(target) != null,
        ) { Text(stringResource(R.string.vpn_transport_start)) }
    }
}

private fun VpnState.statusLevel(): StatusLevel = when (this) {
    VpnState.TestSessionRunning, VpnState.EngineRunning -> StatusLevel.Working
    VpnState.AwaitingConsent, VpnState.Starting, VpnState.TransportStarting, VpnState.Stopping -> StatusLevel.Fixing
    VpnState.StartFailed, VpnState.Failed -> StatusLevel.Error
    VpnState.Idle, VpnState.ConsentDenied, VpnState.ConsentRevoked -> StatusLevel.Unavailable
}

@Composable
private fun SettingsScreen(
    themeMode: ThemeMode,
    onThemeChange: (ThemeMode) -> Unit,
    onNotifications: () -> Unit,
    phoneLocale: Locale,
    onFollowPhoneLanguage: () -> Unit,
    onDeveloper: () -> Unit,
    onAbout: () -> Unit,
) {
    AdaptivePanel {
        AppearanceControls(themeMode, onThemeChange)
    }
    AdaptivePanel {
        LanguageSetting(phoneLocale, onFollowPhoneLanguage)
    }
    AdaptivePanel {
        Text(stringResource(R.string.notifications), style = MaterialTheme.typography.titleMedium)
        Text(stringResource(R.string.notifications_description), style = MaterialTheme.typography.bodyMedium)
    }
    AdaptivePanel {
        Text(stringResource(R.string.diagnostic_notifications), style = MaterialTheme.typography.titleMedium)
        Text(stringResource(R.string.diagnostic_notifications_description), style = MaterialTheme.typography.bodyMedium)
        OutlinedButton(onClick = onNotifications) {
            Text(stringResource(R.string.open_notification_settings))
        }
    }
    SettingsLinks(onDeveloper, onAbout)
}

@Composable
private fun SettingsLinks(onDeveloper: () -> Unit, onAbout: () -> Unit) {
    AdaptivePanel {
        ListRowItem(
            title = stringResource(R.string.developer_title),
            subtitle = stringResource(R.string.developer_description),
            onClick = onDeveloper,
        )
        ListRowItem(title = stringResource(R.string.about_title), onClick = onAbout)
    }
}

@Composable
private fun VpnStopHelp(onVpnSettings: () -> Unit) {
    AdaptivePanel {
        Text(stringResource(R.string.vpn_stop_help_title), style = MaterialTheme.typography.titleMedium)
        Text(stringResource(R.string.vpn_stop_help), style = MaterialTheme.typography.bodyMedium)
        OutlinedButton(onClick = onVpnSettings) { Text(stringResource(R.string.vpn_open_settings)) }
    }
}

@Composable
private fun DiagnosticsScreen(vpnState: VpnState, transport: TransportSnapshot?, resourcesBlocked: Boolean) {
    AdaptivePanel {
        VpnStatus(vpnState)
    }
    AdaptivePanel {
        Text(stringResource(R.string.engine_status), style = MaterialTheme.typography.titleMedium)
        EngineStatus(vpnState, transport, resourcesBlocked)
        if (transport != null) {
            Text(stringResource(if (transport.finalized) R.string.vpn_transport_final else R.string.vpn_transport_provisional))
            if (transport.applicationMode) {
                Text(stringResource(R.string.vpn_app_transport_scope))
                Text(stringResource(R.string.vpn_app_transport_connections, transport.openedTcp, transport.closedTcp, transport.openedUdp, transport.closedUdp))
            }
            Text(
                stringResource(
                    R.string.vpn_transport_counters, transport.tunSentPackets, transport.tunReceivedPackets,
                    transport.sentBytes, transport.receivedBytes, transport.connections,
                    transport.errorsCountPrefix, transport.errors,
                ),
            )
        }
        Text(stringResource(R.string.diagnostics_description), style = MaterialTheme.typography.bodyMedium)
    }
}

private fun vpnTitle(state: VpnState): Int = when (state) {
    VpnState.Idle -> R.string.vpn_idle
    VpnState.AwaitingConsent -> R.string.vpn_awaiting_consent
    VpnState.Starting -> R.string.vpn_starting
    VpnState.TestSessionRunning -> R.string.vpn_test_session_running
    VpnState.TransportStarting -> R.string.vpn_transport_initializing
    VpnState.EngineRunning -> R.string.vpn_engine_running
    VpnState.Stopping -> R.string.vpn_stopping
    VpnState.ConsentDenied -> R.string.vpn_consent_denied
    VpnState.ConsentRevoked -> R.string.vpn_consent_revoked
    VpnState.StartFailed -> R.string.vpn_start_failed
    VpnState.Failed -> R.string.vpn_failed
}

@Composable
private fun VpnStatus(state: VpnState) {
    val title = vpnTitle(state)
    Text(
        text = stringResource(R.string.vpn_status),
        style = MaterialTheme.typography.labelLarge,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
    )
    Text(text = stringResource(title), style = MaterialTheme.typography.headlineSmall)
}

@Composable
private fun EngineStatus(vpnState: VpnState, transport: TransportSnapshot?, resourcesBlocked: Boolean) {
    Text(
        text = stringResource(
            when {
                resourcesBlocked -> R.string.vpn_transport_release_unknown
                vpnState == VpnState.Stopping -> R.string.vpn_stopping
                vpnState == VpnState.TransportStarting -> R.string.vpn_transport_initializing
                transport?.running == true && transport.transferred -> R.string.vpn_transport_transferred
                transport?.running == true -> R.string.vpn_transport_running
                transport != null -> R.string.vpn_transport_stopped
                else -> R.string.engine_unavailable
            },
        ),
        style = MaterialTheme.typography.bodyMedium,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
    )
}
