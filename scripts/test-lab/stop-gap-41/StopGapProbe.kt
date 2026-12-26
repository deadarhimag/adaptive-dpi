package org.adaptivedpi.android.vpn

import android.net.ConnectivityManager.NetworkCallback
import android.net.Network
import android.os.Handler
import android.os.Looper
import android.util.Log
import org.adaptivedpi.android.vpn.diagnostics.VpnEventType
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/** Наблюдатель одной службы. Ожидание разрешено только в двух точках SESSION_IO. */
class StopGapProbe(private val owner: String) {
    companion object {
        @Volatile var active: StopGapProbe? = null
    }

    val registered = CountDownLatch(1)
    val allowSecond = CountDownLatch(1)
    val removed = CountDownLatch(1)
    val allowCleanup = CountDownLatch(1)
    val returned = CountDownLatch(1)
    private val trace = ConcurrentLinkedQueue<String>()
    private val pending = ConcurrentLinkedQueue<Runnable>()
    private var service: AdaptiveVpnService? = null
    private var lost: NetworkCallback? = null
    private var changed: NetworkCallback? = null
    private lateinit var handler: Handler
    private var injecting = false // Только на главном потоке.

    fun record(point: String) {
        trace.add(point)
        Log.i("StopGap41", "$owner $point")
    }

    fun points() = trace.toList()

    fun mark(instance: AdaptiveVpnService, id: String?, point: String) {
        record(if (instance === service && id == owner) point else "wrongOwner/$point")
    }

    private fun pause(ready: CountDownLatch, resume: CountDownLatch) {
        if (Looper.myLooper() == Looper.getMainLooper()) {
            record("wrongThread")
            ready.countDown()
            return
        }
        ready.countDown()
        if (!resume.await(15, TimeUnit.SECONDS)) record("pauseTimeout")
    }

    fun first(instance: AdaptiveVpnService, id: String, callback: NetworkCallback, network: Network, main: Handler) {
        service = instance
        lost = callback
        handler = main
        mark(instance, id, "registered/1")
        // Тестовая очередь удерживает уже созданную работу, не блокируя главный Looper.
        pending.add(Runnable {
            injecting = true
            try {
                callback.onLost(network)
                record("returned")
            } finally {
                injecting = false
                returned.countDown()
            }
        })
        record("queued")
        pause(registered, allowSecond)
    }

    fun second(instance: AdaptiveVpnService, id: String, callback: NetworkCallback) {
        changed = callback
        mark(instance, id, if (callback === lost) "sameCallback" else "registered/2")
    }

    fun removal(instance: AdaptiveVpnService, callback: NetworkCallback, success: Boolean) {
        val number = when {
            callback === lost -> 1
            callback === changed -> 2
            else -> 0
        }
        val step = if (success) "removed" else "remove"
        record(if (instance === service) "$step/$number" else "wrongService")
    }

    fun hold(instance: AdaptiveVpnService, id: String?) {
        mark(instance, id, "hold")
        pause(removed, allowCleanup)
        record("released")
    }

    fun deliver() = handler.post(checkNotNull(pending.poll()))

    fun enter(instance: AdaptiveVpnService, id: String, event: VpnEventType, session: String?, stopping: Boolean) {
        val expected = Looper.myLooper() == Looper.getMainLooper() && injecting &&
            session == owner && stopping && event == VpnEventType.TransportNetworkLost &&
            allowCleanup.count == 1L && VpnController.state.value == VpnState.Stopping
        mark(instance, id, if (expected) "entered" else "unexpectedNetworkEvent")
    }
}
