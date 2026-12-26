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
    data class Picker(val id: String, val key: String?, val transport: List<String>? = null, val epoch: Long = DiagnosticExports.epoch)
    data class Preparation(val name: String, val creating: Boolean, val job: Deferred<DiagnosticExports.PreparedSnapshot>)
    private data class Recovery(val id: String, val picker: Picker?)

    private var snapshot: Preparation? = null
    private var initialized = false
    private var write: Job? = null
    private var recovering: Recovery? = null
    private var recoveryJob: Job? = null
    var picker: Picker? = null
        private set
    private var writingRequest: Picker? = null
    val writing get() = writingRequest?.takeIf { it.epoch == DiagnosticExports.epoch }?.id
    val retry = mutableStateOf<String?>(null)
    val feedback = mutableStateOf<Int?>(null)
    val clearingLogs get() = DiagnosticExports.clearingLogs
    val clearFeedback = mutableStateOf<List<Int>?>(null)
    private var sharing: String? = null
    val retryOnSave get() = retry.value ?: sharing ?: recovering?.takeIf { it.picker == null }?.id
    val saving get() = clearingLogs.value || picker != null || writing != null
    val busy get() = saving || retryOnSave != null
    val exportOutput = DiagnosticExportOutput()

    @MainThread
    fun clearLogs(context: Context) {
        if (clearingLogs.value) return
        clearingLogs.value = true
        val documentUnconfirmed = DiagnosticExports.invalidatePreviews()
        picker = null
        writingRequest = null
        write = null
        recovering = null
        retry.value = null
        sharing = null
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

    // Во время запуска скрываем повтор, но сохраняем владение и ID для восстановления.
    @MainThread
    fun beginShare(id: String): Boolean {
        if (retry.value != id || sharing != null) return false
        sharing = id
        retry.value = null
        return true
    }

    @MainThread
    fun finishShare(context: Context, id: String, name: String, launched: Boolean) {
        if (sharing != id) return
        sharing = null
        if (launched) discard(context, name) else retry.value = id
    }

    fun restore(picker: Picker?, writing: String?, retry: String?): Boolean {
        if (initialized) return false
        initialized = true
        this.picker = picker
        (picker?.id ?: retry ?: writing)?.let { recovering = Recovery(it, picker) }
        return true
    }

    @MainThread
    fun recoverIfNeeded(context: Context, snapshotName: (String) -> String?): Job? {
        val saved = recovering ?: return null
        recoveryJob?.let { return it }
        val name = snapshotName(saved.id)
        val app = context.applicationContext
        return viewModelScope.launch {
            val exists = try {
                name != null && snapshotExists(app, name)
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                false
            }
            // Принятый callback уже передал запрос записи или отмене.
            if (recovering !== saved) return@launch
            // Эта публикация на Main окончательно завершает прежний ключ.
            recovering = null
            if (saved.picker != null) {
                picker = null
            }
            if (exists) retry.value = saved.id
            else {
                if (name != null) DiagnosticExports.releasePending(name)
                feedback.value = R.string.diagnostic_missing
            }
        }.also { recoveryJob = it }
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
            if (report == null) DiagnosticExports.armRetry(app, name)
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
        if (writing != null) return null
        val id = request.id
        val name = snapshotName(id)
        picker = null
        recovering = null
        writingRequest = request
        val app = context.applicationContext
        val epoch = request.epoch
        write = viewModelScope.launch {
            try {
                val result = withContext(Dispatchers.IO) {
                    if (epoch != DiagnosticExports.epoch || clearingLogs.value) return@withContext R.string.diagnostic_missing
                    if (uri == null) {
                        if (name != null && !DiagnosticExports.cancelPending(app, name)) {
                            return@withContext R.string.diagnostic_outcome_unknown
                        }
                        return@withContext null
                    }
                    if (id == transportId) {
                        // После гибели процесса показанного журнала уже нет.
                        val report = request.transport ?: return@withContext R.string.diagnostic_missing
                        ensureActive()
                        if (!DiagnosticExports.saveTransportJournal(app, uri, report, epoch)) {
                            return@withContext R.string.diagnostic_missing
                        }
                    } else {
                        // Прежний ID события без снимка не даёт права читать текущее событие.
                        if (name == null) return@withContext R.string.diagnostic_missing
                        val expected = DiagnosticExports.expectedFingerprint(id)
                        if (expected == null) {
                            // Старый URI погашен. До повторного просмотра не трогаем даже маркер записи.
                            return@withContext if (DiagnosticExports.hasPending(app, name)) R.string.diagnostic_outcome_unknown
                                else R.string.diagnostic_missing
                        }
                        when (DiagnosticExports.claimWrite(app, name)) {
                            DiagnosticExports.WriteClaim.Missing -> return@withContext R.string.diagnostic_missing
                            DiagnosticExports.WriteClaim.Interrupted -> return@withContext R.string.diagnostic_outcome_unknown
                            DiagnosticExports.WriteClaim.Claimed -> Unit
                        }
                        val report = DiagnosticExports.readPending(app, name)
                            ?: return@withContext R.string.diagnostic_missing
                        if (expected != DiagnosticExports.fingerprint(report)) {
                            return@withContext R.string.diagnostic_missing
                        }
                        ensureActive()
                        if (!DiagnosticExports.save(app, uri, report, epoch)) {
                            return@withContext R.string.diagnostic_missing
                        }
                        if (epoch == DiagnosticExports.epoch) DiagnosticExports.deletePending(app, name)
                    }
                    R.string.diagnostic_saved
                }
                if (epoch != DiagnosticExports.epoch) return@launch
                if (result == R.string.diagnostic_outcome_unknown) {
                    retry.value = id
                } else {
                    if (result == R.string.diagnostic_missing && name != null) DiagnosticExports.releasePending(name)
                    feedback.value = result
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                if (epoch != DiagnosticExports.epoch) return@launch
                if (name != null) retry.value = id
                VpnDiagnostics.recordAsync(DiagnosticCode.SaveFailed, error)
                feedback.value = R.string.diagnostic_save_failed_export
            } finally {
                if (writingRequest === request) writingRequest = null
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
        viewModelScope.launch(Dispatchers.IO) { DiagnosticExports.deletePending(app, name) }
    }
}
