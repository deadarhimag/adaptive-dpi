package org.adaptivedpi.android.engine

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.adaptivedpi.android.testing.JvmMethodJournal
import org.junit.Test
import org.junit.Rule
import java.io.IOException
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import java.net.SocketException
import java.net.SocketTimeoutException
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference

class OutboundTransportTest {
    @get:Rule(order = Int.MIN_VALUE) val methodJournal = JvmMethodJournal.forEngine()

    private val latchEvidence by lazy {
        JvmMethodEvidence(methodJournal)
    }

    private val loopback = InetAddress.getByAddress(byteArrayOf(127, 0, 0, 1))
    private val localPolicy = object : OutboundSocketPolicy {
        override fun prepare(socket: Socket) {
            assertFalse(socket.isConnected)
            assertFalse(socket.isBound)
        }

        override fun prepare(socket: DatagramSocket) {
            assertFalse(socket.isConnected)
            assertFalse(socket.isBound)
        }
    }

    @Test
    fun stopRejectsNewConnectionsBeforeClosingExistingSockets() {
        transport().use { transport ->
            udpServer().use { peer ->
                transport.connectUdp(loopback, peer.localPort).use {
                    transport.stopAcceptingNewConnections()
                    val error = assertThrows(TransportSocketException::class.java) { transport.connectUdp(loopback, peer.localPort) }
                    assertEquals(TransportCode.SESSION_CANCELLED, error.code)
                    assertEquals(0, transport.statistics().pending)
                    assertEquals(1, transport.statistics().activeUdp)
                }
            }
            assertEquals(0, transport.statistics().activeUdp)
        }
    }

    @Test(timeout = 15_000)
    fun pendingUdpPreparationStaysUnconnectedWhenStopIsAcceptedDuringPreparation() {
        val preparing = CountDownLatch(1)
        val resume = CountDownLatch(1)
        val pendingSocket = AtomicReference<DatagramSocket>()
        val policy = object : OutboundSocketPolicy by localPolicy {
            override fun prepare(socket: DatagramSocket) {
                localPolicy.prepare(socket)
                pendingSocket.set(socket)
                preparing.countDown()
                latchEvidence.await("release-prepared-socket", resume, TIMEOUT.toLong(), assertion = false)
            }
        }
        val executor = Executors.newSingleThreadExecutor()
        try {
            udpServer().use { peer ->
                transport().use { transport ->
                    transport.updateNetwork(policy)
                    val request = executor.submit<TransportSocketException> {
                        assertThrows(TransportSocketException::class.java) { transport.connectUdp(loopback, peer.localPort) }
                    }
                    latchEvidence.await("begin-preparation-before-stop", preparing, 3_000)
                    val socket = checkNotNull(pendingSocket.get())
                    transport.stopAcceptingNewConnections()
                    resume.countDown()

                    val error = request.get(TIMEOUT.toLong(), TimeUnit.MILLISECONDS)
                    assertEquals(TransportCode.SESSION_CANCELLED, error.code)
                    assertEquals(TransportCategory.CANCELLED, error.category)
                    assertFalse("Сокет не должен подключиться после принятого Stop", socket.isConnected)
                    assertTrue(socket.isClosed)
                    assertEquals(0, transport.statistics().pending)
                    assertEquals(0L, transport.statistics().openedUdp)
                }
            }
        } finally {
            resume.countDown()
            executor.shutdownNow()
            assertTrue(executor.awaitTermination(2, TimeUnit.SECONDS))
        }
    }

    @Test(timeout = 15_000)
    fun pendingTcpPreparationCannotConnectAfterStopEvenBeforeBackgroundCleanup() =
        verifyStopDuringTcpPreparation(closeDuringPreparation = false)

    @Test(timeout = 15_000)
    fun backgroundStopClosesPendingTcpWithoutClosingActiveConnections() =
        verifyStopDuringTcpPreparation(closeDuringPreparation = true)

