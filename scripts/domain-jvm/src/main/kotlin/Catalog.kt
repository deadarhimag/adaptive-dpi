import java.io.BufferedReader
import java.lang.management.ManagementFactory
import java.nio.file.Files
import java.nio.file.Path
import java.security.DigestInputStream
import java.security.MessageDigest
import java.util.HexFormat
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors

private const val SCHEMA = "domain-catalog-1"
private val categories = setOf("ads", "trackers", "analytics", "telemetry", "malware", "phishing")
private val protectedZones = setOf("example", "shared.example")
private val asciiLabel = Regex("[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
private val hex = HexFormat.of()

private enum class Scope {
    BRANCH, SUBDOMAINS, EXACT;

    fun covers(exact: Boolean): Boolean = when (this) {
        BRANCH -> true
        SUBDOMAINS -> !exact
        EXACT -> exact
    }
}

private data class Rule(
    val domain: String, val labels: List<String>, val scope: Scope, val action: String,
    val category: String?, val app: String?, val reliable: Boolean,
) {
    val level = when {
        action == "allow" -> if (app == null) 3 else 4
        category == null -> if (app == null) 1 else 2
        else -> 0
    }
}

private data class Query(val labels: List<String>?, val app: String?)
private data class Input(
    val seed: Long, val services: Int, val rules: List<Rule>, val queries: List<Query>, val oracle: String,
)
private data class Decision(val action: String, val reason: String, val domain: String = "") {
    fun line() = "$action\t$reason\t$domain"
}

private interface LookupIndex {
    val entries: Int
    fun matches(labels: List<String>): Sequence<Rule>
}

private class SuffixIndex(rules: List<Rule>) : LookupIndex {
    private val rulesByName = rules.groupBy(Rule::labels)
    override val entries = rulesByName.size

    override fun matches(labels: List<String>) = sequence {
        for (offset in labels.indices) {
            for (rule in rulesByName[labels.subList(offset, labels.size)].orEmpty()) {
                if (rule.scope.covers(exact = offset == 0)) yield(rule)
            }
        }
    }
}

private class ReverseTrie(rules: List<Rule>) : LookupIndex {
    private class Node {
        val children = HashMap<String, Node>()
        val rules = ArrayList<Rule>()
    }

    private val root = Node()
    override var entries = 1
        private set

    init {
        for (rule in rules) {
            var node = root
            for (label in rule.labels.asReversed()) {
                node = node.children.getOrPut(label) {
                    entries++
                    Node()
                }
            }
            node.rules.add(rule)
        }
    }

    override fun matches(labels: List<String>) = sequence {
        var node = root
        for (index in labels.indices.reversed()) {
            node = node.children[labels[index]] ?: break
            for (rule in node.rules) {
                if (rule.scope.covers(exact = index == 0)) yield(rule)
            }
        }
    }
}

private val priority = compareBy<Rule>(Rule::level, { it.labels.size }, { it.scope.ordinal })

private fun decide(index: LookupIndex, query: Query): Decision {
    val labels = query.labels ?: return Decision("allow", "unknown_or_ambiguous_name")
    var best: Rule? = null
    var ambiguous = false
    for (rule in index.matches(labels)) {
        if (rule.app != null && rule.app != query.app) continue
        val comparison = best?.let { priority.compare(rule, it) } ?: 1
        if (comparison > 0) {
            best = rule
            ambiguous = !rule.reliable
        } else if (comparison == 0 && (!rule.reliable || rule.category != best?.category)) {
            ambiguous = true
        }
    }
    val match = best ?: return Decision("allow", "no_rule")
    if (ambiguous) return Decision("allow", "ambiguous_classification", match.domain)
    return Decision(match.action, if (match.action == "allow") "user_exception" else "rule", match.domain)
}

private fun readFields(reader: BufferedReader, size: Int): List<String> {
    val fields = requireNotNull(reader.readLine()) { "Unexpected end of TSV" }.split('\t')
    require(fields.size == size) { "Invalid TSV record width" }
    return fields
}

private fun labels(domain: String): List<String> {
    val result = domain.split('.')
    require(domain.length <= 253 && result.last() == "example" && result.all(asciiLabel::matches)) {
        "Invalid canonical synthetic domain"
    }
    return result
}

private fun parseInput(reader: BufferedReader): Input {
    val header = readFields(reader, 6)
    require(header[0] == SCHEMA) { "Unsupported fixture schema" }
    val seed = header[1].toLong()
    val services = header[2].toInt()
    val ruleCount = header[3].toInt()
    val queryCount = header[4].toInt()
    val oracle = header[5]
    require(services in 1..800_000 && ruleCount in 1..1_000_000 && queryCount in 1..10_016)
    require(oracle in setOf("linear", "join", "indexed", "manual")) { "Unsupported Python oracle" }
    val rules = List(ruleCount) {
        val record = readFields(reader, 7)
        val (_, domain, scopeName, action, categoryName) = record
        val scope = Scope.valueOf(scopeName.uppercase())
        val category = categoryName.ifEmpty { null }
        val app = record[5].ifEmpty { null }
        val confidence = record[6]
        require(record[0] == "R" && (action == "allow" || action == "block") && (confidence == "0" || confidence == "1"))
        require(category == null || (category in categories && app == null))
        require(confidence == "1" || category != null)
        require(action != "allow" || (scope != Scope.SUBDOMAINS && category == null))
        require(action != "block" || domain !in protectedZones) { "Protected synthetic zone" }
        Rule(domain, labels(domain), scope, action, category, app, confidence == "1")
    }
    val queries = List(queryCount) {
        val record = readFields(reader, 4)
        require(record[0] == "Q")
        // The raw spelling remains in the fixture for normalization review.
        Query(record[2].takeIf(String::isNotEmpty)?.let(::labels), record[3].ifEmpty { null })
    }
    require(reader.readLine() == null) { "Unexpected trailing input records" }
    return Input(seed, services, rules, queries, oracle)
}

private fun digest() = MessageDigest.getInstance("SHA-256")

private fun <T> hashedRead(path: Path, read: (BufferedReader) -> T): Pair<T, String> {
    val hash = digest()
    val value = DigestInputStream(Files.newInputStream(path), hash).bufferedReader(Charsets.UTF_8).use(read)
    return value to hex.formatHex(hash.digest())
}

private data class Round(
    val number: Int, val buildNs: Long, val heapBeforeBytes: Long, val heapAfterBuildBytes: Long,
    val entries: Int, val times: LongArray, val decisionSha256: String,
) {
    fun json(): String {
        val sorted = times.sortedArray()
        val median = (sorted[(sorted.size - 1) / 2] + sorted[sorted.size / 2]) / 2.0
        val p95 = sorted[((sorted.size * 95 + 99) / 100) - 1]
        return """{"round":$number,"buildNs":$buildNs,"heapBeforeBytes":$heapBeforeBytes,"heapAfterBuildBytes":$heapAfterBuildBytes,"entries":$entries,"medianNs":$median,"p95Ns":$p95,"decisionSha256":"$decisionSha256","lookupNs":[${times.joinToString(",")}]}"""
    }
}

private fun heapUsage(): Long = ManagementFactory.getMemoryMXBean().heapMemoryUsage.used

private fun measure(
    number: Int, factory: (List<Rule>) -> LookupIndex, input: Input, expected: List<String>,
    expectedHash: String, warmups: Int,
): Round {
    val before = heapUsage()
    val buildStart = System.nanoTime()
    val index = factory(input.rules)
    val buildNs = System.nanoTime() - buildStart
    val after = heapUsage()
    repeat(warmups) {
        input.queries.forEachIndexed { position, query ->
            require(decide(index, query).line() == expected[position]) { "Different Python answer at query $position" }
        }
    }
    val hash = digest()
    val times = LongArray(expected.size)
    input.queries.forEachIndexed { position, query ->
        val start = System.nanoTime()
        val actual = decide(index, query)
        times[position] = System.nanoTime() - start
        val line = actual.line()
        require(line == expected[position]) { "Different Python answer at query $position" }
        hash.update("$line\n".toByteArray(Charsets.UTF_8))
    }
    val actualHash = hex.formatHex(hash.digest())
    require(actualHash == expectedHash) { "Noncanonical Python answer TSV" }
    return Round(number, buildNs, before, after, index.entries, times, actualHash)
}

private fun jsonString(value: String): String = buildString {
    append('"')
    for (char in value) {
        when (char) {
            '\\', '"' -> {
                append('\\')
                append(char)
            }
            in '\u0000'..'\u001f' -> append("\\u%04x".format(char.code))
            else -> append(char)
        }
    }
    append('"')
}

private fun concurrentMeasure(
    factory: (List<Rule>) -> LookupIndex, input: Input, expected: List<String>, readers: Int,
): String {
    val index = factory(input.rules)
    input.queries.forEachIndexed { position, query ->
        require(decide(index, query).line() == expected[position]) { "Different warmup answer at query $position" }
    }
    val executor = Executors.newFixedThreadPool(readers)
    val ready = CountDownLatch(readers)
    val start = CountDownLatch(1)
    val times = LongArray(expected.size)
    try {
        val tasks = (0 until readers).map { worker ->
            executor.submit {
                ready.countDown()
                start.await()
                for (position in worker until expected.size step readers) {
                    val tick = System.nanoTime()
                    val actual = decide(index, input.queries[position])
                    times[position] = System.nanoTime() - tick
                    require(actual.line() == expected[position]) { "Different parallel answer at query $position" }
                }
            }
        }
        ready.await()
        val tick = System.nanoTime()
        start.countDown()
        tasks.forEach { it.get() }
        val elapsed = System.nanoTime() - tick
        val sorted = times.sortedArray()
        val p95 = sorted[((sorted.size * 95 + 99) / 100) - 1]
        return """{"readers":$readers,"verifiedQueries":${expected.size},"elapsedNs":$elapsed,"p95Ns":$p95,"lookupNs":[${times.joinToString(",")}]}"""
    } finally {
        executor.shutdownNow()
    }
}

fun main(args: Array<String>) {
    require(args.size in 2..6) { "Usage: domain-catalog-research input.tsv expected.tsv [rounds] [warmups] [readers] [firstIndex]" }
    val rounds = args.getOrNull(2)?.toInt() ?: 4
    val warmups = args.getOrNull(3)?.toInt() ?: 3
    val readers = args.getOrNull(4)?.toInt() ?: 1
    val firstIndex = args.getOrNull(5) ?: "suffixIndex"
    require(rounds in 1..10 && warmups in 0..15 && readers in 1..16) { "Invalid rounds, warmup or reader budget" }
    require(firstIndex in setOf("suffixIndex", "reverseTrie")) { "Invalid initial index" }
    val inputPath = Path.of(args[0])
    val expectedPath = Path.of(args[1])
    require(Files.size(inputPath) <= 128L * 1024 * 1024 && Files.size(expectedPath) <= 4L * 1024 * 1024)
    val inputStart = System.nanoTime()
    val (input, inputHash) = hashedRead(inputPath, ::parseInput)
    val inputLoadNs = System.nanoTime() - inputStart
    val expectedStart = System.nanoTime()
    val (expected, expectedHash) = hashedRead(expectedPath) { reader ->
        val rows = List(input.queries.size) { readFields(reader, 3).joinToString("\t") }
        require(reader.readLine() == null) { "Unexpected trailing Python answers" }
        rows
    }
    val expectedLoadNs = System.nanoTime() - expectedStart
    val available = listOf<Pair<String, (List<Rule>) -> LookupIndex>>(
        "suffixIndex" to ::SuffixIndex,
        "reverseTrie" to ::ReverseTrie,
    )
    val variants = if (firstIndex == "suffixIndex") available else available.asReversed()
    val results = variants.associate { (name, _) -> name to mutableListOf<Round>() }
    repeat(rounds) { round ->
        for (offset in variants.indices) {
            val (name, factory) = variants[(round + offset) % variants.size]
            results.getValue(name).add(measure(round + 1, factory, input, expected, expectedHash, warmups))
        }
    }
    val runtime = ManagementFactory.getRuntimeMXBean()
    val vmArguments = runtime.inputArguments.joinToString(separator = ",", transform = ::jsonString)
    val measurements = results.entries.joinToString(separator = ",\n") { (index, samples) ->
        "\"$index\":[${samples.joinToString(separator = ",", transform = Round::json)}]"
    }
    val parallel = if (readers == 1) "" else variants.joinToString(",") { (name, factory) ->
        "\"$name\":${concurrentMeasure(factory, input, expected, readers)}"
    }
    println(
        """
        {
          "schema":"$SCHEMA",
          "seed":${input.seed},"services":${input.services},"rules":${input.rules.size},"queries":${input.queries.size},
          "inputBytes":${Files.size(inputPath)},"inputSha256":"$inputHash","decisionSha256":"$expectedHash",
          "oracle":"${input.oracle}","normalization":"canonical ASCII supplied by Python",
          "inputLoadNs":$inputLoadNs,"expectedLoadNs":$expectedLoadNs,"firstIndex":"$firstIndex",
          "runtime":{"javaVersion":${jsonString(runtime.vmVersion)},"javaVendor":${jsonString(runtime.vmVendor)},
            "os":${jsonString(System.getProperty("os.name") + " " + System.getProperty("os.version"))},
            "processors":${Runtime.getRuntime().availableProcessors()},"maxHeapBytes":${Runtime.getRuntime().maxMemory()},
            "jvmArguments":[$vmArguments]},
          "warmupsPerRound":$warmups,"rounds":$rounds,"parallelReads":{$parallel},
          "measurements":{$measurements}
        }
        """.trimIndent(),
    )
}
