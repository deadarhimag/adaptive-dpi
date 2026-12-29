package research.budget

internal const val BUDGET_WINDOW_MS = 60 * 60 * 1_000L

internal data class SavedCharge(val scope: String, val atEpochMs: Long, val bytes: Long)

internal class BudgetWindow private constructor(
    private val restoredAtElapsedMs: Long,
    private val charges: List<RestoredCharge>,
) {
    private data class RestoredCharge(val saved: SavedCharge, val remainingAtRestoreMs: Long)

    fun activeAt(elapsedMs: Long): List<SavedCharge> {
        require(elapsedMs >= restoredAtElapsedMs)
        val sinceRestoreMs = elapsedMs - restoredAtElapsedMs
        return charges.mapNotNull { charge ->
            charge.saved.takeIf { sinceRestoreMs < charge.remainingAtRestoreMs }
        }
    }

    companion object {
        fun restore(
            saved: List<SavedCharge>,
            nowEpochMs: Long,
            elapsedMs: Long,
        ): BudgetWindow {
            require(elapsedMs >= 0)
            val charges = saved.mapNotNull { charge ->
                // Метка из будущего получает полное окно от момента восстановления.
                val ageMs = if (charge.atEpochMs > nowEpochMs) 0L else nowEpochMs - charge.atEpochMs
                // Отрицательная разность для at <= now означает переполнение: запись слишком старая.
                if (ageMs in 0 until BUDGET_WINDOW_MS) {
                    RestoredCharge(charge, BUDGET_WINDOW_MS - ageMs)
                } else {
                    null
                }
            }
            return BudgetWindow(elapsedMs, charges)
        }
    }
}