    private fun verifyStopDuringTcpPreparation(closeDuringPreparation: Boolean) {
        val preparing = CountDownLatch(1)
        val resume = CountDownLatch(1)
        val pendingSocket = AtomicReference<Socket>()
        var holdPreparation = false
        val policy = object : OutboundSocketPolicy by localPolicy {
            override fun prepare(socket: Socket) {
                localPolicy.prepare(socket)
                if (!holdPreparation) return
                pendingSocket.set(socket)
                preparing.countDown()
                latchEvidence.await("release-prepared-socket", resume, TIMEOUT.toLong(), assertion = false)
                if (closeDuringPreparation) {
                    // Android-политика оборачивает IOException привязки в ошибку операции BIND.
                    val closed = assertThrows(SocketException::class.java) { socket.soTimeout = TIMEOUT }
                    throw TransportSocketException(TransportCode.UNKNOWN, TransportCategory.SOCKET_SETUP, TransportOperation.BIND, closed)
                }
            }
        }
        val executor = Executors.newSingleThreadExecutor()
        try {
            ServerSocket(0, 1, loopback).use { listener ->
                listener.soTimeout = TIMEOUT
                transport(maxSockets = 2).use { transport ->
                    transport.updateNetwork(policy)
                    val active = transport.connectTcp(loopback, listener.localPort)
                    listener.accept().use { activePeer ->
                        activePeer.soTimeout = TIMEOUT
                        holdPreparation = true
                        val request = executor.submit<TransportSocketException> {
                            assertThrows(TransportSocketException::class.java) {
                                transport.connectTcp(loopback, listener.localPort)
                            }
                        }
                        latchEvidence.await("begin-preparation-before-stop", preparing, 3_000)
                        val socket = checkNotNull(pendingSocket.get())
                        assertFalse(socket.isConnected)
                        assertEquals(1, transport.statistics().pending)

                        transport.stopAcceptingNewConnections()
                        if (closeDuringPreparation) {
                            transport.closePendingTcpConnections()
                            transport.closePendingTcpConnections()
                            assertTrue("Фоновая очистка закрывает сокет до возврата из prepare()", socket.isClosed)
                            assertEquals(0, transport.statistics().pending)
                        }
                        resume.countDown()
                        val error = request.get(TIMEOUT.toLong(), TimeUnit.MILLISECONDS)
                        assertEquals(TransportCode.SESSION_CANCELLED, error.code)
                        assertEquals(TransportCategory.CANCELLED, error.category)
                        if (closeDuringPreparation) assertEquals(TransportOperation.BIND, error.operation)
                        listener.soTimeout = 250
                        assertThrows(SocketTimeoutException::class.java) { listener.accept().use { } }
                        assertFalse(socket.isConnected)
                        assertTrue("Сокет должен быть закрыт уже при отказе операции", socket.isClosed)
                        assertEquals(0, transport.statistics().pending)
                        assertEquals(1, transport.statistics().activeTcp)
                        assertEquals(1L, transport.statistics().openedTcp)
                        assertEquals(SocketCloseSummary(closed = 1), transport.socketClosures())
                        active.write(byteArrayOf(42))
                        assertEquals(42, activePeer.getInputStream().read())
                        transport.close()
                        assertEquals(-1, activePeer.getInputStream().read())
                        assertEquals(0, transport.statistics().activeTcp)
                        assertEquals(SocketCloseSummary(closed = 2), transport.socketClosures())
                    }
                }
            }
        } finally {
            resume.countDown()
            executor.shutdownNow()
            assertTrue(executor.awaitTermination(2, TimeUnit.SECONDS))
        }
    }

    @Test
    fun closingTransportReportsCancelledDatagramReceiveOnce() =
        verifyBlockedReceiveCancellation(TransportCode.SESSION_CANCELLED)

    @Test
    fun closingFlowReportsCancelledDatagramReceiveOnce() =
        verifyBlockedReceiveCancellation(TransportCode.FLOW_CANCELLED)

