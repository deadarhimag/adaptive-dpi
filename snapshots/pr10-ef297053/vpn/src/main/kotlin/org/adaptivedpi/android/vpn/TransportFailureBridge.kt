package org.adaptivedpi.android.vpn

import android.system.ErrnoException
import org.adaptivedpi.android.engine.TransportCategory
import org.adaptivedpi.android.engine.TransportCode
import org.adaptivedpi.android.engine.TransportDirection
import org.adaptivedpi.android.engine.TransportFailure
import org.adaptivedpi.android.engine.TransportFailureReporter
import org.adaptivedpi.android.engine.TransportOperation
import org.adaptivedpi.android.engine.TransportSite
import org.adaptivedpi.android.engine.TransportSubsystem
import org.adaptivedpi.android.vpn.diagnostics.TransportSessionDiagnostics

/** `errno` первого `ErrnoException` в цепочке причин. */
internal fun errnoOfCause(error: Throwable): Int? =
    generateSequence(error, Throwable::cause).take(8).filterIsInstance<ErrnoException>().firstOrNull()?.errno

internal fun TransportSessionDiagnostics.reporter() = TransportFailureReporter(
    errnoOf = ::errnoOfCause,
    sink = { failure ->
        val phase = state
        TransportTestHooks.failureRecorded(id, phase, failure)
        record(phase, failure)
    },
)

internal class NativeTransportObserver(private val diagnostics: TransportSessionDiagnostics) {
    fun accept(records: LongArray) = diagnostics.acceptNative {
        // Заголовок содержит поколение, время и агрегаты пропусков. Следом идут записи по восемь полей.
        val header = categories.size + 2
        if (records.size < header || (records.size - header) % 8 != 0) return@acceptNative
        val epoch = records[0]
        if (epoch !in 0L..0xffff_ffffL) return@acceptNative
        val droppedAt = records[1]
        categories.forEachIndexed { index, category ->
            val count = records[index + 2]
            if (count > 0) diagnostics.recordDropped(category, droppedAt, count, epoch)
        }
        for (offset in header until records.size step 8) {
            val phase = records[offset].toInt()
            val result = records[offset + 1].toInt()
            val errno = records[offset + 2].toInt().takeUnless { it == 0 }
            val categoryIndex = records[offset + 3]
            val stateIndex = records[offset + 4]
            if (categoryIndex !in 0L until categories.size.toLong() || stateIndex !in 0L until VpnState.entries.size.toLong()) continue
            val category = categories[categoryIndex.toInt()]
            val state = VpnState.entries[stateIndex.toInt()]
            val repeats = records[offset + 5]
            val first = records[offset + 6]
            val last = records[offset + 7]
            diagnostics.recordBatch(state, failure(phase, result, errno, category), first, last, repeats, epoch)
        }
    }

    private fun failure(phase: Int, result: Int, errno: Int?, category: TransportCategory): TransportFailure {
        val (code, operation) = when (phase) {
            1 -> TransportCode.HEV_CONFIG to TransportOperation.INIT
            2 -> TransportCode.HEV_LOGGER to TransportOperation.INIT
            3 -> TransportCode.HEV_TASKS to TransportOperation.INIT
            4 -> TransportCode.HEV_TUN_INIT to TransportOperation.INIT
            5 -> TransportCode.HEV_LOOP to TransportOperation.RUN
            6 -> TransportCode.TUN_READ to TransportOperation.READ
            7 -> TransportCode.TUN_WRITE to TransportOperation.WRITE
            8 -> TransportCode.TUN_BUFFER to TransportOperation.READ
            else -> TransportCode.UNKNOWN to TransportOperation.RUN
        }
        val subsystem = if (phase >= 6) TransportSubsystem.TUN else TransportSubsystem.HEV
        val direction = when (operation) {
            TransportOperation.READ -> TransportDirection.OUTBOUND
            TransportOperation.WRITE -> TransportDirection.INBOUND
            else -> TransportDirection.CONTROL
        }
        return TransportFailure(TransportSite(subsystem, operation, direction = direction), category, code, errno, result)
    }

    private companion object {
        // Порядок совпадает с FAULT_CATEGORIES в bridge.c.
        val categories = listOf(TransportCategory.HEV_INIT, TransportCategory.INTERNAL, TransportCategory.TUN_IO,
            TransportCategory.CANCELLED, TransportCategory.BACKPRESSURE, TransportCategory.LIMIT)
    }
}
