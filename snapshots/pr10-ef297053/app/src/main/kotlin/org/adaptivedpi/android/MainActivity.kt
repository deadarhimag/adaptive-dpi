package org.adaptivedpi.android

import android.Manifest
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.graphics.drawable.ColorDrawable
import android.os.Build
import android.os.Bundle
import android.net.Uri
import android.provider.Settings
import android.widget.Toast
import androidx.activity.SystemBarStyle
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.res.stringResource
import androidx.appcompat.app.AppCompatActivity
import androidx.appcompat.app.AppCompatDelegate
import androidx.core.app.LocaleManagerCompat
import androidx.core.os.LocaleListCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import androidx.lifecycle.withResumed
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.adaptivedpi.android.designsystem.AdaptiveDpiTheme
import org.adaptivedpi.android.designsystem.ThemeMode
import org.adaptivedpi.android.designsystem.isDark
import org.adaptivedpi.android.ui.AdaptiveDpiApp
import org.adaptivedpi.android.ui.AppearanceUi
import org.adaptivedpi.android.ui.LocalAppearance
import org.adaptivedpi.android.ui.VpnSessionExportDialog
import org.adaptivedpi.android.ui.VpnSwitchDialog
import org.adaptivedpi.android.ui.withResourceLocale
import org.adaptivedpi.android.vpn.VpnAvailability
import org.adaptivedpi.android.vpn.VpnController
import org.adaptivedpi.android.vpn.VpnState
import org.adaptivedpi.android.vpn.diagnostics.BuildIdentity
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticCode
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticEvent
import org.adaptivedpi.android.vpn.diagnostics.TransportDiagnostics
import org.adaptivedpi.android.vpn.diagnostics.VpnDiagnostics
import org.adaptivedpi.android.vpn.diagnostics.VpnEventHistory
import org.adaptivedpi.android.vpn.diagnostics.combinedDiagnosticReport
import java.io.File
import java.util.Locale
import java.util.UUID

class MainActivity : AppCompatActivity() {
    private val settings by lazy { getSharedPreferences(AppSettings.FILE_NAME, MODE_PRIVATE) }
    private val appearanceSettings get() = (application as AdaptiveDpiApplication).settings
    private val vpnAvailability = mutableStateOf(VpnAvailability.Unknown)
    private val pendingVpnSwitch = mutableStateOf<VpnSelection?>(null)
    private var pendingConsentId: String? = null
    private var pendingTransportTarget: String? = null
    private var pendingTransportApplication: String? = null
    private var preparingReportId: String? = null
    private val snapshotPreparation by lazy { ViewModelProvider(this)[DiagnosticSnapshotPreparation::class.java] }
    private val sessionExport by lazy { ViewModelProvider(this)[VpnSessionExportViewModel::class.java] }
    private val diagnosticRequest = mutableStateOf<UUID?>(null)

