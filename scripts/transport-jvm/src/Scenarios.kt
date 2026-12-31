package research.transport

import java.io.ByteArrayInputStream
import java.io.Closeable
import java.io.EOFException
import java.io.DataInputStream
import java.io.IOException
import java.net.Socket
import java.net.InetSocketAddress
import java.net.Proxy
import java.net.SocketTimeoutException
import java.util.Random
import java.util.concurrent.Callable
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.Future
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference

internal typealias BridgeFactory = (Int, Int) -> RelayBridge

internal val factories: Map<String, BridgeFactory> = linkedMapOf(
    "blocking-control" to ::BlockingBridge, "nio-candidate" to ::NioBridge,
)

internal class Workers(count: Int) : Closeable {
    private val threads = ConcurrentLinkedQueue<Thread>()
    private val pool = Executors.newFixedThreadPool(count) { task ->
        Thread(task, "research-test-worker").apply { isDaemon = true; threads.add(this) }
    }
    fun <T> start(block: () -> T): Future<T> = pool.submit(Callable(block))
    override fun close() {
        val deadline = threadDeadline()
        pool.shutdownNow()
        check(pool.awaitTermination(remainingNanos(deadline), TimeUnit.NANOSECONDS)) { "fixture executor still live" }
        joinThreads(threads, deadline)
    }
}

internal fun threadDeadline(): Long = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(TIMEOUT_MILLIS.toLong())
internal fun remainingNanos(deadline: Long): Long = (deadline - System.nanoTime()).coerceAtLeast(0)
internal fun joinThreads(threads: Iterable<Thread>, deadline: Long) {
    for (thread in threads) {
        val remaining = remainingNanos(deadline)
        if (remaining > 0) TimeUnit.NANOSECONDS.timedJoin(thread, remaining)
        check(!thread.isAlive) { "named worker did not exit" }
    }
}

internal fun <T> Future<T>.result(): T = get(TIMEOUT_MILLIS.toLong(), TimeUnit.MILLISECONDS)
internal fun CountDownLatch.ready() = check(await(TIMEOUT_MILLIS.toLong(), TimeUnit.MILLISECONDS))
internal fun Socket.readExact(size: Int): ByteArray = ByteArray(size).also(DataInputStream(getInputStream())::readFully)

internal fun payload(size: Int, seed: Long): ByteArray =
    ByteArray(size).also { Random(seed).nextBytes(it); it[0] = 0x42 }

internal fun Sessions.sendAll(handle: Handle, payload: ByteArray) {
    var offset = 0
    while (offset < payload.size) {
        val progress = send(handle, payload, offset)
        check(progress in 1..(payload.size - offset)) { "invalid send progress" }
        offset += progress
    }
}

internal fun Sessions.receive(handle: Handle, target: ByteArray) {
    var offset = 0
    while (offset < target.size) {
        val count = read(handle, target, offset)
        if (count == -1) throw TruncatedPayload()
        check(count in 1..(target.size - offset)) { "invalid read progress" }
        offset += count
    }
}

internal class TruncatedPayload : IllegalStateException("stream ended before the expected input size")
internal class PayloadMismatch : IllegalStateException("payload identity differs")
internal fun expectPayload(expected: ByteArray, actual: ByteArray) {
    if (!expected.contentEquals(actual)) throw PayloadMismatch()
}

private inline fun <reified E : Exception> rejects(block: () -> Unit) {
    try {
        block()
    } catch (failure: Exception) {
        if (failure is E) return
        throw failure
    }
    error("expected exception was not observed")
}

private fun <T> lab(factory: BridgeFactory, limit: Int = 2, block: (LabListener, Sessions) -> T): T =
    LabListener().use { fixture -> Sessions(factory(fixture.port, limit), limit).use { block(fixture, it) } }

private fun Sessions.transfer(handle: Handle, peer: Socket, request: ByteArray, reply: ByteArray) {
    sendAll(handle, request)
    expectPayload(request, peer.readExact(request.size))
    peer.getOutputStream().write(reply)
    val received = ByteArray(reply.size)
    receive(handle, received)
    expectPayload(reply, received)
}

