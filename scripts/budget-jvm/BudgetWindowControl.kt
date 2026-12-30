package research.budget

private const val HOUR = 3_600_000L
private const val WALL = 90_000_000L
private const val ELAPSED = 17_000L

private fun charge(at: Long, bytes: Long) = SavedCharge("key:fixture", at, bytes)

fun main() {
    val future = charge(WALL + 2 * HOUR, 71)
    val rolledBack = BudgetWindow.restore(listOf(future), WALL, ELAPSED)
    check(rolledBack.activeAt(ELAPSED) == listOf(future)) { "P10-ROLLBACK: future charge lost" }
    check(rolledBack.activeAt(ELAPSED + HOUR - 1) == listOf(future))
    check(rolledBack.activeAt(ELAPSED + HOUR).isEmpty()) { "P10-BOUNDARY: expired charge retained" }
    println("PASS P10-ROLLBACK and P10-BOUNDARY")

    val tooOld = charge(WALL - HOUR - 1, 21)
    val exactlyOld = charge(WALL - HOUR, 34)
    val justInside = charge(WALL - HOUR + 1, 89)
    val current = SavedCharge("network:fixture", WALL, 144)
    val saved = mutableListOf(tooOld, current, exactlyOld, justInside, tooOld, current)
    val window = BudgetWindow.restore(saved, WALL, ELAPSED)
    saved.clear()
    check(window.activeAt(ELAPSED) == listOf(current, justInside, current))
    check(window.activeAt(ELAPSED + 1) == listOf(current, current))
    check(window.activeAt(ELAPSED + HOUR + 1).isEmpty())
    println("PASS P10-FILTER: unordered, duplicate, scope and bytes")

    val persisted = charge(WALL, 233)
    val initial = BudgetWindow.restore(listOf(persisted), WALL, ELAPSED)
    val wallForward = WALL + HOUR
    val advancedInSession = initial.activeAt(ELAPSED + 1)
    check(advancedInSession == listOf(persisted))
    check(BudgetWindow.restore(advancedInSession, wallForward, 2).activeAt(2).isEmpty())
    val restarted = BudgetWindow.restore(advancedInSession, WALL + HOUR - 2, 2)
    check(restarted.activeAt(3) == listOf(persisted))
    check(restarted.activeAt(4).isEmpty())
    println("PASS P10-RESTART: monotonic session, forward jump, partial remaining")

    val ancient = charge(Long.MIN_VALUE, 377)
    val nearMaximum = charge(Long.MAX_VALUE - 1, 610)
    val extremes = BudgetWindow.restore(listOf(ancient, nearMaximum), Long.MAX_VALUE, Long.MAX_VALUE - 1)
    check(extremes.activeAt(Long.MAX_VALUE) == listOf(nearMaximum))
    check(BudgetWindow.restore(emptyList(), WALL, ELAPSED).activeAt(ELAPSED).isEmpty())
    check(runCatching { initial.activeAt(ELAPSED - 1) }.exceptionOrNull() is IllegalArgumentException)
    check(runCatching { BudgetWindow.restore(emptyList(), WALL, -1) }.exceptionOrNull() is IllegalArgumentException)
    println("PASS P10-RANGE: overflow, empty input and clock preconditions")
}
