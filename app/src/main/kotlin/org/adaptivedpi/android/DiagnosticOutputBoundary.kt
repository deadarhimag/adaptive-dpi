package org.adaptivedpi.android

/** Упорядочивает допуск записи SAF и смену поколения журналов. */
internal class DiagnosticOutputBoundary {
    private val admission = Any()
    private var inFlight = 0
    @Volatile var epoch = 0L
        private set

    // Возвращает, остались ли записи с неподтверждённым исходом на границе очистки.
    fun revoke(): Boolean = synchronized(admission) {
        epoch++
        inFlight != 0
    }

    fun write(expected: Long, output: () -> Unit): Boolean {
        synchronized(admission) {
            if (epoch != expected) return false
            inFlight++
        }
        try {
            output()
            return true
        } finally {
            synchronized(admission) { inFlight-- }
        }
    }
}
