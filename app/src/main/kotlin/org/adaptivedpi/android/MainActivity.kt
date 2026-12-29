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
import androidx.appcompat.app.AppCompatActivity
import androidx.appcompat.app.AppCompatDelegate
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.res.stringResource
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
import org.adaptivedpi.android.ui.DiagnosticExportDialog
import org.adaptivedpi.android.ui.LocalAppearance
import org.adaptivedpi.android.ui.ScrollableWindow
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
import org.adaptivedpi.android.vpn.diagnostics.descriptionRes
import java.io.File
import java.util.Locale
import java.util.UUID

class MainActivity : AppCompatActivity() {
    private val settings by lazy { getSharedPreferences("settings", MODE_PRIVATE) }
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

    // Этот ключ AndroidX уже мог сохраниться в задачах предыдущей версии.
    init {
        registerForActivityResult(ActivityResultContracts.CreateDocument("text/plain")) { uri ->
            onDiagnosticDocument(null, uri)
        }
    }

    private fun onDiagnosticDocument(key: String?, uri: Uri?) {
        snapshotPreparation.finishPicker(applicationContext, uri, key, ::snapshotName, TRANSPORT_REPORT_ID)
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
        app.onActivityLanguageReady()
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
        val restoredPicker = savedInstanceState?.getString(PENDING_REPORT_ID)
            ?.takeUnless { it == COMBINED_REPORT_PREFIX || it == SNAPSHOT_PREFIX }
            ?.let { DiagnosticSnapshotPreparation.Picker(it, savedInstanceState.getString(PICKER_REPORT_KEY)) }
        if (snapshotPreparation.restore(restoredPicker, savedInstanceState?.getString(WRITING_REPORT_ID),
                savedInstanceState?.getString(RETRY_REPORT_ID))) {
            listOfNotNull(snapshotPreparation.picker?.id, snapshotPreparation.retryOnSave)
                .mapNotNull(::snapshotName).forEach(DiagnosticExports::retainPending)
        }
        snapshotPreparation.picker?.key?.let(documentPicker::register)
        preparingReportId = savedInstanceState?.getString(PREPARING_REPORT_ID)?.takeIf { snapshotName(it) != null }
        preparingReportId?.let { id ->
            val name = checkNotNull(snapshotName(id))
            if (snapshotPreparation.taskFor(name) == null) DiagnosticExports.retainPending(name)
            openPreparedReport(id, name)
        }
        savedInstanceState?.getString(PREVIOUS_PROCESS)?.let(VpnController::activityRestored)
        diagnosticRequest.value = if (savedInstanceState == null) {
            VpnDiagnostics.eventId(intent)
        } else {
            savedInstanceState.getString(PENDING_DIAGNOSTIC_REQUEST)?.let(UUID::fromString)
        }

        val systemDark = (resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK) ==
            Configuration.UI_MODE_NIGHT_YES
        val initialAppearance = appearanceSettings.appearance.value.value
        val initialBackground = AdaptiveDpiTheme.windowBackground(initialAppearance, systemDark)
        window.setBackgroundDrawable(ColorDrawable(initialBackground.toArgb()))
        enableEdgeToEdge()
        setContent {
            val locales = LocalConfiguration.current.locales
            val phoneLocale by app.phoneLanguage.locale.collectAsStateWithLifecycle()
            LaunchedEffect(locales) { app.onActivityLanguageReady() }
            val appearance by appearanceSettings.appearance.collectAsStateWithLifecycle()
            val mode = appearance.value.mode
            val useDarkTheme = mode.isDark(isSystemInDarkTheme())
            SideEffect { updateSystemBars(useDarkTheme) }

            AdaptiveDpiTheme(appearance.value) {
                val windowBackground = MaterialTheme.colorScheme.background.toArgb()
                LaunchedEffect(windowBackground) {
                    window.setBackgroundDrawable(ColorDrawable(windowBackground))
                }
                val vpnState = VpnController.state.collectAsStateWithLifecycle().value
                val resourcesBlocked = VpnController.resourcesBlocked.collectAsStateWithLifecycle().value
                val cleanupDelay = VpnController.cleanupDelay.collectAsStateWithLifecycle().value
                LaunchedEffect(vpnState, resourcesBlocked) { refreshVpnAvailability() }
                val switchOpen = pendingVpnSwitch.value != null && vpnState.canStart && !resourcesBlocked
                val retryId = snapshotPreparation.retry.value
                val sessionDialog = remember(DiagnosticExports.visibleEpoch.longValue) { mutableStateOf(false) }
                CompositionLocalProvider(LocalAppearance provides AppearanceUi(appearance, appearanceSettings)) {
                    AdaptiveDpiApp(
                        vpnState = vpnState,
                        resourcesBlocked = resourcesBlocked,
                        cleanupDelay = cleanupDelay,
                        vpnAvailability = vpnAvailability.value,
                        themeMode = mode,
                        diagnosticEvents = VpnDiagnostics.events.collectAsStateWithLifecycle().value,
                        diagnosticRequest = diagnosticRequest.value,
                        onDiagnosticRequestHandled = { diagnosticRequest.value = null },
                        onDiagnosticAcknowledge = VpnDiagnostics::acknowledgeAsync,
                        onSaveDiagnostic = ::saveDiagnostic,
                        onShareDiagnostic = ::shareDiagnostic,
                        vpnEventHistory = VpnEventHistory.state.collectAsStateWithLifecycle().value,
                        clearingLogs = snapshotPreparation.clearingLogs.value,
                        logsEpoch = DiagnosticExports.visibleEpoch.longValue,
                        onClearLogs = ::clearLogs,
                        onClearVpnEventHistory = ::clearVpnEventHistory,
                        onBuildCombinedReport = ::buildCombinedReport,
                        onSaveCombinedReport = ::saveCombinedReport,
                        onShareCombinedReport = { shareReport(DiagnosticExports.COMBINED_FILE_NAME, it) },
                        onStartVpn = { requestVpnStart() },
                        onStartTransport = { requestVpnStart(it) },
                        onStartApplicationTransport = { requestVpnStart(application = it) },
                        transport = VpnController.transport.collectAsStateWithLifecycle().value,
                        transportJournal = TransportDiagnostics.state.collectAsStateWithLifecycle().value,
                        onBuildTransportJournal = ::buildTransportReport,
                        onSaveTransportJournal = ::requestSaveTransportJournal,
                        onShareTransportJournal = ::requestShareTransportJournal,
                        onStopVpn = VpnController::stop,
                        onVpnSettings = ::openVpnSettings,
                        onThemeChange = ::saveTheme,
                        onNotificationSettings = ::openNotificationSettings,
                        onFollowPhoneLanguage = ::followPhoneLanguage,
                        phoneLocale = phoneLocale,
                        activityDialogOpen = switchOpen || retryId != null || sessionDialog.value,
                        onSessionExport = {
                            sessionExport.selectCurrentSession()
                            sessionDialog.value = true
                        },
                    )
                }
                if (sessionDialog.value && !switchOpen && retryId == null && !snapshotPreparation.clearingLogs.value) {
                    val report by sessionExport.report.collectAsStateWithLifecycle()
                    val pending by sessionExport.pending.collectAsStateWithLifecycle()
                    VpnSessionExportDialog(
                        report = report,
                        pending = pending,
                        onCapture = sessionExport::capture,
                        onReset = {
                            sessionExport.clear()
                            sessionExport.selectCurrentSession()
                        },
                        onDismiss = { sessionDialog.value = false },
                        onSave = { selected ->
                            sessionDialog.value = false
                            saveVpnSessionReport(selected)
                        },
                    )
                }
                val feedback = snapshotPreparation.feedback.value
                val clearFeedback = snapshotPreparation.clearFeedback.value
                LaunchedEffect(clearFeedback) {
                    if (clearFeedback != null) {
                        val message = if (clearFeedback.isEmpty()) getString(R.string.logs_clear_done)
                        else getString(R.string.logs_clear_partial, clearFeedback.joinToString(", ") { getString(it) })
                        Toast.makeText(this@MainActivity, message, Toast.LENGTH_LONG).show()
                        snapshotPreparation.clearFeedback.value = null
                    }
                }
                LaunchedEffect(feedback) {
                    if (feedback != null) {
                        Toast.makeText(this@MainActivity, feedback, Toast.LENGTH_SHORT).show()
                        snapshotPreparation.feedback.value = null
                    }
                }
                val review = remember(retryId, DiagnosticExports.visibleEpoch.longValue) { mutableStateOf(false) }
                val retryPreview = remember(retryId, DiagnosticExports.visibleEpoch.longValue) { mutableStateOf<String?>(null) }
                if (!switchOpen && retryId != null && !snapshotPreparation.clearingLogs.value) {
                    val legacy = DiagnosticExports.expectedFingerprint(retryId) == null
                    val report = retryPreview.value
                    if (review.value && report != null) {
                        DiagnosticExportDialog(
                            R.string.diagnostic_preview,
                            onSave = { saveReviewed(retryId, report) },
                            onShare = { shareReport(snapshotFileName(retryId), report, retryId) },
                            onCancel = {
                                retryPreview.value = null
                                review.value = false
                            },
                            preview = listOf(report),
                        )
                    } else {
                        if (review.value) {
                            LaunchedEffect(retryId) {
                                retryPreview.value = readReview(retryId)
                                if (retryPreview.value == null) review.value = false
                            }
                        }
                        ScrollableWindow(
                            dismiss = { discardRetry(retryId) },
                            title = stringResource(R.string.diagnostic_retry),
                            scroll = rememberScrollState(),
                            body = { Text(stringResource(R.string.diagnostic_retry_message)) },
                            actions = {
                                TextButton(
                                    enabled = !review.value,
                                    onClick = { if (legacy) review.value = true else retrySnapshot(retryId) },
                                ) {
                                    Text(stringResource(if (legacy) R.string.diagnostic_preview else R.string.diagnostic_retry))
                                }
                                TextButton(onClick = { discardRetry(retryId) }) { Text(stringResource(R.string.cancel)) }
                            },
                        )
                    }
                }
                if (switchOpen) {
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

    internal fun followPhoneLanguage() {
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
        if (VpnController.consumeRevokedRestart(this, intent) && pendingVpnSwitch.value == null) requestVpnStart()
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

    private fun saveDiagnostic(event: DiagnosticEvent, report: String) {
        saveSnapshot(report, DiagnosticExports.fileName(event))
    }

    private fun saveCombinedReport(report: String) = saveSnapshot(report, DiagnosticExports.COMBINED_FILE_NAME)

    private fun saveVpnSessionReport(report: VpnSessionExportReport) {
        val epoch = DiagnosticExports.epoch
        lifecycleScope.launch {
            val text = withContext(Dispatchers.Default) { report.text() }
            lifecycle.withResumed {
                if (epoch == DiagnosticExports.epoch) saveSnapshot(text, "adaptive-dpi-vpn-session.txt")
            }
        }
    }

    private fun saveSnapshot(report: String, fileName: String) {
        if (!snapshotPreparation.exportOutput.isAvailable(safBusy())) return
        val name = "${UUID.randomUUID()}.txt"
        val id = "$SNAPSHOT_PREFIX$fileName:${DiagnosticExports.fingerprint(report)}:$name"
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
                snapshotPreparation.take(name)
                if (epoch != DiagnosticExports.epoch) return@withResumed
                when (prepared) {
                    null -> {
                        if (creating) snapshotPreparation.discard(applicationContext, name)
                        else snapshotPreparation.retry.value = id
                        reportExportError(DiagnosticCode.SaveFailed, checkNotNull(failure))
                    }
                    DiagnosticExports.PreparedSnapshot.Ready -> {
                        if (DiagnosticExports.expectedFingerprint(id) == null || !requestSave(id, snapshotFileName(id))) {
                            snapshotPreparation.retry.value = id
                        }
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

    private suspend fun readReview(id: String): String? {
        val name = snapshotName(id) ?: return null
        val report = try {
            withContext(Dispatchers.IO) { DiagnosticExports.reviewPending(applicationContext, name) }
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (error: Exception) {
            reportExportError(DiagnosticCode.SaveFailed, error)
            return null
        }
        if (snapshotPreparation.retry.value != id) return null
        if (report == null) {
            snapshotPreparation.retry.value = null
            DiagnosticExports.releasePending(name)
            snapshotPreparation.feedback.value = R.string.diagnostic_missing
        }
        return report
    }

    private fun saveReviewed(id: String, report: String) {
        if (snapshotPreparation.retry.value != id) return
        val name = snapshotName(id) ?: return
        val confirmed = "$SNAPSHOT_PREFIX${snapshotFileName(id)}:${DiagnosticExports.fingerprint(report)}:$name"
        retrySnapshot(id, confirmed)
    }

    private fun retrySnapshot(id: String, confirmed: String = id) {
        if (snapshotPreparation.retry.value != id || DiagnosticExports.expectedFingerprint(confirmed) == null) return
        if (!snapshotPreparation.exportOutput.isAvailable(safBusy(retrying = true))) return
        val name = snapshotName(id) ?: return
        snapshotPreparation.retry.value = null
        preparingReportId = confirmed
        snapshotPreparation.prepare(applicationContext, name, report = null)
        openPreparedReport(confirmed, name)
    }

    private fun discardRetry(id: String) {
        if (snapshotPreparation.retry.value != id) return
        snapshotPreparation.retry.value = null
        snapshotName(id)?.let { snapshotPreparation.discard(applicationContext, it) }
    }

    private fun snapshotName(id: String): String? = when {
        id.startsWith(SNAPSHOT_PREFIX) -> id.removePrefix(SNAPSHOT_PREFIX).substringAfterLast(':', "").ifEmpty { null }
        id.startsWith(COMBINED_REPORT_PREFIX) -> id.removePrefix(COMBINED_REPORT_PREFIX).ifEmpty { null }
        else -> null
    }

    private fun snapshotFileName(id: String) =
        if (id.startsWith(SNAPSHOT_PREFIX)) id.removePrefix(SNAPSHOT_PREFIX).substringBefore(':') else DiagnosticExports.COMBINED_FILE_NAME

    private suspend fun buildTransportReport(): List<String>? = try {
        DiagnosticExports.transportReport()
    } catch (cancelled: CancellationException) {
        throw cancelled
    } catch (error: Exception) {
        reportExportError(DiagnosticCode.SaveFailed, error)
        null
    }

    private fun requestSaveTransportJournal(report: List<String>): Boolean =
        requestSave(TRANSPORT_REPORT_ID, DiagnosticExports.TRANSPORT_FILE_NAME, report)

    private fun requestShareTransportJournal(report: List<String>): Boolean =
        shareReport { epoch -> DiagnosticExports.prepareTransportShare(applicationContext, report, epoch) }

    private fun safBusy(retrying: Boolean = false): Boolean =
        preparingReportId != null || if (retrying) snapshotPreparation.saving else snapshotPreparation.busy

    private fun requestSave(id: String, fileName: String): Boolean = requestSave(id, fileName, null)

    private fun requestSave(id: String, fileName: String, transport: List<String>?): Boolean {
        if (!snapshotPreparation.exportOutput.isAvailable(safBusy())) return false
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

    private fun shareDiagnostic(event: DiagnosticEvent, report: String) = shareReport(DiagnosticExports.fileName(event), report)

    private fun shareReport(fileName: String, report: String, retryId: String? = null) {
        shareReport(retryId) { epoch -> DiagnosticExports.prepareShare(applicationContext, fileName, report, epoch) }
    }

    private fun shareReport(retryId: String? = null, prepare: (Long) -> DiagnosticExports.ShareDraft): Boolean {
        val name = retryId?.let {
            if (snapshotPreparation.retry.value != it) return false
            snapshotName(it) ?: return false
        }
        val epoch = DiagnosticExports.epoch
        return snapshotPreparation.exportOutput.launchChooser(lifecycleScope, safBusy(retrying = retryId != null)) {
            if (DiagnosticExports.epoch != epoch) return@launchChooser
            var draft: DiagnosticExports.ShareDraft? = null
            var attachment: File? = null
            if (retryId != null && !snapshotPreparation.beginShare(retryId)) return@launchChooser
            var launched = false
            try {
                withContext(Dispatchers.IO) { draft = prepare(epoch) }
                if (DiagnosticExports.epoch != epoch) return@launchChooser
                val send = DiagnosticExports.shareIntent(applicationContext, checkNotNull(draft)) { attachment = it }
                startActivity(DiagnosticExports.shareChooser(send, getString(R.string.diagnostic_share)))
                launched = true
            } catch (error: CancellationException) {
                throw error
            } catch (error: Exception) {
                if (DiagnosticExports.epoch == epoch) reportExportError(DiagnosticCode.ShareFailed, error)
            } finally {
                if (retryId != null && name != null) snapshotPreparation.finishShare(applicationContext, retryId, name, launched)
                // При отмене между IO и Main результат withContext мог не дойти до вызывающего кода.
                if (!launched) {
                    withContext(NonCancellable + Dispatchers.IO) {
                        draft?.file?.delete()
                        attachment?.delete()
                    }
                }
            }
        }
    }

    private fun reportExportError(code: DiagnosticCode, error: Exception) {
        Toast.makeText(this, getString(code.descriptionRes), Toast.LENGTH_LONG).show()
        VpnDiagnostics.recordAsync(code, error)
    }

    private fun clearLogs() {
        sessionExport.clear()
        preparingReportId = null
        diagnosticRequest.value = null
        snapshotPreparation.clearLogs(applicationContext)
        documentPicker.close()
    }

    private fun clearVpnEventHistory() {
        if (snapshotPreparation.clearingLogs.value) return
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
        return combinedDiagnosticReport(
            info?.versionName, Build.VERSION.RELEASE, Build.VERSION.SDK_INT, Build.MODEL,
            VpnController.state.value, VpnEventHistory.state.value, VpnDiagnostics.events.value,
            VpnController.transport.value,
            TransportDiagnostics.state.value,
            build,
            VpnDiagnostics.unreadableRecords,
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

    private fun updateSystemBars(dark: Boolean) {
        val transparent = android.graphics.Color.TRANSPARENT
        val style = if (dark) SystemBarStyle.dark(transparent) else SystemBarStyle.light(transparent, transparent)
        enableEdgeToEdge(statusBarStyle = style, navigationBarStyle = style)
    }

    companion object {
        private const val PENDING_VPN_CONSENT = "pending_vpn_consent"
        private const val PENDING_VPN_SWITCH = "pending_vpn_switch"
        private const val SWITCH_TARGET = "target"
        private const val SWITCH_APPLICATION = "application"
        private const val NOTIFICATION_REQUESTED = "notification_requested"
        private const val PENDING_REPORT_ID = "pending_report"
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
