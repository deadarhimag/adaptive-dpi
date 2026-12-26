package org.adaptivedpi.android

import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.SystemClock
import android.util.Log
import androidx.test.platform.app.InstrumentationRegistry
import org.adaptivedpi.android.vpn.ExperimentalTarget
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertEquals
import org.junit.Test
import java.io.DataInputStream
import java.io.IOException
import java.net.InetSocketAddress
import java.net.Proxy
import java.net.Socket
import java.net.SocketException
import java.net.SocketTimeoutException
import java.nio.ByteBuffer
import java.util.UUID

class S1DirectHoldInstrumentedTest {
    @Test(timeout = 80_000)
    fun holdsDirectSocketForMeasuredStopWindow() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val args = InstrumentationRegistry.getArguments()
        val ip = checkNotNull(ExperimentalTarget.parse(checkNotNull(args.getString("transportTarget"))))
        val stopSession = UUID.fromString(checkNotNull(args.getString("s1StopSession")))
        val holdMillis = checkNotNull(args.getString("s1HoldMillis")).toLong()
        require(holdMillis in 1..60_000)
        val connectivity = checkNotNull(
            instrumentation.targetContext.getSystemService(ConnectivityManager::class.java),
        )
        fun requireDirect() {
            assertFalse("Прямой контроль требует отсутствия VPN", connectivity.allNetworks.any {
                connectivity.getNetworkCapabilities(it)?.hasTransport(NetworkCapabilities.TRANSPORT_VPN) == true
            })
        }
        requireDirect()
        val nonce = UUID.randomUUID()
        val payload = ByteBuffer.allocate(16)
            .putLong(nonce.mostSignificantBits).putLong(nonce.leastSignificantBits).array()
        Socket(Proxy.NO_PROXY).use { socket ->
            socket.soTimeout = 8_000
            socket.connect(InetSocketAddress(ip, 39_055), 5_000)
            val clientPort = socket.localPort
            socket.getOutputStream().write(byteArrayOf('S'.code.toByte()) + payload)
            val input = DataInputStream(socket.getInputStream())
            val echoed = ByteArray(payload.size)
            input.readFully(echoed)
            assertArrayEquals(payload, echoed)
            val identity = "session=$stopSession nonce=$nonce clientPort=$clientPort"
            Log.i(TAG, "S1_DIRECT_HOLD $identity phase=echo sent=16 received=16 plannedMs=$holdMillis")
            val started = SystemClock.elapsedRealtime()
            val deadline = started + holdMillis
            while (true) {
                requireDirect()
                val remaining = deadline - SystemClock.elapsedRealtime()
                if (remaining <= 0) break
                socket.soTimeout = minOf(remaining, 250L).toInt()
                val result = readOutcome(input)
                if (result != "timeout") {
                    Log.i(TAG, "S1_DIRECT_HOLD $identity phase=early-end result=$result " +
                        "elapsedMs=${SystemClock.elapsedRealtime() - started}")
                    error("Прямой сокет завершился до преднамеренного закрытия")
                }
            }
            Log.i(TAG, "S1_DIRECT_HOLD $identity phase=held elapsedMs=${SystemClock.elapsedRealtime() - started}")
            requireDirect()
            Log.i(TAG, "S1_DIRECT_HOLD $identity phase=close-request")
            socket.shutdownOutput()
            socket.soTimeout = 3_000
            val result = readOutcome(input)
            Log.i(TAG, "S1_DIRECT_HOLD $identity phase=close-result result=$result")
            assertEquals("eof", result)
        }
    }

    private fun readOutcome(input: DataInputStream): String = try {
        if (input.read() == -1) "eof" else "extra-data"
    } catch (_: SocketTimeoutException) {
        "timeout"
    } catch (_: SocketException) {
        "socket-exception"
    } catch (_: IOException) {
        "io-exception"
    }

    private companion object {
        const val TAG = "ExtendedTunTest"
    }
}