    private fun verifyBlockedReceiveCancellation(expectedCode: TransportCode) {
        val recorded = mutableListOf<TransportFailure>()
        val transport = OutboundTransport(failures = TransportFailureReporter(sink = recorded::add))
        var worker: Thread? = null
        val executor = Executors.newSingleThreadExecutor { runnable ->
            Thread(runnable).also { worker = it }
        }
        try {
            transport.use {
                lateinit var actualSocket: DatagramSocket
                it.updateNetwork(object : OutboundSocketPolicy by localPolicy {
                    override fun prepare(socket: DatagramSocket) {
                        localPolicy.prepare(socket)
                        actualSocket = socket
                    }
                })
                udpServer().use { peer ->
                    val connection = it.connectUdp(loopback, peer.localPort)
                    val read = executor.submit {
                        assertThrows(SocketException::class.java) { connection.receiveWhileActive(ByteArray(512)) }
                    }
                    val receiver = checkNotNull(worker)
                    val deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(2)
                    fun receiving() = receiver.stackTrace.any {
                        it.className == DatagramSocket::class.java.name && it.methodName == "receive"
                    }
                    while (!receiving() && !read.isDone && System.nanoTime() < deadline) Thread.sleep(1)
                    assertTrue("The datagram socket must be receiving before close", receiving())
                    assertFalse(actualSocket.isClosed)
                    if (expectedCode == TransportCode.SESSION_CANCELLED) it.close() else connection.close()
                    read.get(2, TimeUnit.SECONDS)
                    assertTrue(actualSocket.isClosed)
                    assertEquals(0, it.statistics().activeUdp)
                    assertEquals(1L, it.statistics().openedUdp)
                    assertEquals(1L, it.statistics().closedUdp)
                    assertEquals(1L, it.statistics().failedOperations)
                    val failure = recorded.single()
                    assertEquals(TransportCategory.CANCELLED, failure.category)
                    assertEquals(expectedCode, failure.code)
                    assertEquals(TransportSite(TransportSubsystem.UDP, TransportOperation.RECEIVE,
                        TransportProtocol.UDP, TransportDirection.INBOUND), failure.site)
                    executor.shutdown()
                    assertTrue(executor.awaitTermination(2, TimeUnit.SECONDS))
                }
            }
        } finally {
            executor.shutdownNow()
        }
    }

    @Test
    fun receiveTimeoutWithoutCancellationLeavesTheSocketUsable() {
        val recorded = mutableListOf<TransportFailure>()
        OutboundTransport(readTimeoutMillis = 100, failures = TransportFailureReporter(sink = recorded::add)).use {
            it.updateNetwork(localPolicy)
            udpServer().use { peer ->
                it.connectUdp(loopback, peer.localPort).use { connection ->
                    assertEquals(null, connection.receiveWhileActive(ByteArray(8)))
                    assertTrue(recorded.isEmpty())
                    assertThrows(SocketTimeoutException::class.java) { connection.receive(ByteArray(8)) }
                    assertEquals(TransportCategory.TIMEOUT, recorded.single().category)
                    val data = byteArrayOf(42)
                    connection.send(data)
                    val query = DatagramPacket(ByteArray(8), 8)
                    peer.receive(query)
                    peer.send(DatagramPacket(data, data.size, query.socketAddress))
                    val reply = ByteArray(8)
                    assertEquals(1, connection.receive(reply))
                    assertEquals(data[0], reply[0])
                }
            }
        }
    }

    @Test
    fun tcpCarriesBytesInBothDirectionsAfterPolicyAndPreservesHalfClose() {
        val request = byteArrayOf(0, 12, -1, 42)
        val response = byteArrayOf(42, -1, 12, 0)
        val executor = Executors.newSingleThreadExecutor()
        try {
            ServerSocket(0, 1, loopback).use { listener ->
                listener.soTimeout = TIMEOUT
                val server = executor.submit {
                    listener.accept().use { peer ->
                        peer.soTimeout = TIMEOUT
                        assertArrayEquals(request, peer.getInputStream().readNBytes(request.size))
                        assertEquals(-1, peer.getInputStream().read())
                        peer.getOutputStream().write(response)
                    }
                }
                transport().use { transport ->
                    transport.connectTcp(loopback, listener.localPort).use { connection ->
                        assertEquals(1, transport.statistics().activeTcp)
                        connection.write(request)
                        connection.shutdownOutput()
                        val actual = ByteArray(response.size + 1)
                        var length = 0
                        while (length < actual.size) {
                            val read = connection.read(actual, length)
                            if (read == -1) break
                            length += read
                        }
                        assertArrayEquals(response, actual.copyOf(length))
                    }
                    assertEquals(0, transport.statistics().activeTcp)
                    assertEquals(1L, transport.statistics().openedTcp)
                    assertEquals(1L, transport.statistics().closedTcp)
                    assertEquals(request.size.toLong(), transport.statistics().sentBytes)
                    assertEquals(response.size.toLong(), transport.statistics().receivedBytes)
                    assertEquals(0L, transport.statistics().failedOperations)
                }
                server.get(TIMEOUT.toLong(), TimeUnit.MILLISECONDS)
            }
        } finally {
            executor.shutdownNow()
        }
    }

