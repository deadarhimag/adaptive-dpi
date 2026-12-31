package research.transport

import org.adaptivedpi.android.engine.HevLoopbackRelay
import org.adaptivedpi.android.engine.OutboundSocketPolicy
import org.adaptivedpi.android.engine.OutboundTransport
import org.adaptivedpi.android.engine.TransportCode
import org.adaptivedpi.android.engine.TransportFailureReporter
import java.util.concurrent.atomic.AtomicInteger
import java.io.DataInputStream
import java.io.DataOutputStream
import java.io.IOException
import java.net.DatagramSocket
import java.net.Socket

/** Uses the unchanged JVM relay. Authentication bytes exist only in the local setup phase. */
internal class BlockingBridge(private val targetPort: Int, limit: Int) : RelayBridge {
    private val sessionRefusals = AtomicInteger()
    private val workerRefusals = AtomicInteger()
    private val reporter = TransportFailureReporter(sink = { failure ->
        when (failure.code) {
            TransportCode.SESSION_LIMIT, TransportCode.SOCKET_LIMIT -> sessionRefusals.incrementAndGet()
            TransportCode.WORKER_REJECTED -> workerRefusals.incrementAndGet()
            else -> Unit
        }
    })
    private val outbound = OutboundTransport(maxSockets = limit, connectTimeoutMillis = TIMEOUT_MILLIS, failures = reporter)
    private val relay: HevLoopbackRelay

    init {
        outbound.updateNetwork(object : OutboundSocketPolicy {
            override fun prepare(socket: Socket) = Unit
            override fun prepare(socket: DatagramSocket) { error("fixture only uses TCP") }
        })
        relay = try {
            HevLoopbackRelay(outbound, LOOPBACK, limit, reporter) { error("fixture listener failed") }
        } catch (failure: Exception) {
            outbound.close()
            throw failure
        }
    }

    override fun connect(): Socket {
        val socket = frontSocket(relay.port)
        try {
            val input = DataInputStream(socket.getInputStream())
            val output = DataOutputStream(socket.getOutputStream())
            output.write(byteArrayOf(5, 1, 2))
            requireReply(input.readUnsignedShort() == 0x0502)
            val user = "adaptive".toByteArray(Charsets.US_ASCII)
            val secret = relay.configSecret.toByteArray(Charsets.US_ASCII)
            output.writeByte(1)
            output.writeByte(user.size)
            output.write(user)
            output.writeByte(secret.size)
            output.write(secret)
            requireReply(input.readUnsignedShort() == 0x0100)
            output.write(byteArrayOf(5, 1, 0, 1))
            output.write(LOOPBACK.address)
            output.writeShort(targetPort)
            val reply = ByteArray(10).also(input::readFully)
            requireReply(reply[0].toInt() == 5 && reply[1].toInt() == 0)
            return socket
        } catch (failure: Exception) {
            socket.close()
            throw failure
        }
    }

    private fun requireReply(valid: Boolean) {
        if (!valid) throw IOException("fixture connection refused by control relay")
    }

    override fun live(): Int = outbound.statistics().let { it.activeTcp + it.activeUdp + it.pending }

    override fun refusals() = RelayRefusals(sessionRefusals.get(), workerRefusals.get())

    override fun drained(): Boolean = live() == 0 && relay.socketClosures().confirmed

    override fun close() {
        try {
            relay.close()
            check(relay.awaitShutdown(TIMEOUT_MILLIS.toLong()) && relay.isTerminated)
        } finally {
            outbound.close()
        }
        check(live() == 0 && relay.socketClosures().confirmed && outbound.socketClosures().confirmed)
    }
}
