package research.transport

import com.sun.management.OperatingSystemMXBean
import java.lang.management.ManagementFactory
import java.security.MessageDigest
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

private data class Load(
    val streams: Int, val size: Int, val operations: Int, val warmups: Int,
    val observe: Boolean = true, val paceMillis: Long = 0, val repeats: Int = 5,
)
private val loads = listOf(Load(1, 16384, 64, 24), Load(4, 1024, 64, 24))
private val scaling = listOf(
    Load(8, 4096, 192, 32, observe = false, repeats = 3),
    Load(32, 4096, 192, 32, observe = false, repeats = 3),
    Load(32, 4096, 192, 32, repeats = 3),
    Load(8, 1024, 1500, 32, paceMillis = 15, repeats = 2),
)
private const val SEED = 86141L

internal fun isRelayWorker(thread: Thread): Boolean =
    thread.name.startsWith("HEV ") || thread.name == "research-nio-relay"

private fun observedThreads(): Pair<Int, Int> {
    val threads = Thread.getAllStackTraces().keys
    return threads.count(::isRelayWorker) to threads.count { it.name == "research-test-worker" }
}

private fun runSample(label: String, factory: BridgeFactory, load: Load, round: Int, position: Int) {
    val samples = List(load.streams) { payload(load.size, SEED + it) }
    val hash = MessageDigest.getInstance("SHA-256").let { digest ->
        samples.forEach(digest::update)
        digest.digest().joinToString("") { "%02x".format(it.toInt() and 255) }
    }
    val start = CountDownLatch(1)
    val warmed = CountDownLatch(load.streams)
    val heap = ManagementFactory.getMemoryMXBean()
    val heapBefore = heap.heapMemoryUsage.used
    val threads = ManagementFactory.getThreadMXBean()
    val os = ManagementFactory.getOperatingSystemMXBean() as? OperatingSystemMXBean
    val totalThreadsBefore = threads.threadCount
    fun cpu(ids: List<Long>): List<Long>? = if (threads.isThreadCpuTimeSupported && threads.isThreadCpuTimeEnabled) {
        ids.map(threads::getThreadCpuTime).takeUnless { values -> values.any { it < 0 } }
    } else null
    var processCpuNanos: Long?
    var relayCpuNanos: Long?
    var closeNanos: Long
    var elapsedNanos: Long
    var workerNames: Pair<Int, Int>
    var activeHeap: Long
    var measurements: List<List<Long>>
    LabListener().use { fixture ->
        Sessions(factory(fixture.port, load.streams), load.streams, load.observe).use { sessions ->
            // Keep the pending accept queue independent of the number of active streams.
            val (handles, peers) = List(load.streams) { index ->
                sessions.open(index) to fixture.accept()
            }.unzip()
            Workers(2 * load.streams).use { executor ->
                // Connect and accept are serial; each peer gets a distinct, already-open flow.
                val servers = peers.mapIndexed { index, peer -> executor.start {
                    repeat(load.operations + load.warmups) {
                        val request = peer.readExact(load.size)
                        expectPayload(samples[index], request)
                        peer.getOutputStream().write(request)
                    }
                } }
                val clients = handles.mapIndexed { index, handle -> executor.start {
                    val expected = samples[index]
                    val actual = ByteArray(expected.size)
                    repeat(load.warmups) {
                        sessions.sendAll(handle, expected)
                        sessions.receive(handle, actual)
                        expectPayload(expected, actual)
                    }
                    warmed.countDown()
                    start.ready()
                    List(load.operations) {
                        val began = System.nanoTime()
                        sessions.sendAll(handle, expected)
                        sessions.receive(handle, actual)
                        val nanos = System.nanoTime() - began
                        expectPayload(expected, actual)
                        if (load.paceMillis > 0) Thread.sleep(load.paceMillis)
                        nanos
                    }
                } }
                try {
                    warmed.ready()
                    check(sessions.bridge.live() == load.streams)
                    workerNames = observedThreads()
                    activeHeap = heap.heapMemoryUsage.used
                    val relayIds = Thread.getAllStackTraces().keys.filter(::isRelayWorker).map { it.id }
                    check(relayIds.isNotEmpty())
                    val relayStart = cpu(relayIds)
                    val processStart = os?.processCpuTime?.takeIf { it >= 0 }
                    val began = System.nanoTime()
                    start.countDown()
                    val deadline = began + TimeUnit.SECONDS.toNanos(12) +
                        TimeUnit.MILLISECONDS.toNanos(load.paceMillis * load.operations * 2)
                    measurements = clients.map { it.get(remainingNanos(deadline), TimeUnit.NANOSECONDS) }
                    elapsedNanos = System.nanoTime() - began
                    processCpuNanos = processStart?.let { first -> (os.processCpuTime - first).takeIf { it >= 0 } }
                    relayCpuNanos = relayStart?.let { first -> cpu(relayIds)?.zip(first)?.sumOf { (end, initial) -> end - initial }?.takeIf { it >= 0 } }
                    servers.forEach { it.result() }
                } finally {
                    start.countDown()
                    val closing = System.nanoTime()
                    val deadline = threadDeadline()
                    val relayThreads = Thread.getAllStackTraces().keys.filter(::isRelayWorker)
                    sessions.close()
                    joinThreads(relayThreads, deadline)
                    closeNanos = System.nanoTime() - closing
                }
            }
            check(sessions.bridge.drained())
        }
    }
    val (relayThreadsAfter, fixtureThreadsAfter) = observedThreads()
    check(relayThreadsAfter == 0 && fixtureThreadsAfter == 0) {
        "named workers after close: relay=$relayThreadsAfter, fixture=$fixtureThreadsAfter"
    }
    val heapAfter = heap.heapMemoryUsage.used
    val totalThreadsAfter = ManagementFactory.getThreadMXBean().threadCount
    val byFlow = measurements.joinToString(",") { it.joinToString(",", "[", "]") }
    // These fields are produced only by successful, oracle-checked rounds.
    println("""SAMPLE	{"variant":"$label","round":$round,"position":$position,"seed":$SEED,"streams":${load.streams},"bytesPerOperation":${load.size},"warmupsPerStream":${load.warmups},"operationsPerStream":${load.operations},"inputSha256":"$hash","wallNanos":$elapsedNanos,"samplesNanos":[$byFlow],"relayWorkers":${workerNames.first},"fixtureWorkers":${workerNames.second},"threadsBefore":$totalThreadsBefore,"threadsAfter":$totalThreadsAfter,"heapBefore":$heapBefore,"heapActive":$activeHeap,"heapAfter":$heapAfter,"closeNanos":$closeNanos,"relayWorkersAfter":$relayThreadsAfter,"fixtureWorkersAfter":$fixtureThreadsAfter,"processCpuNanos":$processCpuNanos,"relayCpuNanos":$relayCpuNanos,"observations":${load.observe},"paceMillis":${load.paceMillis}}""")
}

private fun benchmark(profile: List<Load>) {
    for (modes in profile.groupBy { it.streams to it.size }.values) {
        repeat(modes.first().repeats) { round ->
            val order = factories.entries.toList().let { if (round % 2 == 0) it else it.asReversed() }
            val sameLoad = if (round % 2 == 0) modes else modes.asReversed()
            sameLoad.forEach { load ->
                order.forEachIndexed { position, (name, factory) ->
                    runSample(name, factory, load, round + 1, position + 1)
                }
            }
        }
    }
}

fun main(args: Array<String>) {
    when (args.firstOrNull()) {
        "check" -> runScenarios()
        "measure" -> benchmark(loads)
        "scale" -> benchmark(scaling)
        "active" -> activeMatrix(args[1].toInt(), args[2].toInt())
        "active-500" -> active500(args[1].toInt())
        "extended" -> extendedMatrix()
        "series", "timeline", "idle-scale" -> extendedSeries(args[1].toInt(), args[0])
        "capacity" -> capacityMatrix(args[1], args[2].toInt())
        else -> error("specify check, measure, scale, active, extended, series, timeline, idle-scale active-500 or capacity")
    }
}
