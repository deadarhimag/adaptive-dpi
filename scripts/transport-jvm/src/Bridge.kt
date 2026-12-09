package research.transport

import java.io.Closeable
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.Proxy
import java.net.ServerSocket
import java.net.Socket
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.locks.ReentrantLock
import kotlin.concurrent.withLock
import java.util.concurrent.TimeUnit

internal val LOOPBACK: InetAddress = InetAddress.getByAddress(byteArrayOf(127, 0, 0, 1))
internal const val TIMEOUT_MILLIS = 4000
internal const val PROGRESS_CHUNK = 8192

/** Both implementations connect only to a private loopback fixture picked by the test. */
internal data class RelayRefusals(val sessions: Int, val workers: Int)

internal interface RelayBridge : Closeable {
    fun connect(): Socket
    fun live(): Int
    fun drained(): Boolean
    fun refusals(): RelayRefusals
}

internal fun frontSocket(port: Int): Socket {
    val socket = Socket(Proxy.NO_PROXY)
    try {
        socket.tcpNoDelay = true
        socket.soTimeout = TIMEOUT_MILLIS
        socket.connect(InetSocketAddress(LOOPBACK, port), TIMEOUT_MILLIS)
        return socket
    } catch (failure: Exception) {
        socket.close()
        throw failure
    }
}

/** An observed fact is bounded metadata. Only an explicit consumer runs the observer. */
internal data class Observation(val slot: Int, val generation: Long, val bytesRead: Int)

internal class EvidenceQueue(private val capacity: Int) {
    private val entries = ArrayDeque<Observation>(capacity)
    private val lock = ReentrantLock()
    private val offers = AtomicLong()
    private val losses = AtomicLong()
    val waiting get() = lock.withLock { entries.size }
    val accepted get() = offers.get()
    val dropped get() = losses.get()

    fun offer(record: Observation) {
        if (!lock.tryLock()) {
            losses.incrementAndGet()
            return
        }
        try {
            if (entries.size == capacity) losses.incrementAndGet()
            else {
                entries.addLast(record)
                offers.incrementAndGet()
            }
        } finally {
            lock.unlock()
        }
    }

    fun clear() = lock.withLock { entries.clear() }
    fun consume(observer: (Observation) -> Unit): Boolean {
        val record = lock.withLock { entries.removeFirstOrNull() } ?: return false
        observer(record)
        return true
    }
}

internal class Handle internal constructor(
    val slot: Int, val generation: Long, internal val socket: Socket,
)

internal class Capacity : IllegalStateException("slot or session budget")
internal class StaleHandle : IllegalStateException("inactive or foreign session")

/** Serialized ownership operations and concurrent reads/writes on independent sockets. */
internal class Sessions(
    val bridge: RelayBridge, private val capacity: Int, observe: Boolean = true,
) : Closeable {
    private val active = mutableMapOf<Int, Handle>()
    private val retired = mutableSetOf<Int>()
    private var generation = 1L
    private var stopped = false
    @Volatile private var observing = observe
    val evidence = EvidenceQueue(2)

    @Synchronized
    fun open(slot: Int): Handle {
        check(!stopped)
        if (bridge.drained()) retired.clear()
        if (slot < 0 || slot in active || slot in retired || active.size + retired.size >= capacity) throw Capacity()
        val handle = Handle(slot, generation, bridge.connect())
        active[slot] = handle
        return handle
    }

    @Synchronized
    private fun socket(handle: Handle): Socket {
        if (active[handle.slot] !== handle || handle.generation != generation) throw StaleHandle()
        return handle.socket
    }

    fun send(handle: Handle, data: ByteArray, offset: Int = 0, length: Int = data.size - offset): Int {
        require(offset in 0..data.size && length in 1..(data.size - offset))
        val count = minOf(length, PROGRESS_CHUNK)
        socket(handle).getOutputStream().write(data, offset, count)
        return count
    }

    fun read(handle: Handle, bytes: ByteArray, offset: Int = 0, length: Int = bytes.size - offset): Int {
        require(offset in 0..bytes.size && length in 1..(bytes.size - offset))
        val count = socket(handle).getInputStream().read(bytes, offset, minOf(length, PROGRESS_CHUNK))
        if (count > 0 && observing) publish(handle, count)
        return count
    }

    @Synchronized
    private fun publish(handle: Handle, count: Int) {
        if (observing && active[handle.slot] === handle && handle.generation == generation)
            evidence.offer(Observation(handle.slot, handle.generation, count))
    }

    @Synchronized
    fun stopObservation() {
        observing = false
        evidence.clear()
    }

    fun halfClose(handle: Handle) = socket(handle).shutdownOutput()

    @Synchronized
    fun cancel(handle: Handle): Boolean {
        if (active[handle.slot] !== handle) return false
        handle.socket.close()
        active.remove(handle.slot)
        retired += handle.slot
        return true
    }

    @Synchronized
    fun advanceGeneration() {
        generation++
        evidence.clear()
        attemptAll(active.values.map { handle -> { cancel(handle); Unit } })
    }

    @Synchronized
    override fun close() {
        if (stopped) return
        stopped = true
        attemptAll(listOf(::advanceGeneration, bridge::close))
    }
}

internal class LabListener : Closeable {
    private val server = ServerSocket(0, 16, LOOPBACK).apply { soTimeout = TIMEOUT_MILLIS }
    private val peers = mutableListOf<Socket>()
    val port get() = server.localPort

    fun accept(): Socket = server.accept().also {
        peers.add(it)
        it.soTimeout = TIMEOUT_MILLIS
        it.tcpNoDelay = true
    }

    override fun close() {
        attemptAll(listOf(server::close) + peers.map { it::close })
    }
}

internal fun settle(bridge: RelayBridge, count: Int = 0) {
    val deadline = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(TIMEOUT_MILLIS.toLong())
    fun settled() = if (count == 0) bridge.drained() else bridge.live() == count
    while (!settled() && System.nanoTime() < deadline) Thread.sleep(2)
    check(settled()) { "underlying bridge did not settle" }
}

private fun attemptAll(actions: Iterable<() -> Unit>) {
    var first: Exception? = null
    for (step in actions) {
        try {
            step()
        } catch (failure: Exception) {
            val previous = first
            if (previous == null) first = failure else previous.addSuppressed(failure)
        }
    }
    first?.let { throw it }
}
