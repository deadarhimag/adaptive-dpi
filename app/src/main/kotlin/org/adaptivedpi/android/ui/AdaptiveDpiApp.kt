package org.adaptivedpi.android.ui

import androidx.activity.compose.BackHandler
import androidx.annotation.DrawableRes
import androidx.annotation.StringRes
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import java.util.Locale
import java.util.UUID
import org.adaptivedpi.android.R
import org.adaptivedpi.android.designsystem.AdaptiveIcons
import org.adaptivedpi.android.designsystem.AdaptiveDataPanel
import org.adaptivedpi.android.designsystem.AdaptivePanel
import org.adaptivedpi.android.designsystem.ListRowItem
import org.adaptivedpi.android.designsystem.PowerButton
import org.adaptivedpi.android.designsystem.Spacing
import org.adaptivedpi.android.designsystem.StatusBadge
import org.adaptivedpi.android.designsystem.StatusLevel
import org.adaptivedpi.android.designsystem.ThemeMode
import org.adaptivedpi.android.vpn.ExperimentalApplication
import org.adaptivedpi.android.vpn.ExperimentalTarget
import org.adaptivedpi.android.vpn.TransportSnapshot
import org.adaptivedpi.android.vpn.VpnAvailability
import org.adaptivedpi.android.vpn.VpnState
import org.adaptivedpi.android.vpn.diagnostics.CleanupStep
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticEvent
import org.adaptivedpi.android.vpn.diagnostics.TransportJournalView
import org.adaptivedpi.android.vpn.diagnostics.VpnEventHistoryState
import org.adaptivedpi.android.vpn.diagnostics.labelRes

internal enum class Screen { Home, Diagnostics, Settings, Appearance, Notifications, Developer, About }

private sealed interface JournalExportPreview {
    data class Combined(val text: String) : JournalExportPreview
    data class Transport(val lines: List<String>) : JournalExportPreview
}

internal class NavigationItem(val screen: Screen, @param:DrawableRes val icon: Int, @param:StringRes val label: Int)

internal val navigationItems = listOf(
    NavigationItem(Screen.Home, AdaptiveIcons.Home, R.string.nav_home),
    NavigationItem(Screen.Diagnostics, AdaptiveIcons.Journal, R.string.diagnostics),
    NavigationItem(Screen.Settings, AdaptiveIcons.Settings, R.string.settings),
)

/** Пункт нижней панели, к которому относится экран. */
internal fun Screen.tab(): Screen = when (this) {
    Screen.Appearance, Screen.Notifications, Screen.Developer, Screen.About -> Screen.Settings
    else -> this
}

