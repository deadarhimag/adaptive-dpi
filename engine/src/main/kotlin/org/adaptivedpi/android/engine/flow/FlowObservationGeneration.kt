package org.adaptivedpi.android.engine.flow

import java.util.concurrent.atomic.AtomicInteger

/** Упорядочивает замер числа активных соединений со сменой поколения журнала. */
class FlowObservationGeneration {
    @Volatile var current = 0L
        private set

    @Synchronized
    fun advance() {
        current++
    }

    @Synchronized
    internal fun incrementActive(counter: AtomicInteger): ActiveFlowMeasurement =
        ActiveFlowMeasurement(counter.incrementAndGet(), current)
}

internal data class ActiveFlowMeasurement(val count: Int, val epoch: Long)
