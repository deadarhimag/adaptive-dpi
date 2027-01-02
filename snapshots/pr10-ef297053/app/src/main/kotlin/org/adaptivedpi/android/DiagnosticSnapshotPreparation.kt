package org.adaptivedpi.android

import android.content.Context
import android.net.Uri
import androidx.annotation.MainThread
import androidx.activity.result.ActivityResultLauncher
import androidx.activity.result.ActivityResultRegistry
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.mutableStateOf
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Deferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.async
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticCode
import org.adaptivedpi.android.vpn.diagnostics.TransportDiagnostics
import org.adaptivedpi.android.vpn.diagnostics.VpnDiagnostics
import org.adaptivedpi.android.vpn.diagnostics.VpnEventHistory
import java.util.UUID

/** Связывает callback AndroidX с ключом запуска, который переживает пересоздание Activity. */
internal class DiagnosticDocumentPicker(
    private val registry: ActivityResultRegistry,
    private val onResult: (String, Uri?) -> Unit,
) {
    private var launcher: ActivityResultLauncher<String>? = null

    fun register(key: String): ActivityResultLauncher<String> {
        close()
        return registry.register(key, ActivityResultContracts.CreateDocument("text/plain")) { uri ->
            onResult(key, uri)
        }.also { launcher = it }
    }

    fun close() {
        launcher?.unregister()
        launcher = null
    }
}