@Composable
internal fun AdaptiveDpiApp(
    vpnState: VpnState,
    resourcesBlocked: Boolean,
    cleanupDelay: CleanupStep?,
    vpnAvailability: VpnAvailability,
    themeMode: ThemeMode,
    diagnosticEvents: List<DiagnosticEvent>,
    diagnosticRequest: UUID?,
    onDiagnosticRequestHandled: () -> Unit,
    onDiagnosticAcknowledge: (UUID) -> Unit,
    onSaveDiagnostic: (DiagnosticEvent, String) -> Unit,
    onShareDiagnostic: (DiagnosticEvent, String) -> Unit,
    vpnEventHistory: VpnEventHistoryState,
    clearingLogs: Boolean,
    onClearLogs: () -> Unit,
    onClearVpnEventHistory: () -> Unit,
    onBuildCombinedReport: () -> String,
    onSaveCombinedReport: (String) -> Unit,
    onShareCombinedReport: (String) -> Unit,
    onStartVpn: () -> Unit,
    onStartTransport: (String) -> Unit,
    onStartApplicationTransport: (String) -> Unit,
    transport: TransportSnapshot?,
    transportJournal: TransportJournalView,
    onBuildTransportJournal: suspend () -> List<String>?,
    onSaveTransportJournal: (List<String>) -> Boolean,
    onShareTransportJournal: (List<String>) -> Boolean,
    onStopVpn: () -> Unit,
    onVpnSettings: () -> Unit,
    onThemeChange: (ThemeMode) -> Unit,
    onNotificationSettings: () -> Unit,
    onFollowPhoneLanguage: (() -> Unit)? = null,
    phoneLocale: Locale? = null,
    activityDialogOpen: Boolean = false,
    logsEpoch: Long = 0,
    onSessionExport: (() -> Unit)? = null,
) {
    var screen by rememberSaveable { mutableStateOf(Screen.Home) }
    var selectedEventId by rememberSaveable { mutableStateOf<String?>(null) }
    LaunchedEffect(logsEpoch) {
        if (logsEpoch > 0) selectedEventId = null
    }
    LaunchedEffect(diagnosticRequest) {
        if (diagnosticRequest != null) {
            screen = Screen.Diagnostics
            selectedEventId = diagnosticRequest.toString()
            onDiagnosticRequestHandled()
        }
    }
    val navigate: (Screen) -> Unit = { destination ->
        if (screen == Screen.Diagnostics && destination != Screen.Diagnostics && selectedEventId != null &&
            diagnosticDialogEvent(diagnosticEvents, selectedEventId) == null
        ) selectedEventId = null
        screen = destination
    }
    val goBack: () -> Unit = {
        navigate(if (screen != Screen.Settings && screen.tab() == Screen.Settings) Screen.Settings else Screen.Home)
    }
    BackHandler(enabled = screen != Screen.Home, onBack = goBack)

    val event = diagnosticDialogEvent(diagnosticEvents, diagnosticRequest?.toString() ?: selectedEventId)
        .takeUnless { clearingLogs }
    val blocked = event != null || activityDialogOpen
    CompositionLocalProvider(LocalDialogBlocked provides blocked) {
        WindowFrame(screen, navigate = navigate, topBar = {
            if (screen == Screen.Diagnostics && onSessionExport != null) {
                TextButton(
                    onClick = onSessionExport,
                    enabled = !blocked && !clearingLogs,
                    modifier = Modifier.statusBarsPadding(),
                ) {
                    Text(stringResource(R.string.session_export_title))
                }
            }
        }) { pair ->
            val links: @Composable () -> Unit = {
                SettingsScreen(
                    themeMode = themeMode,
                    onAppearance = { screen = Screen.Appearance },
                    onNotifications = { screen = Screen.Notifications },
                    onDeveloper = { screen = Screen.Developer },
                    onAbout = { screen = Screen.About },
                    onFollowPhoneLanguage = onFollowPhoneLanguage,
                    phoneLocale = phoneLocale,
                )
            }
            when (screen) {
                Screen.Home -> {
                    val notice = if (clearingLogs) null else
                        crashBannerNotice(diagnosticEvents, vpnEventHistory, vpnState.canStart)
                    HomePanes(pair, notice != null, stringResource(R.string.app_name), notice = {
                        if (notice != null) {
                            CrashBanner(
                                notice = notice,
                                canStartVpn = vpnState.canStart && !resourcesBlocked,
                                onStartVpn = onStartVpn,
                                onSave = onSaveDiagnostic,
                                onShare = onShareDiagnostic,
                                onClose = {
                                    diagnosticEvents.filter { it.isCrashNotice && !it.acknowledged }
                                        .forEach { onDiagnosticAcknowledge(it.id) }
                                },
                            )
                        }
                    }) {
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

                Screen.Settings -> InlineOrSide(
                    pair = pair,
                    pageScroll = rememberScrollState(),
                    sideScroll = rememberScrollState(),
                    before = { SectionHeading(R.string.settings, goBack) },
                    movable = { links() },
                    after = { ClearLogsPanel(clearingLogs, onClearLogs) },
                )

                Screen.Appearance -> SettingsChild(pair, links) {
                    SectionHeading(R.string.settings_appearance, goBack, R.string.back_to_settings)
                    AppearanceScreen(themeMode, onThemeChange)
                }

                Screen.Notifications -> SettingsChild(pair, links) {
                    SectionHeading(R.string.settings_notifications, goBack, R.string.back_to_settings)
                    NotificationSettingsScreen(onNotificationSettings)
                }

                Screen.Developer -> SettingsChild(pair, links) {
                    SectionHeading(R.string.developer_title, goBack, R.string.back_to_settings)
                    DeveloperScreen(
                        canRun = vpnState.canStart && !resourcesBlocked,
                        onStartTransport = onStartTransport,
                        onStartApplicationTransport = onStartApplicationTransport,
                    )
                }

                Screen.About -> SettingsChild(pair, links) {
                    SectionHeading(R.string.about_title, goBack, R.string.back_to_settings)
                    AboutScreen()
                }

                Screen.Diagnostics -> {
                    var preview by remember(logsEpoch) { mutableStateOf<JournalExportPreview?>(null) }
                    var transportRequest by remember(logsEpoch) { mutableStateOf<Any?>(null) }
                    val request = transportRequest
                    LaunchedEffect(request) {
                        if (request != null) {
                            try {
                                val lines = onBuildTransportJournal()
                                if (transportRequest === request && lines != null) {
                                    preview = JournalExportPreview.Transport(lines)
                                }
                            } finally {
                                if (transportRequest === request) transportRequest = null
                            }
                        }
                    }
                    val pageScroll = rememberScrollState()
                    PreserveScrollEnd(pageScroll)
                    JournalPanes(
                        pair = pair,
                        history = vpnEventHistory,
                        onClear = onClearVpnEventHistory,
                        modalAbove = blocked || preview != null || clearingLogs,
                    ) { journal ->
                        ContentColumn(pageScroll) {
                            SectionHeading(R.string.diagnostics)
                            OutlinedButton(
                                onClick = {
                                    if (preview == null) {
                                        // Открытие общего отчёта отменяет неподтверждённую подготовку журнала.
                                        transportRequest = null
                                        preview = JournalExportPreview.Combined(onBuildCombinedReport())
                                    }
                                },
                                enabled = vpnEventHistory.loaded && !clearingLogs,
                                modifier = Modifier.fillMaxWidth(),
                            ) {
                                Text(stringResource(R.string.diagnostic_export_all))
                            }
                            journal()
                            val journalTransport = if (transportJournal.cleared && transport != null) {
                                transport.copy(errors = transportJournal.session?.takeIf { it.sessionId == transport.sessionId }?.total ?: 0)
                            } else transport
                            DiagnosticsScreen(vpnState, journalTransport, resourcesBlocked)
                            if (resourcesBlocked) Text(stringResource(R.string.vpn_cleanup_pending))
                            cleanupDelay?.let { Text(stringResource(R.string.vpn_cleanup_delayed, stringResource(it.labelRes))) }
                            VpnAvailabilityNotice(vpnAvailability, vpnState, onVpnSettings)
                            TransportJournalPanel(
                                journal = transportJournal,
                                preparing = request != null,
                                exportEnabled = !clearingLogs,
                                onExport = {
                                    if (preview == null && transportRequest == null) transportRequest = Any()
                                },
                            )
                            VpnStopHelp(onVpnSettings)
                            DiagnosticHistory(diagnosticEvents) { selectedEventId = it.id.toString() }
                        }
                    }
                    when (val snapshot = preview) {
                        is JournalExportPreview.Combined -> DiagnosticExportDialog(
                            R.string.diagnostic_preview,
                            onSave = { onSaveCombinedReport(snapshot.text) },
                            onShare = { onShareCombinedReport(snapshot.text) },
                            onCancel = { preview = null },
                            preview = listOf(snapshot.text),
                        )
                        is JournalExportPreview.Transport -> key(snapshot) {
                            fun dismiss() {
                                if (preview === snapshot) preview = null
                            }
                            fun confirm(send: (List<String>) -> Boolean) {
                                if (preview === snapshot && send(snapshot.lines)) dismiss()
                            }
                            DiagnosticExportDialog(
                                R.string.transport_export,
                                onSave = { confirm(onSaveTransportJournal) },
                                onShare = { confirm(onShareTransportJournal) },
                                onCancel = ::dismiss,
                                previewContent = { DiagnosticExportPreview(snapshot.lines) },
                            )
                        }
                        null -> Unit
                    }
                }
            }
        }
    }
    if (event != null) {
        // Верхнее окно скрывает только представление. Владелец деталей остаётся у события.
        key(event.id) {
            CompositionLocalProvider(LocalDialogBlocked provides activityDialogOpen) {
                DiagnosticErrorDialog(
                    event = event,
                    canStartVpn = vpnState.canStart && !resourcesBlocked,
                    canStopVpn = vpnState.canStop,
                    onClose = {
                        onDiagnosticAcknowledge(event.id)
                        selectedEventId = null
                    },
                    onSave = onSaveDiagnostic,
                    onShare = onShareDiagnostic,
                    onStartVpn = onStartVpn,
                    onStopVpn = onStopVpn,
                    onVpnSettings = onVpnSettings,
                )
            }
        }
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
    if (confirm) {
        val cancel = { confirm = false }
        ScrollableWindow(
            dismiss = cancel,
            title = stringResource(R.string.logs_clear_title),
            scroll = rememberScrollState(),
            body = { Text(stringResource(R.string.logs_clear_message)) },
            actions = {
                TextButton(onClick = cancel) { Text(stringResource(R.string.cancel)) }
                TextButton(onClick = {
                    confirm = false
                    onClear()
                }) { Text(stringResource(R.string.logs_clear)) }
            },
        )
    }
}

@Composable
private fun SectionHeading(
    title: Int,
    onBack: (() -> Unit)? = null,
    backLabel: Int = R.string.back_to_home,
) {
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
    cleanupDelay: CleanupStep?,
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

    AdaptiveDataPanel {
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
        cleanupDelay?.let { Text(stringResource(R.string.vpn_cleanup_delayed, stringResource(it.labelRes))) }
    }

    VpnAvailabilityNotice(vpnAvailability, vpnState, onVpnSettings)

    if (cleanupDelay != null || vpnState == VpnState.Stopping || vpnState == VpnState.Failed || vpnState == VpnState.StartFailed) {
        VpnStopHelp(onVpnSettings)
    }

    AdaptiveDataPanel {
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
    onAppearance: () -> Unit,
    onNotifications: () -> Unit,
    onDeveloper: () -> Unit,
    onAbout: () -> Unit,
    onFollowPhoneLanguage: (() -> Unit)?,
    phoneLocale: Locale?,
) {
    AdaptivePanel {
        ListRowItem(
            title = stringResource(R.string.settings_appearance),
            subtitle = stringResource(R.string.settings_current_theme, appearanceSummary(themeMode)),
            onClick = onAppearance,
        )
        LanguageSetting(
            blocked = LocalDialogBlocked.current,
            onFollowPhoneLanguage = onFollowPhoneLanguage,
            phoneLocale = phoneLocale,
        )
        ListRowItem(
            title = stringResource(R.string.settings_notifications),
            subtitle = stringResource(R.string.settings_notifications_summary),
            onClick = onNotifications,
        )
        ListRowItem(
            title = stringResource(R.string.developer_title),
            subtitle = stringResource(R.string.developer_description),
            onClick = onDeveloper,
        )
        ListRowItem(
            title = stringResource(R.string.about_title),
            subtitle = stringResource(R.string.settings_about_summary),
            onClick = onAbout,
        )
    }
}

@Composable
private fun AppearanceScreen(themeMode: ThemeMode, onThemeChange: (ThemeMode) -> Unit) {
    AdaptivePanel {
        AppearanceControls(themeMode, onThemeChange)
    }
}

@Composable
private fun NotificationSettingsScreen(onNotifications: () -> Unit) {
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
    AdaptiveDataPanel {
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
                    transport.sentBytes, transport.receivedBytes, transport.connections, transport.errors,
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