    @Test
    fun udpForwardsDnsWireBytesToLocalFixtureAndCountsDatagrams() {
        // Один A-запрос example.test с идентификатором 0x1234. Сервер работает только на loopback.
        val query = byteArrayOf(
            0x12, 0x34, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0,
            7, 101, 120, 97, 109, 112, 108, 101, 4, 116, 101, 115, 116, 0, 0, 1, 0, 1,
        )
        val answer = query.copyOf().apply {
            this[2] = 0x81.toByte()
            this[3] = 0x80.toByte()
            this[7] = 1
        } + byteArrayOf(0xc0.toByte(), 12, 0, 1, 0, 1, 0, 0, 0, 60, 0, 4, 192.toByte(), 0, 2, 45)

        udpServer().use { peer ->
            transport().use { transport ->
                transport.connectUdp(loopback, peer.localPort).use { connection ->
                    assertEquals(1, transport.statistics().activeUdp)
                    connection.send(query)
                    val request = DatagramPacket(ByteArray(512), 512)
                    peer.receive(request)
                    assertArrayEquals(query, request.data.copyOf(request.length))
                    peer.send(DatagramPacket(answer, answer.size, request.socketAddress))
                    val buffer = ByteArray(512)
                    assertArrayEquals(answer, buffer.copyOf(connection.receive(buffer)))
                }
                val stats = transport.statistics()
                assertEquals(0, stats.activeUdp)
                assertEquals(1L, stats.openedUdp)
                assertEquals(1L, stats.closedUdp)
                assertEquals(1L, stats.sentDatagrams)
                assertEquals(1L, stats.receivedDatagrams)
                assertEquals(query.size.toLong(), stats.sentBytes)
                assertEquals(answer.size.toLong(), stats.receivedBytes)
            }
        }
    }

    @Test
    fun policyRejectionClosesTcpAndUdpWithoutContactingThePeer() {
        lateinit var tcp: Socket
        lateinit var udp: DatagramSocket
        val rejected = object : OutboundSocketPolicy {
            override fun prepare(socket: Socket) {
                tcp = socket
                throw SocketException("Отказ защиты.")
            }

            override fun prepare(socket: DatagramSocket) {
                udp = socket
                throw SocketException("Отказ защиты.")
            }
        }
        ServerSocket(0, 1, loopback).use { peer ->
            peer.soTimeout = 150
            udpServer().use { udpPeer ->
                udpPeer.soTimeout = 150
                transport().use { transport ->
                    transport.updateNetwork(rejected)
                    assertThrows(SocketException::class.java) { transport.connectTcp(loopback, peer.localPort) }
                    assertThrows(SocketException::class.java) { transport.connectUdp(loopback, udpPeer.localPort) }
                    assertTrue(tcp.isClosed)
                    assertTrue(udp.isClosed)
                    assertEquals(0, transport.statistics().pending)
                    assertEquals(2L, transport.statistics().failedOperations)
                    assertThrows(SocketTimeoutException::class.java) { peer.accept() }
                    assertThrows(SocketTimeoutException::class.java) { udpPeer.receive(DatagramPacket(ByteArray(8), 8)) }
                }
            }
        }
    }

    @Test
    fun networkLossClosesBlockedReadAndRestoredNetworkCanOpenNewFlows() {
        val executor = Executors.newSingleThreadExecutor()
        try {
            udpServer().use { peer ->
                transport().use { transport ->
                    val first = transport.connectUdp(loopback, peer.localPort)
                    val reading = CountDownLatch(1)
                    val pendingRead = executor.submit {
                        reading.countDown()
                        assertThrows(IOException::class.java) { first.receive(ByteArray(64)) }
                    }
                    latchEvidence.await("enter-blocking-read", reading, TIMEOUT.toLong())
                    transport.updateNetwork(null)
                    pendingRead.get(TIMEOUT.toLong(), TimeUnit.MILLISECONDS)
                    assertEquals(0, transport.statistics().activeUdp)
                    assertThrows(SocketException::class.java) { transport.connectUdp(loopback, peer.localPort) }
                    transport.updateNetwork(localPolicy)
                    transport.connectUdp(loopback, peer.localPort).use { restored ->
                        assertEquals(1, transport.statistics().activeUdp)
                        first.close()
                        restored.send(byteArrayOf(7))
                        val packet = DatagramPacket(ByteArray(8), 8)
                        peer.receive(packet)
                        assertArrayEquals(byteArrayOf(7), packet.data.copyOf(packet.length))
                    }
                }
            }
        } finally {
            executor.shutdownNow()
        }
    }