/** Владелец подготовки и записи, пока существует задача Activity, включая пересоздание. */
internal class DiagnosticSnapshotPreparation(
    private val snapshotExists: suspend (Context, String) -> Boolean = { context, name ->
        withContext(Dispatchers.IO) { DiagnosticExports.hasPending(context, name) }
    },
) : ViewModel() {
    data class Picker(
        val id: String,
        val key: String?,
        val transport: List<String>? = null,
        val epoch: Long = DiagnosticExports.epoch,
    )
    data class Preparation(val name: String, val creating: Boolean, val job: Deferred<DiagnosticExports.PreparedSnapshot>)
    private data class Recovery(val id: String, val picker: Picker?)

    private var snapshot: Preparation? = null
    private var initialized = false
    private var write: Job? = null
    private var recovering: Recovery? = null
    private var recoveryJob: Job? = null
    var picker: Picker? = null
        get() = field?.takeIf { it.epoch == DiagnosticExports.epoch }
        private set
    private var writingRequest: Picker? = null
    val writing get() = writingRequest?.takeIf { it.epoch == DiagnosticExports.epoch }?.id
    val retry = mutableStateOf<String?>(null)
    val feedback = mutableStateOf<Int?>(null)
    val retryOnSave get() = retry.value ?: recovering?.takeIf { it.picker == null }?.id
    val clearingLogs get() = DiagnosticExports.clearingLogs
    val clearFeedback = mutableStateOf<List<Int>?>(null)
    val busy get() = clearingLogs.value || picker != null || writing != null || retryOnSave != null

    @MainThread
    fun clearLogs(context: Context) {
        if (clearingLogs.value) return
        clearingLogs.value = true
        val documentUnconfirmed = DiagnosticExports.invalidatePreviews()
        picker = null
        writingRequest = null
        write = null
        recovering = null
        recoveryJob?.cancel()
        recoveryJob = null
        feedback.value = null
        transportPreviewState.value = null
        transportPreparingState.value = false
        retry.value = null
        snapshot?.job?.cancel()
        snapshot = null
        val app = context.applicationContext
        viewModelScope.launch {
            try {
                clearFeedback.value = withContext(Dispatchers.IO + NonCancellable) {
                    clearDiagnosticLogSources(
                        documentUnconfirmed,
                        reports = { DiagnosticExports.clearPending(app) },
                        errors = VpnDiagnostics::clearLogs,
                        transport = TransportDiagnostics::clearLogs,
                        vpnEvents = { VpnEventHistory.clear(resetDrops = true) },
                    ).map {
                        when (it) {
                            DiagnosticLogClearIssue.Reports -> R.string.logs_clear_reports
                            DiagnosticLogClearIssue.ReportsAfterRestart -> R.string.logs_clear_reports_restart
                            DiagnosticLogClearIssue.Errors -> R.string.logs_clear_errors
                            DiagnosticLogClearIssue.Transport -> R.string.transport_journal
                            DiagnosticLogClearIssue.VpnEvents -> R.string.vpn_journal_title
                            DiagnosticLogClearIssue.DocumentOutcome -> R.string.logs_clear_document_unknown
                        }
                    }
                }
            } finally {
                clearingLogs.value = false
            }
        }
    }

    fun restore(picker: Picker?, writing: String?, retry: String?): Boolean {
        if (initialized) return false
        initialized = true
        val restored = picker?.takeIf { it.epoch == DiagnosticExports.epoch }
        this.picker = restored
        (restored?.id ?: retry ?: writing)?.let { recovering = Recovery(it, restored) }
        return true
    }

    @MainThread
    fun recoverIfNeeded(context: Context, snapshotName: (String) -> String?): Job? {
        val saved = recovering ?: return null
        recoveryJob?.let { return it }
        val name = snapshotName(saved.id)
        val app = context.applicationContext
        return viewModelScope.launch {
            val exists = name != null && snapshotExists(app, name)
            // Принятый callback уже передал запрос записи или отмене.
            if (recovering !== saved) return@launch
            // Эта публикация на Main окончательно завершает прежний ключ.
            recovering = null
            if (saved.picker != null) {
                picker = null
            }
            if (exists) retry.value = saved.id
            else if (name != null) DiagnosticExports.releasePending(name)
        }.also { recoveryJob = it }
    }

    private val transportPreviewState = mutableStateOf<List<String>?>(null)
    val transportPreview get() = transportPreviewState.value
    private val transportPreparingState = mutableStateOf(false)
    val transportPreparing get() = transportPreparingState.value

    @MainThread
    fun prepareTransportPreview(): Job? {
        if (transportPreparing || transportPreview != null || busy) return null
        transportPreparingState.value = true
        val epoch = DiagnosticExports.epoch
        return viewModelScope.launch {
            try {
                val report = DiagnosticExports.transportReport()
                if (epoch == DiagnosticExports.epoch) transportPreviewState.value = report
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                if (epoch == DiagnosticExports.epoch) {
                    VpnDiagnostics.recordAsync(DiagnosticCode.SaveFailed, error)
                    feedback.value = R.string.diagnostic_save_failed_export
                }
            } finally {
                if (epoch == DiagnosticExports.epoch) transportPreparingState.value = false
            }
        }
    }

    @MainThread
    fun takeTransportPreview(expected: List<String>): List<String>? {
        if (clearingLogs.value || transportPreview !== expected) return null
        transportPreviewState.value = null
        return expected
    }

    fun startPicker(id: String, transport: List<String>? = null): String {
        check(!busy)
        val key = "diagnostic-document:${UUID.randomUUID()}"
        picker = Picker(id, key, transport)
        return key
    }

    fun abandonPicker(key: String) {
        if (picker?.key == key) picker = null
    }

    fun prepare(context: Context, name: String, report: String?) {
        check(snapshot == null)
        val app = context.applicationContext
        val epoch = DiagnosticExports.epoch
        val job = viewModelScope.async(Dispatchers.IO) {
            if (report == null) DiagnosticExports.armRetry(app, name, epoch)
            else {
                DiagnosticExports.storePending(app, report, name, epoch)
                DiagnosticExports.PreparedSnapshot.Ready
            }
        }
        snapshot = Preparation(name, report != null, job)
    }

    fun taskFor(name: String) = snapshot?.takeIf { it.name == name }

    fun take(name: String) = taskFor(name)?.also { snapshot = null }?.job

    @MainThread
    fun finishPicker(context: Context, uri: Uri?, key: String?, snapshotName: (String) -> String?, transportId: String): Job? {
        val request = picker?.takeIf { it.key == key } ?: return null
        if (clearingLogs.value || request.epoch != DiagnosticExports.epoch || writing != null) return null
        val id = request.id
        val name = snapshotName(id)
        picker = null
        recovering = null
        writingRequest = request
        val app = context.applicationContext
        write = viewModelScope.launch {
            try {
                val result = withContext(Dispatchers.IO) {
                    if (request.epoch != DiagnosticExports.epoch) return@withContext null
                    if (uri == null) {
                        if (name != null && !DiagnosticExports.cancelPending(app, name, request.epoch)) {
                            return@withContext R.string.diagnostic_outcome_unknown
                        }
                        return@withContext null
                    }
                    if (id == transportId) {
                        val report = request.transport ?: return@withContext R.string.diagnostic_missing
                        ensureActive()
                        if (!DiagnosticExports.saveTransportJournal(app, uri, report, request.epoch)) {
                            return@withContext null
                        }
                    } else {
                        if (name != null) {
                            when (DiagnosticExports.claimWrite(app, name, request.epoch)) {
                                DiagnosticExports.WriteClaim.Missing -> return@withContext R.string.diagnostic_missing
                                DiagnosticExports.WriteClaim.Interrupted -> return@withContext R.string.diagnostic_outcome_unknown
                                DiagnosticExports.WriteClaim.Claimed -> Unit
                            }
                        }
                        val report = if (name != null) DiagnosticExports.readPending(app, name)
                            else VpnDiagnostics.events.value.firstOrNull { it.id.toString() == id }?.report()
                        if (report == null) return@withContext R.string.diagnostic_missing
                        ensureActive()
                        if (!DiagnosticExports.save(app, uri, report, request.epoch)) return@withContext null
                        if (name != null) DiagnosticExports.deletePending(app, name, request.epoch)
                    }
                    R.string.diagnostic_saved
                }
                if (writingRequest !== request || request.epoch != DiagnosticExports.epoch) return@launch
                if (result == R.string.diagnostic_outcome_unknown) {
                    retry.value = id
                } else {
                    if (result == R.string.diagnostic_missing && name != null) DiagnosticExports.releasePending(name)
                    feedback.value = result
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                if (writingRequest === request && request.epoch == DiagnosticExports.epoch) {
                    if (name != null) retry.value = id
                    VpnDiagnostics.recordAsync(DiagnosticCode.SaveFailed, error)
                    feedback.value = R.string.diagnostic_save_failed_export
                }
            } finally {
                if (writingRequest === request) {
                    writingRequest = null
                    write = null
                }
            }
        }
        return write
    }

    fun clearFinishedOwner(name: String) {
        val operation = take(name) ?: write
        if (operation == null) DiagnosticExports.releasePending(name)
        else operation.invokeOnCompletion { DiagnosticExports.releasePending(name) }
    }

    fun discard(context: Context, name: String) {
        DiagnosticExports.releasePending(name)
        val app = context.applicationContext
        val epoch = DiagnosticExports.epoch
        viewModelScope.launch(Dispatchers.IO) { DiagnosticExports.deletePending(app, name, epoch) }
    }
}
