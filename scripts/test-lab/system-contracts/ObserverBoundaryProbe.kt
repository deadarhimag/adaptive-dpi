import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference
import org.adaptivedpi.android.engine.flow.FlowKey
import org.adaptivedpi.android.engine.flow.FlowObserver
import org.adaptivedpi.android.engine.flow.FlowPipeline
import org.adaptivedpi.android.engine.flow.FlowRecord

private const val WATCHDOG_SECONDS = 3L
private const val READ_TIMEOUT_MS = 3_000

fun main() {
    val entered = CountDownLatch(1)
    val release = CountDownLatch(1)
    val first = AtomicBoolean(true)
    val error = AtomicReference<Throwable>()
    val observer = object : FlowObserver {
        override fun onActive(active: Int) {
            if (first.getAndSet(false)) {
                entered.countDown()
                check(release.await(2 * WATCHDOG_SECONDS, TimeUnit.SECONDS))
            }
        }

        override fun onOutcome(outcome: FlowRecord) = Unit
    }
    val pipeline = FlowPipeline(observer, { error.compareAndSet(null, it) })
    val loopback = InetAddress.getLoopbackAddress()
    val workers = Executors.newFixedThreadPool(2)
    try {
        ServerSocket(0, 2, loopback).use { listener ->
            listener.soTimeout = READ_TIMEOUT_MS
            fun submit(marker: Int) = workers.submit {
                val tracker = pipeline.begin(FlowKey(loopback, listener.localPort), 0)
                try {
                    Socket(loopback, listener.localPort).use { client ->
                        client.getOutputStream().write(marker)
                        client.shutdownOutput()
                    }
                } finally {
                    tracker.finish()
                }
            }
            fun receive(marker: Int) = listener.accept().use { conn ->
                conn.soTimeout = READ_TIMEOUT_MS
                val stream = conn.getInputStream()
                check(stream.read() == marker && stream.read() == -1)
            }
            val main = submit(1)
            check(entered.await(WATCHDOG_SECONDS, TimeUnit.SECONDS))
            val neighbor = submit(2)
            receive(2)
            neighbor.get(WATCHDOG_SECONDS, TimeUnit.SECONDS)
            check(!main.isDone)
            println("""{"case":"flow_observer","gateEntered":true,"mainBlockedBeforeRelease":true,"neighborExactByteAndEof":true}""")
            release.countDown()
            receive(1)
            main.get(WATCHDOG_SECONDS, TimeUnit.SECONDS)
            check(error.get() == null)
            println("""{"case":"flow_observer","mainExactByteAndEofAfterRelease":true,"observerErrors":false}""")
        }
    } finally {
        release.countDown()
        workers.shutdownNow()
        check(workers.awaitTermination(WATCHDOG_SECONDS, TimeUnit.SECONDS))
    }
    println("""{"case":"complete","workersTerminated":true,"status":"PASS"}""")
}
