package research.transport

import java.lang.management.ManagementFactory
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import java.nio.file.Files
import java.nio.file.Path
import java.nio.file.StandardCopyOption
import java.util.concurrent.Executors
import java.util.concurrent.Future
import java.util.concurrent.TimeUnit

/** Finite test-only raw ingress to the existing component relays. */
internal object SeriesIngress {
    private const val FLOWS = 4

    @JvmStatic
    fun main(args: Array<String>) {
        require(args.size == 4)
        val (arm, target, readyFile, attempt) = args
        require(target.toInt() in 1..65535)
        require(attempt.matches(Regex("[0-9a-f]{32}")))
        val bridge = when (arm) {
            "wrapper" -> null
            "blocking" -> BlockingBridge(target.toInt(), FLOWS)
            "nio" -> NioBridge(target.toInt(), FLOWS)
            else -> error("unsupported arm")
        }
        val pumps = Executors.newFixedThreadPool(FLOWS * 2)
        val start = System.nanoTime()
        val cpuStart = cpuNanos()
        var relayNanos = 0L
        var pumpCpu: Long? = 0L
        try {
            bridge.use {
                ServerSocket().use { listener ->
                    listener.bind(InetSocketAddress(LOOPBACK, 0), FLOWS)
                    listener.soTimeout = TIMEOUT_MILLIS
                    val ready = Path.of(readyFile)
                    val temporary = Files.createTempFile(ready.parent, "ingress-", ".ready")
                    Files.writeString(temporary, "$attempt $arm ${ProcessHandle.current().pid()} ${listener.localPort}\n")
                    Files.move(temporary, ready, StandardCopyOption.ATOMIC_MOVE)
                    val pending = ArrayList<Future<Long?>>(FLOWS * 2)
                    val sockets = ArrayList<Socket>(FLOWS * 2)
                    try {
                        repeat(FLOWS) {
                            val incoming = listener.accept()
                            sockets.add(incoming)
                            incoming.soTimeout = TIMEOUT_MILLIS
                            incoming.tcpNoDelay = true
                            val opening = System.nanoTime()
                            val peer = bridge?.connect() ?: frontSocket(target.toInt())
                            relayNanos += System.nanoTime() - opening
                            sockets.add(peer)
                            pending.add(pumps.submit<Long?> { transfer(incoming, peer) })
                            pending.add(pumps.submit<Long?> { transfer(peer, incoming) })
                        }
                        val limit = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(2L * TIMEOUT_MILLIS)
                        for (task in pending) {
                            val used = task.get(limit - System.nanoTime(), TimeUnit.NANOSECONDS)
                            pumpCpu = if (used == null) null else pumpCpu?.plus(used)
                        }
                    } finally {
                        sockets.forEach(Socket::close)
                    }
                }
                if (bridge != null) settle(bridge)
            }
        } finally {
            pumps.shutdownNow()
            check(pumps.awaitTermination(TIMEOUT_MILLIS.toLong(), TimeUnit.MILLISECONDS))
        }
        val cpuEnd = cpuNanos()
        val cpu = if (cpuStart == null || cpuEnd == null) "null" else (cpuEnd - cpuStart).toString()
        println("""{"attempt":"$attempt","arm":"$arm","pid":${ProcessHandle.current().pid()},"streams":$FLOWS,"pumpWorkers":${2 * FLOWS},"connectCallNanos":$relayNanos,"wallNanos":${System.nanoTime() - start},"processCpuNanos":$cpu,"pumpCpuNanos":$pumpCpu,"relayDrained":true}""")
    }

    private fun cpuNanos(): Long? =
        ProcessHandle.current().info().totalCpuDuration().orElse(null)?.toNanos()

    private fun transfer(source: Socket, target: Socket): Long? {
        val threads = ManagementFactory.getThreadMXBean()
        val start = if (threads.isCurrentThreadCpuTimeSupported) threads.currentThreadCpuTime else -1
        source.getInputStream().copyTo(target.getOutputStream(), 8192)
        target.shutdownOutput()
        return if (start < 0) null else threads.currentThreadCpuTime - start
    }
}
