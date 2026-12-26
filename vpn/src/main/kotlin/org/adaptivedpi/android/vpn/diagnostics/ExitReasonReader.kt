package org.adaptivedpi.android.vpn.diagnostics

import android.app.ActivityManager
import android.app.ApplicationExitInfo
import android.content.Context
import android.os.Build
import java.util.UUID

/** Причина для диагностики и исходный код Android для устойчивого идентификатора события. */
internal data class ProcessExitRecord(
    val pid: Int,
    val timestampMillis: Long,
    val reason: Int,
    val processName: String,
    val platformReason: Int = reason,
)

/** Чтение причин прошлых завершений процесса (`ApplicationExitInfo`, API 30+). */
internal object ExitReasonReader {
    const val MAX_RECORDS = 16

    // compileSdk 36 не содержит констант, добавленных в Android 17 QPR2.
    private const val API_37 = 37
    private const val API_37_2 = 3_700_002
    private const val REASON_MEMORY_LIMITER = 17
    private const val MEMORY_LIMITER_DESCRIPTION = "MemoryLimiter:AnonSwap"

    private fun diagnosticReason(exit: ApplicationExitInfo): Int = when (val reason = exit.reason) {
        REASON_MEMORY_LIMITER -> if (Build.VERSION.SDK_INT >= API_37 && Build.VERSION.SDK_INT_FULL >= API_37_2) {
            reason
        } else {
            ApplicationExitInfo.REASON_UNKNOWN
        }
        // После обновления системы в истории могут остаться записи, созданные на 37.0 и 37.1.
        ApplicationExitInfo.REASON_OTHER -> if (Build.VERSION.SDK_INT >= API_37 &&
            exit.description?.contains(MEMORY_LIMITER_DESCRIPTION) == true
        ) {
            REASON_MEMORY_LIMITER
        } else {
            reason
        }
        else -> reason
    }

    fun read(context: Context): List<ProcessExitRecord> {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) return emptyList()
        val manager = checkNotNull(context.getSystemService(ActivityManager::class.java))
        // Лимит применяем после исключения строк, существовавших на момент очистки.
        return manager.getHistoricalProcessExitReasons(context.packageName, 0, 0).map {
            ProcessExitRecord(it.pid, it.timestamp, diagnosticReason(it), it.processName, platformReason = it.reason)
        }
    }

    /** Только причины, которые обработчик исключений не ловит; остальные в журнал не попадают. */
    fun codeOf(reason: Int): DiagnosticCode? = when (reason) {
        ApplicationExitInfo.REASON_CRASH_NATIVE -> DiagnosticCode.ProcessExitNative
        ApplicationExitInfo.REASON_ANR -> DiagnosticCode.ProcessExitAnr
        ApplicationExitInfo.REASON_LOW_MEMORY -> DiagnosticCode.ProcessExitLowMemory
        REASON_MEMORY_LIMITER -> DiagnosticCode.ProcessExitMemoryLimiter
        ApplicationExitInfo.REASON_EXCESSIVE_RESOURCE_USAGE -> DiagnosticCode.ProcessExitResources
        ApplicationExitInfo.REASON_SIGNALED -> DiagnosticCode.ProcessExitSignaled
        else -> null
    }

    /** Одна и та же запись Android всегда даёт один и тот же идентификатор. */
    fun idOf(record: ProcessExitRecord): UUID = UUID.nameUUIDFromBytes(
        "exit\t${record.pid}\t${record.timestampMillis}\t${record.platformReason}\t${record.processName}".toByteArray(Charsets.UTF_8),
    )
}