internal val scenarios: Map<String, (BridgeFactory) -> Unit> = linkedMapOf(
    "operation-stream-oracle" to { _ ->
        val first = operationBytes(3, 8, 0, 33)
        val second = operationBytes(3, 9, 0, 33)
        fun verify(stream: ByteArray) {
            val input = ByteArrayInputStream(stream)
            requireOperation(input, first)
            requireOperation(input, second)
            check(input.read() == -1)
        }
        verify(first + second)
        rejects<EOFException> { verify(first) }
        rejects<PayloadMismatch> { verify(first + first) }
        rejects<PayloadMismatch> { verify(second + first) }
        val changed = first.clone().also { it[it.lastIndex] = (it.last() + 1).toByte() }
        rejects<PayloadMismatch> { verify(changed + second) }
        for (wrong in listOf(operationBytes(4, 8, 0, 33), operationBytes(3, 8, 1, 33),
                             operationBytes(3, 8, 0, 32) + byteArrayOf(0))) {
            rejects<PayloadMismatch> { verify(wrong + second) }
        }
    },
    "observer-lifecycle-live" to { factory ->
        lab(factory) { fixture, sessions ->
            val flow = sessions.open(0)
            val peer = fixture.accept()
            fun exchange(ordinal: Int) {
                sessions.transfer(flow, peer, operationBytes(0, ordinal, 0, 128),
                    operationBytes(0, ordinal, 1, 192))
            }
            exchange(0)
            check(sessions.evidence.consume { event -> check(event.bytesRead > 0 && event.slot == 0) })
            val entered = CountDownLatch(1)
            val release = CountDownLatch(1)
            Workers(1).use { worker ->
                exchange(1)
                val failed = worker.start {
                    runCatching {
                        check(sessions.evidence.consume {
                            entered.countDown()
                            release.ready()
                            error("synthetic observer failure")
                        })
                    }.exceptionOrNull()?.message
                }
                try {
                    entered.ready()
                    val before = sessions.evidence.dropped
                    repeat(4) { exchange(it + 2) }
                    check(sessions.evidence.waiting == 2 && sessions.evidence.dropped > before)
                    check(!failed.isDone)
                } finally {
                    release.countDown()
                }
                check(failed.result() == "synthetic observer failure")
            }
            sessions.stopObservation()
            val accepted = sessions.evidence.accepted
            val dropped = sessions.evidence.dropped
            exchange(7)
            check(sessions.evidence.waiting == 0 && sessions.evidence.accepted == accepted &&
                sessions.evidence.dropped == dropped)
        }
        LabListener().use { fixture ->
            Sessions(factory(fixture.port, 1), 1, observe = false).use { sessions ->
                val handle = sessions.open(0)
                val peer = fixture.accept()
                sessions.transfer(handle, peer, operationBytes(0, 0, 0, 128), operationBytes(0, 0, 1, 192))
                check(sessions.evidence.waiting == 0 && sessions.evidence.accepted == 0L)
            }
        }
    },
    "duplex" to { factory -> lab(factory) { fixture, sessions ->
        val handle = sessions.open(0)
        val peer = fixture.accept()
        repeat(3) { sessions.transfer(handle, peer, payload(1024, it.toLong()), payload(211, it.toLong() + 70)) }
        check(sessions.cancel(handle))
        peer.close()
        settle(sessions.bridge)
    } },
    "chunk-progress" to { factory -> lab(factory) { fixture, sessions ->
        val handle = sessions.open(0)
        val peer = fixture.accept()
        val bytes = payload(PROGRESS_CHUNK + 513, 180)
        val sent = sessions.send(handle, bytes)
        check(sent in 1 until bytes.size)
        expectPayload(bytes.copyOf(sent), peer.readExact(sent))
        check(sessions.send(handle, bytes, sent) == bytes.size - sent)
        expectPayload(bytes.copyOfRange(sent, bytes.size), peer.readExact(bytes.size - sent))
        val response = payload(12, 29)
        val scratch = ByteArray(response.size)
        peer.getOutputStream().write(response, 0, 3)
        val first = sessions.read(handle, scratch)
        check(first in 1..3)
        expectPayload(response.copyOf(first), scratch.copyOf(first))
        peer.getOutputStream().write(response, 3, response.size - 3)
        var offset = first
        while (offset < scratch.size) {
            val size = sessions.read(handle, scratch, offset)
            check(size > 0)
            offset += size
        }
        expectPayload(response, scratch)
    } },
    "half-close" to { factory -> lab(factory) { fixture, sessions ->
        val handle = sessions.open(0)
        val peer = fixture.accept()
        val request = payload(733, 85)
        val reply = payload(555, 14)
        sessions.sendAll(handle, request)
        sessions.halfClose(handle)
        expectPayload(request, peer.readExact(request.size))
        check(peer.getInputStream().read() == -1)
        peer.getOutputStream().write(reply)
        peer.shutdownOutput()
        val observed = ByteArray(reply.size)
        sessions.receive(handle, observed)
        check(sessions.read(handle, ByteArray(1)) == -1)
        expectPayload(reply, observed)
        peer.close()
        settle(sessions.bridge)
    } },
    "failed-prepare" to { factory ->
        Socket(Proxy.NO_PROXY).use { reserved ->
            reserved.reuseAddress = false
            reserved.bind(InetSocketAddress(LOOPBACK, 0))
            Sessions(factory(reserved.localPort, 1), 1).use { sessions ->
                rejects<IOException> { sessions.open(0) }
                rejects<IOException> { sessions.open(0) }
                settle(sessions.bridge)
            }
        }
    },
    "capacity-and-reuse" to { factory -> lab(factory) { fixture, sessions ->
        val first = sessions.open(0)
        val firstPeer = fixture.accept()
        val second = sessions.open(1)
        val secondPeer = fixture.accept()
        check(sessions.bridge.live() == 2)
        rejects<Capacity> { sessions.open(2) }
        rejects<Capacity> { sessions.open(0) }
        check(sessions.cancel(first))
        firstPeer.close()
        settle(sessions.bridge, 1)
        rejects<Capacity> { sessions.open(0) }
        check(sessions.cancel(second))
        secondPeer.close()
        settle(sessions.bridge)
        val fresh = sessions.open(0)
        val peer = fixture.accept()
        check(fresh !== first && !sessions.cancel(first))
        rejects<StaleHandle> { sessions.send(first, byteArrayOf(1)) }
        sessions.transfer(fresh, peer, payload(4, 1), payload(5, 2))
    } },
    "delayed-fixture-other-flow" to { factory -> lab(factory, limit = 8) { fixture, sessions ->
        val slow = sessions.open(0)
        val slowPeer = fixture.accept()
        val neighbors = (1..7).map { sessions.open(it) to fixture.accept() }
        rejects<Capacity> { sessions.open(8) }
        val release = CountDownLatch(1)
        val bulk = payload(131072, 91)
        Workers(2).use { workers ->
            val delayed = workers.start {
                release.ready()
                expectPayload(bulk, slowPeer.readExact(bulk.size))
                check(slowPeer.getInputStream().read() == -1)
                slowPeer.getOutputStream().write(payload(29, 911))
            }
            val sender = workers.start {
                sessions.sendAll(slow, bulk)
                sessions.halfClose(slow)
            }
            try {
                neighbors.forEachIndexed { index, (fast, fastPeer) ->
                    sessions.transfer(fast, fastPeer, payload(145, 85L + index), payload(162, 919L + index))
                }
                check(!delayed.isDone)
            } finally {
                release.countDown()
            }
            sender.result()
            delayed.result()
            val response = ByteArray(29)
            sessions.receive(slow, response)
            expectPayload(payload(29, 911), response)
        }
    } },
    "cancel-active-read" to { factory -> lab(factory) { fixture, sessions ->
        val handle = sessions.open(0)
        val peer = fixture.accept()
        Workers(1).use { workers ->
            val started = CountDownLatch(1)
            val reader = AtomicReference<Thread>()
            val read = workers.start {
                reader.set(Thread.currentThread())
                started.countDown()
                try {
                    sessions.read(handle, ByteArray(1)) == -1
                } catch (_: SocketTimeoutException) {
                    false
                } catch (_: IOException) {
                    true
                }
            }
            started.ready()
            waitForSocketRead(reader.get())
            check(sessions.cancel(handle))
            check(read.get(2, TimeUnit.SECONDS))
            check(peer.getInputStream().read() == -1)
            peer.close()
            settle(sessions.bridge)
        }
    } },
    "generation-and-owner" to { factory -> lab(factory) { firstFixture, first ->
        lab(factory) { secondFixture, second ->
            val old = first.open(0)
            val oldPeer = firstFixture.accept()
            val other = second.open(0)
            val otherPeer = secondFixture.accept()
            check(!second.cancel(old))
            rejects<StaleHandle> { second.read(old, ByteArray(1)) }
            first.transfer(old, oldPeer, payload(8, 8), payload(20, 20))
            check(first.evidence.waiting > 0)
            first.advanceGeneration()
            check(first.evidence.waiting == 0 && !first.cancel(old))
            oldPeer.close()
            settle(first.bridge)
            val new = first.open(0)
            val peer = firstFixture.accept()
            check(new.generation != old.generation)
            first.transfer(new, peer, payload(48, 48), payload(61, 61))
            second.transfer(other, otherPeer, payload(99, 99), payload(107, 107))
        }
    } },
    "observer-stall-and-failure" to { factory -> lab(factory) { fixture, sessions ->
        val handle = sessions.open(0)
        val peer = fixture.accept()
        sessions.transfer(handle, peer, payload(25, 25), payload(28, 28))
        val entered = CountDownLatch(1)
        val release = CountDownLatch(1)
        var calls = 0
        Workers(1).use { workers ->
            val fault = workers.start {
                rejects<DiagnosticFailure> {
                    check(sessions.evidence.consume { observation ->
                        check(observation.bytesRead > 0)
                        calls++
                        entered.countDown()
                        release.ready()
                        throw DiagnosticFailure()
                    })
                }
            }
            entered.ready()
            try {
                repeat(6) { sessions.transfer(handle, peer, payload(44, it.toLong()), payload(60, it.toLong())) }
                check(sessions.evidence.waiting == 2 && calls == 1)
            } finally {
                release.countDown()
            }
            fault.result()
            sessions.transfer(handle, peer, payload(80, 8), payload(32, 2))
            check(sessions.evidence.waiting == 2)
        }
    } },
    "negative-changed-payload" to { factory -> lab(factory) { fixture, sessions ->
        val handle = sessions.open(0)
        val peer = fixture.accept()
        val original = payload(93, 20)
        sessions.sendAll(handle, original)
        expectPayload(original, peer.readExact(original.size))
        val corrupted = original.copyOf()
        corrupted[0] = (corrupted[0].toInt() xor 1).toByte()
        peer.getOutputStream().write(corrupted)
        val got = ByteArray(original.size)
        sessions.receive(handle, got)
        expectPayload(corrupted, got)
        rejects<PayloadMismatch> { expectPayload(original, got) }
    } },
    "negative-early-eof" to { factory -> lab(factory) { fixture, sessions ->
        val handle = sessions.open(0)
        val peer = fixture.accept()
        peer.getOutputStream().write(payload(7, 16))
        peer.shutdownOutput()
        rejects<TruncatedPayload> { sessions.receive(handle, ByteArray(8)) }
    } },
    "shutdown-concurrent-peers" to { factory -> lab(factory) { fixture, sessions ->
        val left = sessions.open(0)
        val leftPeer = fixture.accept()
        val right = sessions.open(1)
        val rightPeer = fixture.accept()
        sessions.transfer(left, leftPeer, payload(77, 7), payload(88, 8))
        sessions.transfer(right, rightPeer, payload(99, 9), payload(100, 10))
        sessions.close()
        check(sessions.bridge.drained())
        check(leftPeer.getInputStream().read() == -1)
        check(rightPeer.getInputStream().read() == -1)
    } },
)

private fun waitForSocketRead(thread: Thread) {
    val timeout = System.nanoTime() + TimeUnit.SECONDS.toNanos(2)
    fun inRead() = thread.stackTrace.any { frame ->
        frame.className.startsWith("java.net.Socket") && frame.methodName == "read"
    }
    while (!inRead() && System.nanoTime() < timeout) Thread.sleep(2)
    check(inRead()) { "client did not enter socket read" }
}

private class DiagnosticFailure : IllegalArgumentException("controlled observer failure")

internal fun runScenarios() {
    var failures = 0
    for ((adapter, factory) in factories) {
        for ((name, scenario) in scenarios) {
            try {
                scenario(factory)
                println("CASE\t$adapter\t$name\tpass")
            } catch (failure: Exception) {
                failures++
                println("CASE\t$adapter\t$name\tfail")
                failure.printStackTrace(System.err)
            }
        }
    }
    check(failures == 0) { "one or more common scenarios failed" }
}