    @Test
    fun inProgressConnectionsConsumeTheSharedBudgetAndAreInvalidatedOnNetworkChange() {
        val preparing = CountDownLatch(1)
        val resume = CountDownLatch(1)
        val blocked = object : OutboundSocketPolicy by localPolicy {
            override fun prepare(socket: Socket) {
                preparing.countDown()
                latchEvidence.await("release-network-policy", resume, TIMEOUT.toLong())
            }
        }
        val executor = Executors.newSingleThreadExecutor()
        try {
            udpServer().use { peer ->
                transport(maxSockets = 1).use { transport ->
                    transport.updateNetwork(blocked)
                    val connection = executor.submit {
                        assertThrows(IOException::class.java) { transport.connectTcp(loopback, peer.localPort) }
                    }
                    latchEvidence.await("enter-network-policy", preparing, TIMEOUT.toLong())
                    assertEquals(1, transport.statistics().pending)
                    assertThrows(SocketException::class.java) { transport.connectUdp(loopback, peer.localPort) }
                    transport.updateNetwork(localPolicy)
                    resume.countDown()
                    connection.get(TIMEOUT.toLong(), TimeUnit.MILLISECONDS)
                    assertEquals(0, transport.statistics().pending)
                    transport.connectUdp(loopback, peer.localPort).use {
                        assertEquals(1, transport.statistics().activeUdp)
                        assertThrows(SocketException::class.java) { transport.connectUdp(loopback, peer.localPort) }
                    }
                }
            }
        } finally {
            resume.countDown()
            executor.shutdownNow()
        }
    }

    @Test
    fun udpRejectsExcessAndTruncationAndCanContinueAfterTheError() {
        udpServer().use { peer ->
            transport().use { transport ->
                transport.connectUdp(loopback, peer.localPort).use { connection ->
                    assertThrows(IllegalArgumentException::class.java) {
                        connection.send(ByteArray(OutboundTransport.MAX_UDP_PAYLOAD + 1))
                    }
                    connection.send(byteArrayOf(1))
                    val packet = DatagramPacket(ByteArray(8), 8)
                    peer.receive(packet)
                    val bytes = byteArrayOf(11, 12, 13)
                    peer.send(DatagramPacket(bytes, bytes.size, packet.socketAddress))
                    assertThrows(SocketException::class.java) { connection.receive(ByteArray(2)) }
                    assertEquals(0L, transport.statistics().receivedDatagrams)
                    peer.send(DatagramPacket(bytes, bytes.size, packet.socketAddress))
                    val buffer = ByteArray(4)
                    assertArrayEquals(bytes, buffer.copyOf(connection.receive(buffer)))
                    assertEquals(1L, transport.statistics().failedOperations)
                }
            }
        }
    }

    @Test
    fun stopIsIdempotentAndANewSessionCanSendAgain() {
        udpServer().use { peer ->
            val stopped = transport()
            val connection = stopped.connectUdp(loopback, peer.localPort)
            stopped.close()
            stopped.close()
            assertEquals(0, stopped.statistics().activeUdp)
            stopped.updateNetwork(localPolicy)
            assertThrows(SocketException::class.java) { stopped.connectUdp(loopback, peer.localPort) }
            assertThrows(IOException::class.java) { connection.send(byteArrayOf(1)) }
            connection.close()

            transport().use { restarted ->
                restarted.connectUdp(loopback, peer.localPort).use { fresh ->
                    fresh.send(byteArrayOf(8))
                    val packet = DatagramPacket(ByteArray(8), 8)
                    peer.receive(packet)
                    assertArrayEquals(byteArrayOf(8), packet.data.copyOf(packet.length))
                }
            }
        }
    }

    private fun transport(maxSockets: Int = 64) =
        OutboundTransport(maxSockets, connectTimeoutMillis = TIMEOUT, readTimeoutMillis = 30_000).apply {
            updateNetwork(localPolicy)
        }

    private fun udpServer() = DatagramSocket(InetSocketAddress(loopback, 0)).apply { soTimeout = TIMEOUT }

    private companion object {
        const val TIMEOUT = 5_000
    }
}
