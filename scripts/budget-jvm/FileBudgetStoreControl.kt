package research.budget

import java.io.IOException
import java.nio.file.Files
import java.nio.file.Path
import java.time.OffsetDateTime
import org.adaptivedpi.research.p07.LoadResult

private const val LIMIT = 2_048
private const val NOW = 1_767_225_600_000L
private const val ELAPSED = 10L
private val savedAt = OffsetDateTime.parse("2026-01-01T00:00:30+00:00")
private val charges = listOf(
    SavedCharge("key:Z7", NOW - 2_000, 13),
    SavedCharge("network:K4", NOW - 2_000, 13),
    SavedCharge("key:Z7", NOW - 2_000, 13),
    SavedCharge("network:K4", NOW - 1_000, 0),
)

private const val snapshot = """{"schema":1,"savedAt":"2026-01-01T00:00:30Z","entries":[{"scope":"key:Z7","at":1767225598000,"bytes":13},{"scope":"network:K4","at":1767225598000,"bytes":13},{"scope":"key:Z7","at":1767225598000,"bytes":13},{"scope":"network:K4","at":1767225599000,"bytes":0}]}"""

fun main(args: Array<String>) {
    val directory = Path.of(args[1])
    val file = directory.resolve("budgets.json")
    val store = FileBudgetStore(directory, LIMIT)
    when (args[0]) {
        "write" -> {
            check(store.restore(NOW, ELAPSED) == LoadResult.Empty)
            val expiresBeforeSave = SavedCharge("key:H3", NOW - BUDGET_WINDOW_MS + 5, 23)
            val window = BudgetWindow.restore(listOf(expiresBeforeSave) + charges, NOW, ELAPSED)
            store.save(window, ELAPSED + 6, savedAt)
            check(Files.readString(file) == snapshot) { "P12-01: wire или состав окна при записи" }
            println("P12-01 PASS wire, write")
        }
        "restart" -> {
            val restored = store.restore(NOW + 30_000, 0)
            check(restored is LoadResult.Loaded) { "P12-02: снимок не восстановлен" }
            val entries = restored.snapshot.activeAt(0)
            check(entries == charges) { "P12-02: расход или порядок потерян" }
            check(entries.filter { it.scope == "key:Z7" }.sumOf { it.bytes } == 26L)
            check(entries.filter { it.scope == "network:K4" }.sumOf { it.bytes } == 13L)
            println("P12-02 PASS restart, key=26 network=13")
        }
        "failed-save" -> {
            val oldBytes = Files.readAllBytes(file)
            val replacement = BudgetWindow.restore(listOf(SavedCharge("key:Q8", NOW, 31)), NOW, ELAPSED)
            // Занимаем временное имя каталогом, чтобы отказ произошёл до публикации.
            val temporary = Files.createDirectory(directory.resolve("budgets.json.tmp"))
            val failure = runCatching { store.save(replacement, ELAPSED, savedAt) }.exceptionOrNull()
            check(failure is IOException) { "P12-03: запись с занятым временным именем должна завершиться ошибкой" }
            check(Files.readAllBytes(file).contentEquals(oldBytes)) { "P12-03: прежний снимок изменился" }
            check(!Files.exists(temporary))
            println("P12-03 PASS refused write, old bytes retained")
        }
        "reject" -> verifyReader(directory)
        else -> error("Неизвестный сценарий")
    }
}

