package research.transport

import com.sun.management.OperatingSystemMXBean
import java.io.DataInputStream
import java.io.InputStream
import java.lang.management.ManagementFactory
import java.nio.ByteBuffer
import java.security.MessageDigest
import java.time.Instant
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong
import kotlin.concurrent.thread

private const val FRAME_SEED = 14073
private const val LANES = 8
private const val MAX_ACTIVE_PAYLOAD = 2_048_000

internal fun operationBytes(slot: Int, operation: Int, direction: Int, size: Int): ByteArray {
    require(slot >= 0 && operation >= 0 && direction in 0..1 && size in 16..4096)
    val frame = ByteArray(size)
    ByteBuffer.wrap(frame).putInt(slot).putInt(operation).putInt(direction).putInt(size)
    for (index in 16 until size) {
        frame[index] = (FRAME_SEED + slot * 17 + operation * 29 + direction * 53 +
            index * 7 + ((index xor operation) ushr 2)).toByte()
    }
    return frame
}

internal fun requireOperation(input: InputStream, expected: ByteArray) {
    expectPayload(expected, ByteArray(expected.size).also(DataInputStream(input)::readFully))
}

private data class Profile(
    val id: String, val connections: Int, val active: Int, val size: Int, val waves: Int,
    val observation: Boolean = false, val paceMs: Long = 0,
) {
    init { require(active in 1..connections && connections <= 500 && active * size <= MAX_ACTIVE_PAYLOAD) }

    val variable get() = id == "tcp32-variable" || id == "tcp32-timeline" || id == "tcp128-idle-scale"
    fun activeAt(ordinal: Int): Int = if (variable && (ordinal / 20) % 2 == 0) 8 else active
}

private val extendedProfile = Profile("tcp32-variable", 32, 32, 256, 240, paceMs = 260)
private val timelineProfile = Profile("tcp32-timeline", 32, 32, 256, 360, paceMs = 310)
private val idleScaleProfile = Profile("tcp128-idle-scale", 128, 32, 1024, 40, paceMs = 125)

private fun utcNanos(): Long = Instant.now().let { it.epochSecond * 1_000_000_000 + it.nano }

private class DirectFixture(private val port: Int) : RelayBridge {
    private val sockets = mutableListOf<java.net.Socket>()
    override fun connect() = frontSocket(port).also { sockets.add(it) }
    override fun live() = sockets.count { !it.isClosed }
    override fun drained() = live() == 0
    override fun refusals() = RelayRefusals(0, 0)
    override fun close() = sockets.forEach { it.close() }
}

private val profiles = listOf(
    Profile("tcp32-mixed", 32, 8, 256, 20),
    Profile("tcp32-full", 32, 32, 4096, 16),
    Profile("tcp128-mixed", 128, 32, 1024, 24),
    Profile("tcp128-full", 128, 128, 1024, 16),
    Profile("tcp500-mixed", 500, 125, 256, 16),
    Profile("tcp500-full", 500, 500, 1024, 12),
    Profile("tcp128-paced", 128, 32, 1024, 120, paceMs = 125),
    Profile("tcp128-observed", 128, 32, 1024, 24, observation = true),
)

private data class Exchange(val slot: Int, val request: ByteArray, val response: ByteArray)

private class Consumer(private val queue: EvidenceQueue) : AutoCloseable {
    private val stopped = AtomicBoolean()
    val consumed = AtomicLong()
    private val worker = thread(isDaemon = true, name = "research-observation-consumer") {
        while (!stopped.get()) {
            if (!queue.consume { consumed.incrementAndGet() }) Thread.sleep(1)
        }
        while (queue.consume { consumed.incrementAndGet() }) Unit
    }

    override fun close() {
        stopped.set(true)
        joinThreads(listOf(worker), threadDeadline())
    }
}

private fun digestHex(digest: MessageDigest) =
    digest.digest().joinToString("") { "%02x".format(it.toInt() and 255) }

private fun relayThreads() = Thread.getAllStackTraces().keys.filter(::isRelayWorker)