    private val vpnConsent = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
        val id = pendingConsentId ?: return@registerForActivityResult
        pendingConsentId = null
        val target = pendingTransportTarget.also { pendingTransportTarget = null }
        val application = pendingTransportApplication.also { pendingTransportApplication = null }
        VpnController.completeConsent(this, id, result.resultCode == Activity.RESULT_OK, target, application)
        if (VpnController.state.value == VpnState.Starting) requestNotificationsOnce()
    }

    private val notificationPermission = registerForActivityResult(ActivityResultContracts.RequestPermission()) {}

    private val documentPicker by lazy { DiagnosticDocumentPicker(activityResultRegistry, ::onDiagnosticDocument) }
    private val hostedSafResultProbe by lazy { HostedSafResultProbe.from(intent) }

    // Этот ключ AndroidX уже мог сохраниться в задачах предыдущей версии.
    init {
        registerForActivityResult(ActivityResultContracts.CreateDocument("text/plain")) { uri ->
            onDiagnosticDocument(null, uri)
        }
    }

    private fun onDiagnosticDocument(key: String?, uri: Uri?) {
        hostedSafResultProbe?.callback(uri != null)
        val handling = snapshotPreparation.finishPicker(applicationContext, uri, key, ::snapshotName, TRANSPORT_REPORT_ID)
        hostedSafResultProbe?.handling(handling != null)
    }

    private lateinit var attachedPhoneLocale: Locale
    private var attachedWithFrameworkOverride = false
    private var phoneLanguageRecreationRequested = false

    override fun attachBaseContext(newBase: Context) {
        val app = newBase.applicationContext as AdaptiveDpiApplication
        attachedPhoneLocale = app.phoneLanguage.locale.value
        attachedWithFrameworkOverride = Build.VERSION.SDK_INT >= 33 &&
            !LocaleManagerCompat.getApplicationLocales(newBase).isEmpty
        super.attachBaseContext(
            if (attachedWithFrameworkOverride) newBase else newBase.withResourceLocale(attachedPhoneLocale),
        )
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val app = application as AdaptiveDpiApplication
        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                app.phoneLanguage.locale.collect { primary ->
                    if (primary != attachedPhoneLocale && AppCompatDelegate.getApplicationLocales().isEmpty) {
                        recreateForPhoneLanguage()
                    }
                }
            }
        }
        pendingConsentId = savedInstanceState?.getString(PENDING_VPN_CONSENT)
        pendingTransportTarget = savedInstanceState?.getString("pending_transport_target")
        pendingTransportApplication = savedInstanceState?.getString("pending_transport_application")
        savedInstanceState?.getBundle(PENDING_VPN_SWITCH)?.let {
            pendingVpnSwitch.value = VpnSelection(it.getString(SWITCH_TARGET), it.getString(SWITCH_APPLICATION))
        }
        // Старое состояние могло сохранить пустой префикс до выделения имени файла.
        val savedExport = savedInstanceState?.takeUnless {
            it.getString(PREVIOUS_PROCESS) == VpnController.processIdentity &&
                it.getLong(EXPORT_EPOCH, DiagnosticExports.epoch) != DiagnosticExports.epoch
        }
        val restoredPicker = savedExport?.getString(PENDING_REPORT_ID)
            ?.takeUnless { it == COMBINED_REPORT_PREFIX || it == SNAPSHOT_PREFIX }
            ?.let { DiagnosticSnapshotPreparation.Picker(it, savedExport.getString(PICKER_REPORT_KEY)) }
        if (snapshotPreparation.restore(restoredPicker, savedExport?.getString(WRITING_REPORT_ID),
                savedExport?.getString(RETRY_REPORT_ID))) {
            listOfNotNull(snapshotPreparation.picker?.id, snapshotPreparation.retryOnSave)
                .mapNotNull(::snapshotName).forEach(DiagnosticExports::retainPending)
        }
        hostedSafResultProbe?.picker(snapshotPreparation.picker != null)
        snapshotPreparation.picker?.key?.let(documentPicker::register)
        preparingReportId = savedExport?.getString(PREPARING_REPORT_ID)?.takeIf { snapshotName(it) != null }
        preparingReportId?.let { id ->
            val name = checkNotNull(snapshotName(id))
            if (snapshotPreparation.taskFor(name) == null) DiagnosticExports.retainPending(name)
            openPreparedReport(id, name)
        }
        savedInstanceState?.getString(PREVIOUS_PROCESS)?.let(VpnController::activityRestored)
        diagnosticRequest.value = if (savedInstanceState == null) {
            VpnDiagnostics.eventId(intent)
        } else {
            savedExport?.getString(PENDING_DIAGNOSTIC_REQUEST)?.let(UUID::fromString)
        }

        val initialAppearance = appearanceSettings.appearance.value.value
        val systemDark = (resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK) ==
            Configuration.UI_MODE_NIGHT_YES
        val initialDark = initialAppearance.mode.isDark(systemDark)
        window.setBackgroundDrawable(ColorDrawable(AdaptiveDpiTheme.windowBackground(initialAppearance, systemDark).toArgb()))
        updateSystemBars(initialDark, enforceNavigationContrast = true)
        setContent {
            val appearance = appearanceSettings.appearance.collectAsStateWithLifecycle().value
            val mode = appearance.value.mode
            val useDarkTheme = mode.isDark(isSystemInDarkTheme())
            SideEffect { updateSystemBars(useDarkTheme) }

            AdaptiveDpiTheme(appearance.value) {
                val vpnState = VpnController.state.collectAsStateWithLifecycle().value
                val resourcesBlocked = VpnController.resourcesBlocked.collectAsStateWithLifecycle().value
                val cleanupDelay = VpnController.cleanupDelay.collectAsStateWithLifecycle().value
                LaunchedEffect(vpnState, resourcesBlocked) { refreshVpnAvailability() }
                val logsEpoch = DiagnosticExports.visibleEpoch.longValue
                val sessionDialog = remember(logsEpoch) { mutableStateOf(false) }
                val switchOpen = pendingVpnSwitch.value != null && vpnState.canStart && !resourcesBlocked
                val exportControlsAvailable = !switchOpen && snapshotPreparation.retry.value == null &&
                    !snapshotPreparation.clearingLogs.value
                CompositionLocalProvider(LocalAppearance provides AppearanceUi(appearance, appearanceSettings)) {
                    AdaptiveDpiApp(
                        vpnState = vpnState,
                        resourcesBlocked = resourcesBlocked,
                        cleanupDelay = cleanupDelay,
                        vpnAvailability = vpnAvailability.value,
                        themeMode = mode,
                        diagnosticHistory = VpnDiagnostics.errorHistory.collectAsStateWithLifecycle().value,
                        diagnosticRequest = diagnosticRequest.value,
                        onDiagnosticRequestHandled = { diagnosticRequest.value = null },
                        onDiagnosticAcknowledge = VpnDiagnostics::acknowledgeAsync,
                        onSaveDiagnostic = ::saveDiagnostic,
                        onShareDiagnostic = ::shareDiagnostic,
                        vpnEventHistory = VpnEventHistory.state.collectAsStateWithLifecycle().value,
                        onClearVpnEventHistory = ::clearVpnEventHistory,
                        clearingLogs = snapshotPreparation.clearingLogs.value,
                        logsEpoch = logsEpoch,
                        onClearLogs = ::clearLogs,
                        onBuildCombinedReport = ::buildCombinedReport,
                        onSaveCombinedReport = ::saveCombinedReport,
                        onShareCombinedReport = { shareReport(DiagnosticExports.COMBINED_FILE_NAME, it) },
                        onStartVpn = { requestVpnStart() },
                        onStartTransport = { requestVpnStart(it) },
                        onStartApplicationTransport = { requestVpnStart(application = it) },
                        transport = VpnController.transport.collectAsStateWithLifecycle().value,
                        transportJournal = TransportDiagnostics.state.collectAsStateWithLifecycle().value,
                        transportPreview = snapshotPreparation.transportPreview,
                        transportPreparing = snapshotPreparation.transportPreparing,
                        onPrepareTransportJournal = { snapshotPreparation.prepareTransportPreview() },
                        onSaveTransportJournal = ::requestSaveTransportJournal,
                        onShareTransportJournal = ::requestShareTransportJournal,
                        onCancelTransportJournal = { snapshotPreparation.takeTransportPreview(it) },
                        onStopVpn = VpnController::stop,
                        onVpnSettings = ::openVpnSettings,
                        onThemeChange = ::saveTheme,
                        onNotificationSettings = ::openNotificationSettings,
                        phoneLocale = app.phoneLanguage.locale.collectAsStateWithLifecycle().value,
                        onFollowPhoneLanguage = ::followPhoneLanguage,
                        onSessionExport = {
                            if (exportControlsAvailable && logsEpoch == DiagnosticExports.epoch) {
                                sessionExport.selectCurrentSession()
                                sessionDialog.value = true
                            }
                        },
                        sessionExportDialog = {
                            if (sessionDialog.value && exportControlsAvailable) {
                                val report = sessionExport.report.collectAsStateWithLifecycle().value
                                val pending = sessionExport.pending.collectAsStateWithLifecycle().value
                                VpnSessionExportDialog(
                                    report = report,
                                    pending = pending,
                                    onCapture = { point ->
                                        if (logsEpoch == DiagnosticExports.epoch) sessionExport.capture(point)
                                    },
                                    onReset = {
                                        if (logsEpoch == DiagnosticExports.epoch) {
                                            sessionExport.clear()
                                            sessionExport.selectCurrentSession()
                                        }
                                    },
                                    onDismiss = { sessionDialog.value = false },
                                    onSave = { selected ->
                                        sessionDialog.value = false
                                        saveVpnSessionReport(selected, logsEpoch)
                                    },
                                )
                            }
                        },
                    )
                }
                val feedback = snapshotPreparation.feedback.value
                LaunchedEffect(feedback) {
                    if (feedback != null) {
                        val toast = Toast.makeText(this@MainActivity, feedback, Toast.LENGTH_SHORT)
                        hostedSafResultProbe?.showingFeedback(toast, feedback)
                        toast.show()
                        snapshotPreparation.feedback.value = null
                    }
                }
                val clearFeedback = snapshotPreparation.clearFeedback.value
                LaunchedEffect(clearFeedback) {
                    if (clearFeedback != null) {
                        val message = if (clearFeedback.isEmpty()) getString(R.string.logs_clear_done)
                        else getString(R.string.logs_clear_partial, clearFeedback.joinToString { getString(it) })
                        Toast.makeText(this@MainActivity, message, Toast.LENGTH_LONG).show()
                        snapshotPreparation.clearFeedback.value = null
                    }
                }
                snapshotPreparation.retry.value?.takeUnless { snapshotPreparation.clearingLogs.value }?.let { id ->
                    AlertDialog(
                        onDismissRequest = { discardRetry(id) },
                        text = { Text(stringResource(R.string.diagnostic_retry_message)) },
                        confirmButton = {
                            TextButton(onClick = { retrySnapshot(id) }) { Text(stringResource(R.string.diagnostic_retry)) }
                        },
                        dismissButton = {
                            TextButton(onClick = { discardRetry(id) }) { Text(stringResource(R.string.cancel)) }
                        },
                    )
                }
                if (pendingVpnSwitch.value != null && vpnState.canStart && !resourcesBlocked) {
                    VpnSwitchDialog(
                        restricted = vpnAvailability.value == VpnAvailability.Restricted,
                        onSwitch = ::confirmVpnSwitch,
                        onVpnSettings = {
                            pendingVpnSwitch.value = null
                            openVpnSettings()
                        },
                        onDismiss = { pendingVpnSwitch.value = null },
                    )
                }
            }
        }
        if (savedInstanceState == null) handleRestartRequest(intent)
    }

    override fun onSaveInstanceState(outState: Bundle) {
        outState.putString(PENDING_VPN_CONSENT, pendingConsentId)
        outState.putString("pending_transport_target", pendingTransportTarget)
        outState.putString("pending_transport_application", pendingTransportApplication)
        pendingVpnSwitch.value?.let { selection ->
            outState.putBundle(PENDING_VPN_SWITCH, Bundle().apply {
                putString(SWITCH_TARGET, selection.target)
                putString(SWITCH_APPLICATION, selection.application)
            })
        }
        outState.putLong(EXPORT_EPOCH, DiagnosticExports.epoch)
        outState.putString(PENDING_REPORT_ID, snapshotPreparation.picker?.id)
        outState.putString(PICKER_REPORT_KEY, snapshotPreparation.picker?.key)
        outState.putString(WRITING_REPORT_ID, snapshotPreparation.writing)
        outState.putString(PREPARING_REPORT_ID, preparingReportId)
        outState.putString(RETRY_REPORT_ID, snapshotPreparation.retryOnSave)
        outState.putString(PREVIOUS_PROCESS, VpnController.processIdentity)
        outState.putString(PENDING_DIAGNOSTIC_REQUEST, diagnosticRequest.value?.toString())
        super.onSaveInstanceState(outState)
    }

    override fun onStart() {
        super.onStart()
        VpnDiagnostics.prune()
        lifecycleScope.launch(Dispatchers.IO) {
            runCatching {
                DiagnosticExports.pruneExpiredShares(applicationContext)
                DiagnosticExports.prunePending(applicationContext)
            }
        }
    }

    private fun followPhoneLanguage() {
        val nativeLocalesUnchanged = attachedWithFrameworkOverride &&
            LocaleListCompat.wrap(resources.configuration.locales) == LocaleManagerCompat.getSystemLocales(this)
        AppCompatDelegate.setApplicationLocales(LocaleListCompat.getEmptyLocaleList())
        if (nativeLocalesUnchanged) reconcileFrameworkLanguageReset()
    }

    private fun reconcileFrameworkLanguageReset() {
        // При совпадении ручного и основного языка сброс не меняет объединённый
        // список Android. Тогда Activity должна сама применить одноязычный контекст.
        if (attachedWithFrameworkOverride && LocaleManagerCompat.getApplicationLocales(this).isEmpty &&
            LocaleListCompat.wrap(resources.configuration.locales) == LocaleManagerCompat.getSystemLocales(this)
        ) {
            recreateForPhoneLanguage()
        }
    }

    private fun recreateForPhoneLanguage() {
        if (phoneLanguageRecreationRequested || isChangingConfigurations || isFinishing) return
        phoneLanguageRecreationRequested = true
        recreate()
    }

    override fun onResume() {
        super.onResume()
        reconcileFrameworkLanguageReset()
        refreshVpnAvailability()
        // К этому моменту Registry уже мог доставить сохранённый результат.
        snapshotPreparation.recoverIfNeeded(applicationContext, ::snapshotName)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        diagnosticRequest.value = VpnDiagnostics.eventId(intent)
        handleRestartRequest(intent)
    }

    // Действие «Включить снова» из уведомления об отзыве VPN: обычный путь согласия, только по нажатию пользователя.
    private fun handleRestartRequest(intent: Intent) {
        if (intent.action != VpnController.ACTION_RESTART) return
        intent.setAction(null)
        requestVpnStart()
    }

    override fun onDestroy() {
        if (isFinishing) {
            pendingConsentId?.let(VpnController::abandonConsent)
            listOfNotNull(preparingReportId, snapshotPreparation.picker?.id, snapshotPreparation.writing,
                snapshotPreparation.retryOnSave).mapNotNull(::snapshotName).distinct()
                .forEach(snapshotPreparation::clearFinishedOwner)
        }
        documentPicker.close()
        super.onDestroy()
    }

    private fun refreshVpnAvailability(): VpnAvailability = VpnController.availability(this).also {
        vpnAvailability.value = it
    }

    private fun requestVpnStart(target: String? = null, application: String? = null) {
        if (!VpnController.state.value.canStart || VpnController.resourcesBlocked.value || pendingVpnSwitch.value != null) return
        when (refreshVpnAvailability()) {
            VpnAvailability.OtherVpn, VpnAvailability.Restricted -> pendingVpnSwitch.value = VpnSelection(target, application)
            else -> startVpn(target, application)
        }
    }

    private fun confirmVpnSwitch() {
        val selection = pendingVpnSwitch.value ?: return
        if (refreshVpnAvailability() == VpnAvailability.Restricted) return
        pendingVpnSwitch.value = null
        startVpn(selection.target, selection.application)
    }

    private fun startVpn(target: String?, application: String?) {
        val request = VpnController.requestStart(this, target, application)
        if (request != null) {
            pendingConsentId = request.id
            pendingTransportTarget = target
            pendingTransportApplication = application
            try {
                vpnConsent.launch(request.intent)
                VpnController.consentLaunched(request.id)
            } catch (exception: RuntimeException) {
                pendingConsentId = null
                pendingTransportTarget = null
                pendingTransportApplication = null
                VpnController.consentLaunchFailed(request.id, exception)
            }
        } else if (VpnController.state.value == VpnState.Starting) {
            requestNotificationsOnce()
        }
    }

    private fun saveTheme(mode: ThemeMode) {
        appearanceSettings.saveTheme(mode)
    }

    private fun saveDiagnostic(event: DiagnosticEvent) {
        if (!diagnosticAvailable(event)) return
        saveSnapshot(event.report(), DiagnosticExports.fileName(event))
    }

    private fun saveCombinedReport(report: String) = saveSnapshot(report, DiagnosticExports.COMBINED_FILE_NAME)

    private fun saveVpnSessionReport(report: VpnSessionExportReport, epoch: Long) {
        if (epoch != DiagnosticExports.epoch || snapshotPreparation.clearingLogs.value) return
        lifecycleScope.launch {
            val text = withContext(Dispatchers.Default) { report.text() }
            lifecycle.withResumed {
                if (epoch == DiagnosticExports.epoch && !snapshotPreparation.clearingLogs.value) {
                    saveSnapshot(text, "adaptive-dpi-vpn-session.txt")
                }
            }
        }
    }

    private fun saveSnapshot(report: String, fileName: String) {
        if (snapshotPreparation.busy || preparingReportId != null) return
        val name = "${UUID.randomUUID()}.txt"
        val id = "$SNAPSHOT_PREFIX$fileName:$name"
        preparingReportId = id
        snapshotPreparation.prepare(applicationContext, name, report)
        openPreparedReport(id, name)
    }

    private fun openPreparedReport(id: String, name: String) {
        val epoch = DiagnosticExports.epoch
        lifecycleScope.launch {
            val task = snapshotPreparation.taskFor(name)
            val creating = task?.creating == true
            var failure: Exception? = null
            val prepared = try {
                task?.job?.await() ?: withContext(Dispatchers.IO) {
                    DiagnosticExports.inspectPrepared(applicationContext, name)
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                failure = error
                null
            }
            lifecycle.withResumed {
                if (preparingReportId != id) return@withResumed
                preparingReportId = null
                if (epoch != DiagnosticExports.epoch || snapshotPreparation.clearingLogs.value) return@withResumed
                snapshotPreparation.take(name)
                when (prepared) {
                    null -> {
                        if (creating) snapshotPreparation.discard(applicationContext, name)
                        else snapshotPreparation.retry.value = id
                        reportExportError(DiagnosticCode.SaveFailed, checkNotNull(failure))
                    }
                    DiagnosticExports.PreparedSnapshot.Ready -> {
                        if (!requestSave(id, snapshotFileName(id))) snapshotPreparation.retry.value = id
                    }
                    DiagnosticExports.PreparedSnapshot.Interrupted -> snapshotPreparation.retry.value = id
                    DiagnosticExports.PreparedSnapshot.Missing, DiagnosticExports.PreparedSnapshot.Invalid -> {
                        // Негодные файлы остаются доступными обычной очистке по сроку и квоте.
                        DiagnosticExports.releasePending(name)
                        snapshotPreparation.feedback.value = R.string.diagnostic_missing
                    }
                }
            }
        }
    }

    private fun retrySnapshot(id: String) {
        if (snapshotPreparation.retry.value != id) return
        val name = snapshotName(id) ?: return
        snapshotPreparation.retry.value = null
        preparingReportId = id
        snapshotPreparation.prepare(applicationContext, name, report = null)
        openPreparedReport(id, name)
    }

    private fun discardRetry(id: String) {
        if (snapshotPreparation.retry.value != id) return
        snapshotPreparation.retry.value = null
        snapshotName(id)?.let { snapshotPreparation.discard(applicationContext, it) }
    }

    private fun snapshotName(id: String): String? = when {
        id.startsWith(SNAPSHOT_PREFIX) -> id.removePrefix(SNAPSHOT_PREFIX).substringAfter(':', "").ifEmpty { null }
        id.startsWith(COMBINED_REPORT_PREFIX) -> id.removePrefix(COMBINED_REPORT_PREFIX).ifEmpty { null }
        else -> null
    }

    private fun snapshotFileName(id: String) =
        if (id.startsWith(SNAPSHOT_PREFIX)) id.removePrefix(SNAPSHOT_PREFIX).substringBefore(':') else DiagnosticExports.COMBINED_FILE_NAME

    private fun requestSaveTransportJournal(preview: List<String>) {
        if (snapshotPreparation.busy || preparingReportId != null) return
        val report = snapshotPreparation.takeTransportPreview(preview) ?: return
        requestSave(TRANSPORT_REPORT_ID, DiagnosticExports.TRANSPORT_FILE_NAME, report)
    }

    private fun requestShareTransportJournal(preview: List<String>) {
        val report = snapshotPreparation.takeTransportPreview(preview) ?: return
        shareReport { epoch -> DiagnosticExports.prepareTransportShare(applicationContext, report, epoch) }
    }

    private fun requestSave(id: String, fileName: String, transport: List<String>? = null): Boolean {
        if (snapshotPreparation.busy || preparingReportId != null) return false
        val key = snapshotPreparation.startPicker(id, transport)
        return try {
            documentPicker.register(key).launch(fileName)
            true
        } catch (exception: RuntimeException) {
            snapshotPreparation.abandonPicker(key)
            documentPicker.close()
            reportExportError(DiagnosticCode.SaveFailed, exception)
            false
        }
    }

    private fun shareDiagnostic(event: DiagnosticEvent) {
        if (!diagnosticAvailable(event)) return
        shareReport(DiagnosticExports.fileName(event), event.report(), requireRecipientSelection = true)
    }

    private fun diagnosticAvailable(event: DiagnosticEvent): Boolean {
        if (VpnDiagnostics.events.value.any { it.id == event.id }) return true
        Toast.makeText(this, R.string.diagnostic_missing, Toast.LENGTH_LONG).show()
        return false
    }

    private fun shareReport(fileName: String, report: String, requireRecipientSelection: Boolean = false) =
        shareReport(requireRecipientSelection) { epoch -> DiagnosticExports.prepareShare(applicationContext, fileName, report, epoch) }

    private fun shareReport(requireRecipientSelection: Boolean = false, prepare: (Long) -> DiagnosticExports.ShareDraft) {
        if (snapshotPreparation.clearingLogs.value) return
        val epoch = DiagnosticExports.epoch
        lifecycleScope.launch {
            var draft: DiagnosticExports.ShareDraft? = null
            var attachment: File? = null
            var launched = false
            try {
                withContext(Dispatchers.IO) { draft = prepare(epoch) }
                if (epoch != DiagnosticExports.epoch) return@launch
                val send = DiagnosticExports.shareIntent(applicationContext, checkNotNull(draft)) { attachment = it }
                val chooser = DiagnosticExports.shareChooser(send, getString(R.string.diagnostic_share))
                if (requireRecipientSelection) chooser.putExtra(Intent.EXTRA_AUTO_LAUNCH_SINGLE_CHOICE, false)
                startActivity(chooser)
                launched = true
            } catch (error: CancellationException) {
                throw error
            } catch (error: Exception) {
                if (epoch == DiagnosticExports.epoch) reportExportError(DiagnosticCode.ShareFailed, error)
            } finally {
                if (!launched) withContext(NonCancellable + Dispatchers.IO) {
                    draft?.file?.delete()
                    attachment?.delete()
                }
            }
        }
    }

    private fun clearLogs() {
        if (snapshotPreparation.clearingLogs.value) return
        preparingReportId = null
        documentPicker.close()
        diagnosticRequest.value = null
        snapshotPreparation.clearLogs(applicationContext)
        sessionExport.clear()
    }

    private fun reportExportError(code: DiagnosticCode, error: Exception) {
        Toast.makeText(this, code.description, Toast.LENGTH_LONG).show()
        VpnDiagnostics.recordAsync(code, error)
    }

    private fun clearVpnEventHistory() {
        lifecycleScope.launch {
            if (!VpnEventHistory.clear()) {
                Toast.makeText(this@MainActivity, R.string.vpn_journal_clear_failed, Toast.LENGTH_LONG).show()
            }
        }
    }

    private fun buildCombinedReport(): String {
        val info = runCatching {
            @Suppress("DEPRECATION")
            packageManager.getPackageInfo(packageName, 0)
        }.getOrNull()
        // Тот же источник, что у экрана «О приложении»: ресурсы, которые задаёт app/build.gradle.kts.
        val build = BuildIdentity(
            info?.longVersionCode,
            getString(R.string.build_number),
            getString(R.string.build_git_revision).takeUnless { it == "unknown" }?.take(12),
            getString(R.string.build_git_modified) == "true",
        )
        val errors = VpnDiagnostics.errorReport
        return combinedDiagnosticReport(
            info?.versionName, Build.VERSION.RELEASE, Build.VERSION.SDK_INT, Build.MODEL,
            VpnController.state.value, VpnEventHistory.state.value, errors.entries,
            VpnController.transport.value,
            TransportDiagnostics.state.value,
            build,
            errors.unreadableRecords,
            errors.historyRead,
            errors.recoveryReadFailed,
        )
    }

    private fun requestNotificationsOnce() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED &&
            !settings.getBoolean(NOTIFICATION_REQUESTED, false)
        ) {
            settings.edit().putBoolean(NOTIFICATION_REQUESTED, true).apply()
            runCatching { notificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS) }
                .onFailure { VpnDiagnostics.recordAsync(DiagnosticCode.NotificationSettingsFailed, it) }
        }
    }

    private fun openNotificationSettings() {
        runCatching {
            startActivity(Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, packageName))
        }.onFailure { VpnDiagnostics.recordAsync(DiagnosticCode.NotificationSettingsFailed, it) }
    }

    private fun openVpnSettings() {
        runCatching { startActivity(Intent(Settings.ACTION_VPN_SETTINGS)) }.recoverCatching {
            startActivity(Intent(Settings.ACTION_SETTINGS))
        }.onFailure {
            Toast.makeText(this, R.string.vpn_settings_unavailable, Toast.LENGTH_LONG).show()
        }
    }

    private fun updateSystemBars(dark: Boolean, enforceNavigationContrast: Boolean = false) {
        val transparent = android.graphics.Color.TRANSPARENT
        val style = if (dark) SystemBarStyle.dark(transparent) else SystemBarStyle.light(transparent, transparent)
        val navigationStyle = if (enforceNavigationContrast) {
            SystemBarStyle.auto(transparent, transparent) { dark }
        } else {
            style
        }
        applyAppearanceWindowBars(window, dark, enforceNavigationContrast) {
            enableEdgeToEdge(statusBarStyle = style, navigationBarStyle = navigationStyle)
        }
    }

    companion object {
        private const val PENDING_VPN_CONSENT = "pending_vpn_consent"
        private const val PENDING_VPN_SWITCH = "pending_vpn_switch"
        private const val SWITCH_TARGET = "target"
        private const val SWITCH_APPLICATION = "application"
        private const val NOTIFICATION_REQUESTED = "notification_requested"
        private const val PENDING_REPORT_ID = "pending_report"
        private const val EXPORT_EPOCH = "diagnostic_export_epoch"
        private const val PICKER_REPORT_KEY = "picker_report_key"
        private const val WRITING_REPORT_ID = "writing_report"
        private const val PREPARING_REPORT_ID = "preparing_report"
        private const val RETRY_REPORT_ID = "retry_report"
        private const val SNAPSHOT_PREFIX = "snapshot:"
        private const val COMBINED_REPORT_PREFIX = "combined:"
        private const val TRANSPORT_REPORT_ID = "transport"
        private const val PREVIOUS_PROCESS = "previous_process"
        private const val PENDING_DIAGNOSTIC_REQUEST = "pending_diagnostic_request"
    }

    private data class VpnSelection(val target: String?, val application: String?)
}