private fun verifyReader(directory: Path) {
    val file = directory.resolve("budgets.json")
    val store = FileBudgetStore(directory, LIMIT)
    Files.writeString(
        file,
        """{"entries":[{"bytes":7,"at":1767225600000,"scope":"network:F6"}],"savedAt":"2026-01-01T01:00:00+01:00","schema":1}""",
    )
    val valid = store.restore(NOW, ELAPSED)
    check(valid is LoadResult.Loaded && valid.snapshot.activeAt(ELAPSED) == listOf(SavedCharge("network:F6", NOW, 7)))
    Files.writeString(file, """{"schema":1,"savedAt":"2026-01-01T00:00:00Z","entries":[]}""")
    val empty = store.restore(NOW, ELAPSED)
    check(empty is LoadResult.Loaded && empty.snapshot.activeAt(ELAPSED).isEmpty())

    val corrupt = mapOf(
        "future-schema" to snapshot.replaceFirst("\"schema\":1", "\"schema\":2"),
        "string-schema" to snapshot.replaceFirst("\"schema\":1", "\"schema\":\"1\""),
        "fraction-schema" to snapshot.replaceFirst("\"schema\":1", "\"schema\":1.0"),
        "missing-schema" to snapshot.replaceFirst("\"schema\":1,", ""),
        "duplicate-schema" to snapshot.replaceFirst("\"schema\":1", """"schema":1,"\u0073chema":1"""),
        "missing-saved-at" to snapshot.replaceFirst("\"savedAt\":\"2026-01-01T00:00:30Z\",", ""),
        "invalid-saved-at" to snapshot.replaceFirst("2026-01-01T00:00:30Z", "2026-01-01T00:00:30"),
        "wrong-entry-shape" to snapshot.replaceFirst("\"entries\":[", "\"entries\":{"),
        "missing-bytes" to snapshot.replaceFirst(",\"bytes\":13", ""),
        "wrong-scope-type" to snapshot.replaceFirst("\"key:Z7\"", "7"),
        "wrong-scope-prefix" to snapshot.replaceFirst("key:Z7", "other:Z7"),
        "empty-scope" to snapshot.replaceFirst("key:Z7", "key:"),
        "escaped-surrogate" to snapshot.replaceFirst("key:Z7", """key:\uD800"""),
        "duplicate-bytes" to snapshot.replaceFirst("\"bytes\":13", "\"bytes\":0,\"bytes\":13"),
        "negative-bytes" to snapshot.replace("\"bytes\":0", "\"bytes\":-1"),
        "string-at" to snapshot.replace("\"at\":1767225599000", "\"at\":\"2026-01-01T00:00:00Z\""),
        "fraction-at" to snapshot.replace("\"at\":1767225599000", "\"at\":1767225599000.5"),
        "object-at" to snapshot.replace("\"at\":1767225599000", "\"at\":{}"),
        "overflow-bytes" to snapshot.replace("\"bytes\":0", "\"bytes\":9223372036854775808"),
        "exponent-bytes" to snapshot.replace("\"bytes\":0", "\"bytes\":0e0"),
        "invalid-integer" to snapshot.replace("\"bytes\":0", "\"bytes\":00"),
        "unknown-field" to snapshot.replace("\"bytes\":0", "\"bytes\":0,\"extra\":0"),
        "truncated" to snapshot.dropLast(1),
        "trailing-content" to "$snapshot{}",
        "zero-length" to "",
    )
    for ((label, invalid) in corrupt) {
        Files.writeString(file, invalid)
        check(store.restore(NOW, ELAPSED) == LoadResult.Corrupt) { "P12-04: $label" }
        check(Files.readString(file) == invalid) { "P12-04: отказ чтения изменил файл $label" }
    }
    Files.write(file, byteArrayOf(0xC3.toByte(), 0x28))
    check(store.restore(NOW, ELAPSED) == LoadResult.Corrupt) { "P12-04: invalid-utf8" }
    println("P12-04 PASS alternate order, empty entries, defects=" + (corrupt.size + 1))

    Files.writeString(file, snapshot)
    val limited = FileBudgetStore(directory, snapshot.length - 1)
    check(limited.restore(NOW, ELAPSED) == LoadResult.TooLarge)
    val window = BudgetWindow.restore(charges, NOW, ELAPSED)
    val failure = runCatching { limited.save(window, ELAPSED, savedAt) }.exceptionOrNull()
    check(failure is IllegalArgumentException && Files.readString(file) == snapshot)
    check(FileBudgetStore(directory, snapshot.length).restore(NOW, ELAPSED) is LoadResult.Loaded)
    println("P12-05 PASS size rejected on read and write, exact limit accepted")
}