private fun runActive(profile: Profile, variant: String, round: Int, idleCheck: Boolean = false) {
    val direct = variant == "direct"
    val factory: (Int, Int) -> RelayBridge = if (direct) { port, _ -> DirectFixture(port) }
        else factories.getValue(variant)
    val checks = MessageDigest.getInstance("SHA-256")
    val samples = mutableListOf<Long>()
    val waveSizes = mutableListOf<Int>()
    val timer = ManagementFactory.getThreadMXBean()
    val host = ManagementFactory.getOperatingSystemMXBean() as? OperatingSystemMXBean
    val heap = ManagementFactory.getMemoryMXBean()
    val processHeapBefore = heap.heapMemoryUsage.used
    var processHeapActive: Long
    var wallNanos: Long
    var closeNanos: Long
    var processCpu: Long?
    var relayCpu: Long?
    var activeWorkers: List<Long>
    var processCpuStart: Long?
    var processCpuEnd: Long?
    var relayCpuStart: Long?
    var relayCpuEnd: Long?
    var refusals: RelayRefusals
    var queueAccepted = 0L
    var queueDropped = 0L
    var consumed = 0L
    var idleProof = ""
    var timelineProof = ""
    val scaledIdle = profile == idleScaleProfile
    val timed = profile == timelineProfile || scaledIdle
    val compiler = if (timed) ManagementFactory.getCompilationMXBean() else null
    val collectors = if (idleCheck) ManagementFactory.getGarbageCollectorMXBeans() else emptyList()
    fun totalCounter(read: (java.lang.management.GarbageCollectorMXBean) -> Long): Long? =
        collectors.map(read).takeIf { it.isNotEmpty() && it.all { count -> count >= 0 } }?.sum()
    fun collections() = totalCounter { it.collectionCount }
    fun jvmCounters() = listOf(collections(), totalCounter { it.collectionTime },
        compiler?.takeIf { it.isCompilationTimeMonitoringSupported }?.totalCompilationTime?.takeIf { it >= 0 })

    fun retentionPoint(): List<Long?> {
        val gcBefore = collections()
        val usedBefore = heap.heapMemoryUsage.used
        System.gc()
        val gcAfter = collections()
        return listOf(usedBefore, heap.heapMemoryUsage.used, gcBefore, gcAfter)
    }

    val baseline = if (scaledIdle) retentionPoint() else null
    val heapWindow = if (scaledIdle) HeapWindow() else null
    val openStart = heapWindow?.mark()
    var openNanos = 0L
    var idleUtcStart = 0L
    var idleUtcEnd = 0L
    val opening = if (scaledIdle) System.nanoTime() else 0L
    LabListener().use { fixture ->
        Sessions(factory(fixture.port, profile.connections), profile.connections, profile.observation).use { sessions ->
            val (clients, servers) = List(profile.connections) { index ->
                sessions.open(index) to fixture.accept()
            }.unzip()
            settle(sessions.bridge, profile.connections)
            if (scaledIdle) openNanos = System.nanoTime() - opening
            check(runCatching { sessions.open(profile.connections) }.exceptionOrNull() is Capacity)
            val consumer = if (profile.observation) Consumer(sessions.evidence) else null
            try {
                Workers(2 * LANES).use { workers ->
                    fun wave(ordinal: Int, record: Boolean) {
                        val stride = if (profile.variable) 8 else profile.active
                        val first = (ordinal * stride) % profile.connections
                        val exchanges = List(profile.activeAt(ordinal)) { index ->
                            val slot = (first + index) % profile.connections
                            Exchange(slot, operationBytes(slot, ordinal, 0, profile.size),
                                operationBytes(slot, ordinal, 1, profile.size))
                        }
                        val lanes = exchanges.groupBy { it.slot % LANES }
                        val sent = CountDownLatch(lanes.size)
                        val started = CountDownLatch(1)
                        val verified = CountDownLatch(lanes.size)
                        val relay = lanes.values.map { group -> workers.start {
                            sent.ready()
                            group.forEach { event ->
                                requireOperation(servers[event.slot].getInputStream(), event.request)
                            }
                            verified.countDown()
                            verified.ready()
                            group.forEach { event -> servers[event.slot].getOutputStream().write(event.response) }
                        } }
                        val writers = lanes.values.map { group -> workers.start {
                            started.ready()
                            val began = group.map { event ->
                                val now = System.nanoTime()
                                sessions.sendAll(clients[event.slot], event.request)
                                now
                            }
                            sent.countDown()
                            group.mapIndexed { index, event ->
                                val bytes = ByteArray(profile.size)
                                sessions.receive(clients[event.slot], bytes)
                                val elapsed = System.nanoTime() - began[index]
                                expectPayload(event.response, bytes)
                                elapsed
                            }
                        } }
                        started.countDown()
                        val measured = writers.flatMap { it.result() }
                        relay.forEach { it.result() }
                        if (record) {
                            exchanges.forEach { checks.update(it.request); checks.update(it.response) }
                            waveSizes += measured.size
                            samples += measured
                        }
                    }
                    repeat(4) { wave(it, false) }
                    val threads = relayThreads()
                    activeWorkers = threads.map { it.id }.sorted()
                    check(activeWorkers.isEmpty() == direct)
                    fun relayTime(): Long? = if (timer.isThreadCpuTimeSupported && timer.isThreadCpuTimeEnabled) {
                        threads.map { timer.getThreadCpuTime(it.id) }.takeUnless { times -> times.any { it < 0 } }?.sum()
                    } else null
                    var idleWall: Long? = null
                    var idleProcess: Long? = null
                    var idleRelay: Long? = null
                    var idleHeap: Long? = null
                    val idleGc = collections()
                    if (idleCheck) {
                        idleProcess = host?.processCpuTime?.takeIf { it >= 0 }
                        idleRelay = relayTime()
                        idleHeap = heap.heapMemoryUsage.used
                        if (scaledIdle) idleUtcStart = utcNanos()
                        val idleStart = System.nanoTime()
                        Thread.sleep(if (scaledIdle) 45_000 else 5_000)
                        idleWall = System.nanoTime() - idleStart
                        if (scaledIdle) idleUtcEnd = utcNanos()
                    }
                    processCpuStart = host?.processCpuTime?.takeIf { it >= 0 }
                    relayCpuStart = relayTime()
                    processHeapActive = heap.heapMemoryUsage.used
                    val activeGc = collections()
                    val marks = if (timed) ArrayList<List<Long?>>(profile.waves) else null
                    val beforeCounters = if (timed) jvmCounters() else null
                    val utcStart = if (timed) utcNanos() else 0
                    val began = System.nanoTime()
                    repeat(profile.waves) {
                        val waveStart = if (timed) System.nanoTime() - began else 0
                        wave(it + 4, true)
                        if (marks != null) {
                            val waveEnd = System.nanoTime() - began
                            marks.add(listOf(waveStart, waveEnd) + jvmCounters())
                        }
                        if (profile.paceMs > 0 && it + 1 < profile.waves) Thread.sleep(profile.paceMs)
                    }
                    wallNanos = System.nanoTime() - began
                    val utcEnd = if (timed) utcNanos() else 0
                    processCpuEnd = host?.processCpuTime?.takeIf { it >= 0 }
                    relayCpuEnd = relayTime()
                    processCpu = processCpuStart?.let { start -> processCpuEnd?.minus(start)?.takeIf { it >= 0 } }
                    relayCpu = relayCpuStart?.let { start -> relayCpuEnd?.minus(start)?.takeIf { it >= 0 } }
                    if (idleCheck) {
                        val finalGc = collections()
                        val finalHeap = heap.heapMemoryUsage.used
                        if (marks != null) {
                            timelineProof = ""","timeline":{"utcStart":$utcStart,"utcEnd":$utcEnd,"before":$beforeCounters,"waves":$marks}"""
                        }
                        idleProof = ""","idle":{"wallNanos":$idleWall,"processCpuStart":$idleProcess,"relayCpuStart":$idleRelay,"heapAndGc":[$idleHeap,$processHeapActive,$finalHeap,$idleGc,$activeGc,$finalGc]}"""
                    }
                }
            } finally {
                consumer?.close()
            }
            if (consumer != null) {
                consumed = consumer.consumed.get()
                queueAccepted = sessions.evidence.accepted
                queueDropped = sessions.evidence.dropped
                check(consumed == queueAccepted && queueAccepted > 0)
            }
            check(sessions.cancel(clients[0]) && servers[0].getInputStream().read() == -1)
            val tail = operationBytes(1, profile.waves + 4, 0, profile.size)
            sessions.sendAll(clients[1], tail)
            requireOperation(servers[1].getInputStream(), tail)
            for (slot in 1 until profile.connections) {
                sessions.halfClose(clients[slot])
                check(servers[slot].getInputStream().read() == -1)
                servers[slot].shutdownOutput()
                check(sessions.read(clients[slot], ByteArray(1)) == -1)
            }
            val threads = relayThreads()
            val closing = System.nanoTime()
            val deadline = threadDeadline()
            sessions.close()
            joinThreads(threads, deadline)
            check(sessions.bridge.drained())
            closeNanos = System.nanoTime() - closing
            refusals = sessions.bridge.refusals()
            check(refusals == RelayRefusals(0, 0))
        }
    }
    val cleanupEnd = heapWindow?.mark()
    val afterWorkers = relayThreads().map { it.id }.sorted()
    check(afterWorkers.isEmpty())
    val after = afterWorkers.size
    val namedWorkers = activeWorkers.size
    val heapAfter = heap.heapMemoryUsage.used
    val idleScaleProof = if (scaledIdle) {
        val witness = checkNotNull(heapWindow).finish(checkNotNull(openStart), checkNotNull(cleanupEnd))
        val afterGc = retentionPoint()
        ""","idleScale":{"openNanos":$openNanos,"baseline":$baseline,"afterClose":$afterGc,"heapWindow":$witness,"idleUtcStart":$idleUtcStart,"idleUtcEnd":$idleUtcEnd}"""
    } else ""
    println("""ACTIVE_RESOURCES	{"profile":"${profile.id}","variant":"$variant","round":$round,"activeWorkers":$activeWorkers,"afterWorkers":$afterWorkers,"fixtureLanes":$LANES,"processCpuStart":$processCpuStart,"processCpuEnd":$processCpuEnd,"relayCpuStart":$relayCpuStart,"relayCpuEnd":$relayCpuEnd,"heapUsed":[$processHeapBefore,$processHeapActive,$heapAfter],"intervals":[$wallNanos,$closeNanos]$idleProof$timelineProof$idleScaleProof}""")
    println("""ACTIVE	{"profile":"${profile.id}","variant":"$variant","round":$round,"connections":${profile.connections},"active":${profile.active},"size":${profile.size},"waves":${profile.waves},"paceMs":${profile.paceMs},"observation":${profile.observation},"seed":$FRAME_SEED,"warmupWaves":4,"fixtureWorkers":${2 * LANES},"waveSizes":$waveSizes,"samplesNanos":$samples,"sha256":"${digestHex(checks)}","wallNanos":$wallNanos,"processCpuNanos":$processCpu,"relayCpuNanos":$relayCpu,"heapBefore":$processHeapBefore,"heapActive":$processHeapActive,"heapAfter":$heapAfter,"relayWorkers":$namedWorkers,"relayWorkersAfter":$after,"closeNanos":$closeNanos,"cancelled":true,"sessionRefusals":${refusals.sessions},"workerRefusals":${refusals.workers},"observerAccepted":$queueAccepted,"observerDropped":$queueDropped,"observerConsumed":$consumed}""")
}

