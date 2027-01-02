package research.transport

import java.io.DataInputStream
import java.security.MessageDigest
import java.util.concurrent.CyclicBarrier
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

/** A test-only client for the independent four-flow fixture. */
internal object SeriesViaBridge {
    private const val FLOWS = 4
    private const val STEPS = 16
    private const val PERIOD_MILLIS = 125L
    private val requestBody = ByteArray(251 * 16) { (it % 251).toByte() }
    private val responseBody = requestBody.reversedArray()

    @JvmStatic
    fun main(args: Array<String>) {
        require(args.size == 2) { "expected blocking or nio and the loopback fixture port" }
        val port = args[1].toInt()
        require(port in 1..65535)
        val bridge = when (args[0]) {
            "blocking" -> BlockingBridge(port, FLOWS)
            "nio" -> NioBridge(port, FLOWS)
            else -> error("unsupported research adapter")
        }
        val executor = Executors.newFixedThreadPool(FLOWS)
        val firstReply = CyclicBarrier(FLOWS)
        val replies = try {
            bridge.use {
                val pending = (0 until FLOWS).map { flow ->
                    executor.submit<String> { probe(bridge, flow, firstReply) }
                }
                val hashes = pending.map { it.get(TIMEOUT_MILLIS.toLong() * 2, TimeUnit.MILLISECONDS) }
                settle(bridge)
                hashes
            }
        } finally {
            executor.shutdownNow()
            check(executor.awaitTermination(TIMEOUT_MILLIS.toLong(), TimeUnit.MILLISECONDS))
        }
        val fields = replies.mapIndexed { flow, digest -> "\"$flow\":\"$digest\"" }.joinToString(",")
        println("{\"scope\":\"jvm-adapter-data\",\"adapter\":\"${args[0]}\",\"steps\":$STEPS,\"downstream\":{$fields},\"allEof\":true}")
    }

    private fun probe(bridge: RelayBridge, flow: Int, firstReply: CyclicBarrier): String {
        val hash = MessageDigest.getInstance("SHA-256")
        bridge.connect().use { socket ->
            val source = socket.getOutputStream()
            val sink = DataInputStream(socket.getInputStream())
            val received = ByteArray(requestBody.size + 2)
            source.write(flow)
            repeat(STEPS) { step ->
                if (step > 0) Thread.sleep(PERIOD_MILLIS)
                source.write(byteArrayOf(flow.toByte(), step.toByte()) + requestBody)
                sink.readFully(received)
                check(received.contentEquals(byteArrayOf(flow.toByte(), step.toByte()) + responseBody)) {
                    "unexpected fixture reply at flow $flow frame $step"
                }
                hash.update(received)
                if (step == 0) firstReply.await(TIMEOUT_MILLIS.toLong(), TimeUnit.MILLISECONDS)
            }
            socket.shutdownOutput()
            check(sink.read() == -1) { "expected EOF after the last reply" }
        }
        return hash.digest().joinToString("") { "%02x".format(it) }
    }
}
