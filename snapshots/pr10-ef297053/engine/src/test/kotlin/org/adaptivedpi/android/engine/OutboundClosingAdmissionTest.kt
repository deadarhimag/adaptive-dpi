package org.adaptivedpi.android.engine

import org.adaptivedpi.android.engine.flow.FlowObserver
import org.junit.Assert.*
import org.adaptivedpi.android.testing.JvmMethodJournal
import org.junit.Test
import org.junit.Rule
import java.io.DataInputStream
import java.io.DataOutputStream
import java.io.IOException
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.Proxy
import java.net.ServerSocket
import java.net.Socket
import java.util.concurrent.CountDownLatch
import java.util.concurrent.atomic.AtomicInteger

class OutboundClosingAdmissionTest {
    @get:Rule(order = Int.MIN_VALUE) val methodJournal = JvmMethodJournal.forEngine()

    private val latchEvidence by lazy {
        JvmMethodEvidence(methodJournal)
    }

    private val loopback = InetAddress.getByAddress(byteArrayOf(127, 0, 0, 1))
    private val payload = byteArrayOf(37, -2, 0, 52, 127)

    @Test
    fun closingSocketKeepsItsPlaceUntilConfirmedAndReturnsItOnce() {
        val injected = object : Socket(Proxy.NO_PROXY) {
            var attempts = 0
            override fun close() {
                if (++attempts == 1) throw IOException("synthetic close failure")
                super.close()
            }
        }
        listener().use { listener ->
            OutboundTransport(maxSockets = 1).use { transport ->
                transport.updateNetwork(socketPolicy {})
                val destination = InetSocketAddress(loopback, listener.localPort)
                // Тест подставляет только фабрику сокета. Регистрация, активация и close штатные.
                val open = OutboundTransport::class.java.declaredMethods.single { it.name == "open" }
                    .apply { isAccessible = true }
                val create: () -> Socket = { injected }
                val prepare: (OutboundSocketPolicy, Socket) -> Unit = OutboundSocketPolicy::prepare
                val connect: (Socket) -> Unit = { it.connect(destination, TIMEOUT) }
                @Suppress("UNCHECKED_CAST")
                val lease = open.invoke(transport, TransportSite(TransportSubsystem.TCP, TransportOperation.CONNECT),
                    create, prepare, connect) as OutboundTransport.SocketLease<Socket>
                val connection = transport.TcpConnection(lease, TransportSite(TransportSubsystem.TCP, TransportOperation.CONNECT), writeObserver = null)
                listener.accept().use { peer ->
                    try {
                        connection.close()
                        connection.close()
                        assertFalse(injected.isClosed)
                        assertEquals(1L, transport.socketClosures().unconfirmed)
                        assertEquals(0, transport.statistics().activeTcp)
                        assertEquals(1L, transport.statistics().closedTcp)
                        assertSocketLimit(transport, listener)
                        transport.retryUnconfirmedClosures()
                        transport.retryUnconfirmedClosures()
                        assertTrue(injected.isClosed)
                        assertEquals(2, injected.attempts)
                        assertEquals(0L, transport.socketClosures().unconfirmed)
                        transport.connectTcp(loopback, listener.localPort).use {
                            listener.accept().use { assertSocketLimit(transport, listener) }
                        }
                        assertEquals(2L, transport.statistics().closedTcp)
                        println("closing: rejected before confirmation, exactly one admission after confirmation")
                    } finally {
                        if (!injected.isClosed) transport.retryUnconfirmedClosures()
                    }
                }
            }
        }
    }

    @Test
    fun relayCarriesIdenticalPayloadWithDisabledOrHeldFailureReporting() {
        assertArrayEquals("round-trip with reporting disabled", payload, relayRoundTrip(heldReporting = false))
        assertArrayEquals("round-trip with reporting held", payload, relayRoundTrip(heldReporting = true))
    }