internal fun extendedMatrix() {
    listOf("direct", "blocking-control", "nio-candidate").forEach { runActive(extendedProfile, it, 1) }
}

internal fun extendedSeries(round: Int, mode: String) {
    require(round in 1..2)
    val variants = listOf("direct", "blocking-control", "nio-candidate")
    val order = if (round == 1) variants else variants.asReversed()
    val profile = when (mode) {
        "series" -> extendedProfile
        "timeline" -> timelineProfile
        "idle-scale" -> idleScaleProfile
        else -> error("unknown series")
    }
    order.forEach { runActive(profile, it, round, idleCheck = true) }
}

internal fun active500(round: Int) {
    require(round in 1..2)
    val variants = listOf("direct", "blocking-control", "nio-candidate")
    val order = if (round == 1) variants else variants.asReversed()
    profiles.filter { it.connections == 500 }.forEach { profile ->
        order.forEach { runActive(profile, it, round) }
    }
}

internal fun activeMatrix(maxConnections: Int, round: Int) {
    val keys = factories.keys.toList().let { if (round % 2 == 0) it.asReversed() else it }
    profiles.filter { it.connections <= maxConnections }.forEach { profile ->
        keys.forEach { variant -> runActive(profile, variant, round) }
    }
}

internal fun capacityMatrix(variant: String, maxConnections: Int) {
    val factory = factories.getValue(variant)
    for (size in listOf(32, 128, 500).filter { it <= maxConnections }) {
        val start = System.nanoTime()
        val digest = MessageDigest.getInstance("SHA-256")
        var count: Int
        var closeNanos: Long
        LabListener().use { fixture ->
            Sessions(factory(fixture.port, size), size, observe = false).use { sessions ->
                val pairs = List(size) { index -> sessions.open(index) to fixture.accept() }
                settle(sessions.bridge, size)
                check(runCatching { sessions.open(size) }.exceptionOrNull() is Capacity)
                count = relayThreads().size
                println("OCCUPIED	$variant	$size	$count")
                for ((slot, pair) in pairs.withIndex()) {
                    val (handle, peer) = pair
                    val request = operationBytes(slot, 0, 0, 64)
                    val response = operationBytes(slot, 0, 1, 97)
                    sessions.sendAll(handle, request)
                    requireOperation(peer.getInputStream(), request)
                    peer.getOutputStream().write(response)
                    val received = ByteArray(response.size)
                    sessions.receive(handle, received)
                    expectPayload(response, received)
                    digest.update(request)
                    digest.update(response)
                }
                val threads = relayThreads()
                val closing = System.nanoTime()
                val deadline = threadDeadline()
                sessions.close()
                joinThreads(threads, deadline)
                check(sessions.bridge.drained())
                closeNanos = System.nanoTime() - closing
            }
        }
        val after = relayThreads().size
        check(after == 0)
        println("""CAPACITY	{"variant":"$variant","connections":$size,"relayWorkers":$count,"relayWorkersAfter":$after,"fixtureWorkers":0,"closeNanos":$closeNanos,"wallNanos":${System.nanoTime() - start},"sha256":"${digestHex(digest)}"}""")
    }
}
