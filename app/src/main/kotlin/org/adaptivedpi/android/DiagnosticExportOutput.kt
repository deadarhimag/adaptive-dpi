package org.adaptivedpi.android

import androidx.annotation.MainThread
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch

/** На Main резервирует общий выход до передачи chooser или завершения очистки. */
internal class DiagnosticExportOutput {
    private var chooser: Job? = null

    @MainThread
    fun isAvailable(safBusy: Boolean): Boolean = !safBusy && chooser?.isCompleted != false

    @MainThread
    fun launchChooser(
        scope: CoroutineScope,
        safBusy: Boolean,
        block: suspend CoroutineScope.() -> Unit,
    ): Boolean {
        if (!isAvailable(safBusy)) return false
        val job = scope.launch(start = CoroutineStart.LAZY, block = block)
        chooser = job
        return job.start()
    }
}
