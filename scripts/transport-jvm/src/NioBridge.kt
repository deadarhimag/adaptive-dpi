package research.transport

import java.io.IOException
import java.net.InetSocketAddress
import java.net.Socket
import java.net.StandardSocketOptions
import java.nio.ByteBuffer
import java.nio.channels.SelectionKey
import java.nio.channels.Selector
import java.nio.channels.ServerSocketChannel
import java.nio.channels.SocketChannel
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

/** TCP model for the private loopback listener created by the JVM fixture. */
internal class NioBridge(private val targetPort: Int, private val limit: Int) : RelayBridge {
    init {
        require(targetPort in 1..65535 && limit > 0)
    }

    private val selector = Selector.open()
    private val listener = try {
        openListener()
    } catch (failure: Exception) {
        selector.close()
        throw failure
    }
    private val port = (listener.localAddress as InetSocketAddress).port
    private val flows = mutableSetOf<Flow>()
    private val connecting = linkedSetOf<Flow>()
    private val count = AtomicInteger()
    private val sessionRefusals = AtomicInteger()

    @Volatile private var stopped = false
    @Volatile private var workerFailure: Throwable? = null
    private val worker = Thread(::run, "research-nio-relay").apply {
        isDaemon = true
        start()
    }

    private fun openListener(): ServerSocketChannel {
        val channel = ServerSocketChannel.open()
        try {
            channel.configureBlocking(false)
            channel.bind(InetSocketAddress(LOOPBACK, 0), limit)
            channel.register(selector, SelectionKey.OP_ACCEPT)
            return channel
        } catch (failure: Exception) {
            channel.close()
            throw failure
        }
    }

    override fun connect(): Socket {
        val socket = frontSocket(port)
        try {
            if (socket.getInputStream().read() != READY.toInt()) {
                throw IOException("fixture connection refused by NIO relay")
            }
            return socket
        } catch (failure: Exception) {
            socket.close()
            throw failure
        }
    }

    override fun live(): Int = count.get()

    override fun refusals() = RelayRefusals(sessionRefusals.get(), 0)

    override fun drained(): Boolean = live() == 0 && workerFailure == null

    override fun close() {
        stopped = true
        selector.wakeup()
        worker.join(TIMEOUT_MILLIS.toLong())
        check(!worker.isAlive && live() == 0) { "NIO fixture relay did not stop" }
        workerFailure?.let { throw IOException("NIO fixture relay worker failed", it) }
    }

    private fun run() {
        try {
            while (!stopped) {
                val next = connecting.firstOrNull()
                if (next == null) {
                    selector.select()
                } else {
                    val remaining = next.deadlineNanos - System.nanoTime()
                    if (remaining > 0) selector.select(TimeUnit.NANOSECONDS.toMillis(remaining).coerceAtLeast(1))
                    else selector.selectNow()
                }
                expireConnections()
                val selected = selector.selectedKeys().iterator()
                while (!stopped && selected.hasNext()) {
                    val key = selected.next()
                    selected.remove()
                    if (!key.isValid) continue
                    val flow = key.attachment() as? Flow
                    if (flow == null) {
                        accept()
                    } else {
                        try {
                            flow.process(key)
                        } catch (_: IOException) {
                            release(flow)
                        }
                    }
                }
            }
        } catch (failure: Throwable) {
            recordFailure(failure)
        } finally {
            flows.toList().forEach(::release)
            closeResource(listener)
            closeResource(selector)
        }
    }

    private fun expireConnections() {
        val now = System.nanoTime()
        while (true) {
            val next = connecting.firstOrNull() ?: return
            if (now - next.deadlineNanos < 0) return
            release(next)
        }
    }

    private fun accept() {
        val client = listener.accept() ?: return
        if (flows.size >= limit) {
            sessionRefusals.incrementAndGet()
            closeResource(client)
            return
        }
        var target: SocketChannel? = null
        var flow: Flow? = null
        try {
            target = SocketChannel.open()
            newEndpoint(client)
            newEndpoint(target)
            val connected = target.connect(InetSocketAddress(LOOPBACK, targetPort))
            flow = Flow(client, target)
            flows.add(flow)
            count.incrementAndGet()
            flow.client.key = client.register(selector, 0, flow)
            flow.target.key = target.register(selector, SelectionKey.OP_CONNECT, flow)
            if (connected) flow.ready() else connecting.add(flow)
        } catch (failure: Exception) {
            if (flow == null) {
                closeResource(client)
                target?.let(::closeResource)
            } else {
                release(flow)
            }
            if (failure !is IOException) throw failure
        }
    }

    private fun newEndpoint(channel: SocketChannel) {
        channel.configureBlocking(false)
        channel.setOption(StandardSocketOptions.TCP_NODELAY, true)
    }

    private fun release(flow: Flow) {
        if (!flows.remove(flow)) return
        connecting.remove(flow)
        closeResource(flow.client.channel)
        closeResource(flow.target.channel)
        count.decrementAndGet()
    }

    private fun closeResource(resource: AutoCloseable) {
        try {
            resource.close()
        } catch (failure: Exception) {
            recordFailure(failure)
        }
    }

    private fun recordFailure(failure: Throwable) {
        val previous = workerFailure
        if (previous == null) workerFailure = failure else previous.addSuppressed(failure)
    }

    private class Endpoint(val channel: SocketChannel) {
        lateinit var key: SelectionKey
        val buffer: ByteBuffer = ByteBuffer.allocate(PROGRESS_CHUNK)
        var inputEnded = false
        var outputEnded = false

        fun read() {
            if (channel.read(buffer) < 0) inputEnded = true
        }

        fun write(source: Endpoint) {
            source.buffer.flip()
            channel.write(source.buffer)
            source.buffer.compact()
        }

        fun update(source: Endpoint) {
            if (source.inputEnded && source.buffer.position() == 0 && !outputEnded) {
                channel.shutdownOutput()
                outputEnded = true
            }
            var interests = 0
            if (!inputEnded && buffer.hasRemaining()) interests = interests or SelectionKey.OP_READ
            if (!outputEnded && source.buffer.position() != 0) interests = interests or SelectionKey.OP_WRITE
            key.interestOps(interests)
        }
    }

    private inner class Flow(front: SocketChannel, back: SocketChannel) {
        val client = Endpoint(front)
        val target = Endpoint(back)
        val deadlineNanos = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(TIMEOUT_MILLIS.toLong())

        fun ready() {
            connecting.remove(this)
            target.buffer.put(READY)
            update()
        }

        fun process(key: SelectionKey) {
            if (key.isConnectable) {
                if (target.channel.finishConnect()) ready()
                return
            }
            val endpoint = if (key === client.key) client else target
            val peer = if (endpoint === client) target else client
            if (key.isReadable) endpoint.read()
            if (key.isWritable) endpoint.write(peer)
            update()
        }

        private fun update() {
            client.update(target)
            target.update(client)
            if (client.outputEnded && target.outputEnded) release(this)
        }
    }

    private companion object {
        const val READY: Byte = 1
    }
}