    private fun relayRoundTrip(heldReporting: Boolean): ByteArray {
        val entered = CountDownLatch(1)
        val release = CountDownLatch(1)
        val faults = TransportFailureReporter(sink = {
            if (heldReporting && it.code == TransportCode.PROTECT_REJECTED) {
                entered.countDown()
                latchEvidence.await("release-held-failure-reporter", release, TIMEOUT.toLong(), assertion = false)
            }
        })
        val preparations = AtomicInteger()
        return listener().use { listener ->
            OutboundTransport(failures = faults).use { transport ->
                transport.updateNetwork(socketPolicy {
                    if (preparations.incrementAndGet() == 2) {
                        throw TransportSocketException(TransportCode.PROTECT_REJECTED, TransportCategory.PROTECTION)
                    }
                })
                val relay = HevLoopbackRelay(transport, loopback, maxSessions = 2,
                    failures = faults, flows = FlowObserver.None) { error("Неожиданный отказ слушателя") }
                val echoed = relay.use {
                    peer(relay, listener.localPort).use { first ->
                        assertSocksResult(first, 0)
                        listener.accept().use { origin ->
                            origin.soTimeout = TIMEOUT
                            peer(relay, listener.localPort).use { rejected ->
                                try {
                                    if (heldReporting) latchEvidence.await("enter-held-failure-reporter", entered, TIMEOUT.toLong())
                                    else assertSocksResult(rejected, 5)
                                    first.getOutputStream().write(payload)
                                    val received = origin.getInputStream().readNBytes(payload.size)
                                    assertArrayEquals("outbound relay bytes at synthetic origin (held=$heldReporting)", payload, received)
                                    origin.getOutputStream().write(received)
                                    val response = first.getInputStream().readNBytes(payload.size)
                                    assertArrayEquals("inbound relay bytes at synthetic peer (held=$heldReporting)", payload, response)
                                    println("relay: heldReporting=$heldReporting payloadBytes=${response.size}")
                                    response
                                } finally {
                                    release.countDown()
                                }
                            }
                        }
                    }
                }
                assertTrue(relay.awaitShutdown(TIMEOUT.toLong()))
                assertEquals(0, transport.statistics().activeTcp)
                echoed
            }
        }
    }

    private fun listener() = ServerSocket(0, 4, loopback).apply { soTimeout = TIMEOUT }

    private fun socketPolicy(prepareTcp: () -> Unit) = object : OutboundSocketPolicy {
        override fun prepare(socket: Socket) = prepareTcp()
        override fun prepare(socket: DatagramSocket) = error("Ожидался TCP")
    }

    private fun assertSocketLimit(transport: OutboundTransport, listener: ServerSocket) {
        val error = assertThrows(TransportSocketException::class.java) {
            transport.connectTcp(loopback, listener.localPort).close()
        }
        assertEquals(TransportCode.SOCKET_LIMIT, error.code)
    }

    private fun peer(relay: HevLoopbackRelay, port: Int): Socket {
        val socket = Socket(Proxy.NO_PROXY)
        try {
            socket.soTimeout = TIMEOUT
            socket.connect(InetSocketAddress(loopback, relay.port), TIMEOUT)
            val input = DataInputStream(socket.getInputStream())
            val output = DataOutputStream(socket.getOutputStream())
            output.write(byteArrayOf(5, 1, 2))
            assertArrayEquals(byteArrayOf(5, 2), input.readNBytes(2))
            val password = relay.configSecret.toByteArray(Charsets.US_ASCII)
            output.write(byteArrayOf(1, 8))
            output.write("adaptive".toByteArray(Charsets.US_ASCII))
            output.writeByte(password.size)
            output.write(password)
            assertArrayEquals(byteArrayOf(1, 0), input.readNBytes(2))
            output.write(byteArrayOf(5, 1, 0, 1))
            output.write(loopback.address)
            output.writeShort(port)
            return socket
        } catch (failure: Throwable) {
            socket.use { throw failure }
        }
    }

    private fun assertSocksResult(socket: Socket, status: Int) {
        val reply = socket.getInputStream().readNBytes(10)
        assertEquals(10, reply.size)
        assertEquals(status, reply[1].toInt())
    }

    private companion object {
        const val TIMEOUT = 5_000
    }
}
