package org.adaptivedpi.android

import android.os.Bundle
import android.os.Process
import android.os.SystemClock
import androidx.test.platform.app.InstrumentationRegistry
import org.adaptivedpi.android.engine.OutboundSocketPolicy
import org.adaptivedpi.android.engine.OutboundTransport
import org.adaptivedpi.android.engine.TransportCategory
import org.adaptivedpi.android.engine.TransportDirection
import org.adaptivedpi.android.engine.TransportFailure
import org.adaptivedpi.android.engine.TransportFailureReporter
import org.adaptivedpi.android.engine.TransportOperation
import org.adaptivedpi.android.engine.TransportProtocol
import org.adaptivedpi.android.engine.TransportSubsystem
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.DataInputStream
import java.io.IOException
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import java.util.UUID
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

class BlockingAdmissionInstrumentedTest {
    @Test
    fun keepsConnectionAfterInjectedPrepareFailure() {
        val runId = InstrumentationRegistry.getArguments().getString("blockingAdmissionRunId")
        assumeTrue("Требуется явный аргумент blockingAdmissionRunId", runId != null)
        check(UUID.fromString(runId).toString() == runId)
        val captureId = UUID.randomUUID().toString()
        val before = UUID.randomUUID().toString()
        val after = UUID.randomUUID().toString()
        val events = JSONArray()
        val proofs = JSONArray()
        val receipt = JSONObject()
            .put("schema", "blocking-admission-loopback/v1")
            .put("runId", runId)
            .put("captureId", captureId)
            .put("pid", Process.myPid())
            .put("owner", "$captureId/transport")
            .put("buildProvenance", "external-input-required")
            .put("events", events)
            .put("fixtureProofs", proofs)
            .put("status", "INCOMPLETE")

        fun record(kind: String, facts: JSONObject = JSONObject()) {
            events.put(facts.put("kind", kind).put("seq", events.length())
                .put("elapsedRealtimeNanos", SystemClock.elapsedRealtimeNanos()))
        }

        try {
            record("window-open")
            check(before != after)
            val loopback = InetAddress.getByAddress(byteArrayOf(127, 0, 0, 1))
            val fixture = Executors.newSingleThreadExecutor()
            try {
                ServerSocket().use { listener ->
                    listener.bind(InetSocketAddress(loopback, 0))
                    listener.soTimeout = FIXTURE_IO_TIMEOUT_MS
                    val acknowledgements = ArrayBlockingQueue<FixtureProof>(2)
                    val server = fixture.submit {
                        // Один accept. Обе проверки и EOF читаются из одного сокета.
                        listener.accept().use { peer ->
                            val acceptedId = UUID.randomUUID().toString()
                            peer.soTimeout = FIXTURE_IO_TIMEOUT_MS
                            val input = DataInputStream(peer.getInputStream())
                            val output = peer.getOutputStream()
                            for (expected in listOf(before, after)) {
                                val expectedBytes = expected.toByteArray(Charsets.US_ASCII)
                                val received = ByteArray(expectedBytes.size).also { input.readFully(it) }
                                check(received.contentEquals(expectedBytes))
                                output.write(received)
                                output.flush()
                                acknowledgements.add(FixtureProof(acceptedId, peer.port, String(received, Charsets.US_ASCII)))
                            }
                            check(input.read() == -1) { "Ожидался EOF после двух кадров" }
                        }
                    }

                    val attempts = mutableListOf<Socket>()
                    val reported = mutableListOf<TransportFailure>()
                    val injected = IOException("synthetic-policy-prepare")
                    OutboundTransport(failures = TransportFailureReporter(sink = { reported += it })).use { transport ->
                        transport.updateNetwork(object : OutboundSocketPolicy {
                            override fun prepare(socket: Socket) {
                                attempts += socket
                                when (attempts.size) {
                                    1 -> Unit
                                    2 -> throw injected
                                    else -> error("Неожиданная TCP-попытка")
                                }
                            }

                            override fun prepare(socket: DatagramSocket) = error("Неожиданная UDP-попытка")
                        })
                        var acceptedSocket: String? = null
                        transport.connectTcp(loopback, listener.localPort).use { connectionA ->
                            val socketA = attempts.single()
                            record("owner-open", JSONObject().put("attempt", "A"))
                            fun exchange(request: String, token: String) {
                                record("request-start", JSONObject().put("attempt", "A").put("request", request))
                                val received = exchangeEcho(connectionA, token)
                                val fixtureProof = checkNotNull(
                                    acknowledgements.poll(FIXTURE_IO_TIMEOUT_MS.toLong(), TimeUnit.MILLISECONDS),
                                ) { "Нет подтверждения фикстуры для $request" }
                                check(fixtureProof.peerPort == socketA.localPort && fixtureProof.token == token)
                                check(acceptedSocket == null || acceptedSocket == fixtureProof.acceptedSocket)
                                acceptedSocket = fixtureProof.acceptedSocket
                                proofs.put(JSONObject().put("acceptedSocket", fixtureProof.acceptedSocket)
                                    .put("request", request).put("payload", fixtureProof.token))
                                record("exchange", JSONObject().put("attempt", "A").put("request", request)
                                    .put("acceptedSocket", fixtureProof.acceptedSocket).put("payload", received))
                            }

                            exchange("before", before)
                            record("admission-start", JSONObject().put("attempt", "B"))
                            try {
                                transport.connectTcp(loopback, listener.localPort).use {
                                    error("Инъекция не вернула отказ")
                                }
                            } catch (error: IOException) {
                                if (error !== injected) throw error
                            }
                            check(attempts.size == 2)
                            val socketB = attempts[1]
                            val failure = reported.single()
                            check(socketB !== socketA && socketB.isClosed && !socketB.isConnected)
                            check(!socketA.isClosed && socketA.isConnected)
                            check(failure.site.subsystem == TransportSubsystem.SOCKET &&
                                failure.site.operation == TransportOperation.INIT &&
                                failure.site.protocol == TransportProtocol.TCP &&
                                failure.site.direction == TransportDirection.CONTROL &&
                                failure.category == TransportCategory.SOCKET_SETUP && failure.errno == null)
                            val afterRefusal = transport.statistics()
                            check(afterRefusal.openedTcp == 1L && afterRefusal.activeTcp == 1 && afterRefusal.pending == 0)
                            record("admission-refused", JSONObject().put("attempt", "B")
                                .put("stage", "SOCKET/INIT/CONTROL").put("source", "injected-policy-prepare")
                                .put("category", failure.category.name).put("exceptionIdentityConfirmed", true)
                                .put("distinctCandidateSocket", true).put("candidateClosed", socketB.isClosed)
                                .put("candidateConnected", socketB.isConnected)
                                .put("openedTcp", afterRefusal.openedTcp).put("activeTcp", afterRefusal.activeTcp)
                                .put("pending", afterRefusal.pending))
                            exchange("after", after)
                        }
                        server.get(FIXTURE_IO_TIMEOUT_MS.toLong(), TimeUnit.MILLISECONDS)
                        check(acknowledgements.isEmpty() && attempts.size == 2 && reported.size == 1)
                        val closed = transport.statistics()
                        check(attempts.first().isClosed && closed.activeTcp == 0 && closed.pending == 0 &&
                            transport.socketClosures().confirmed)
                        record("owner-close", JSONObject().put("attempt", "A").put("fixtureEof", true)
                            .put("acceptedSocket", checkNotNull(acceptedSocket)))
                    }
                }
            } finally {
                fixture.shutdownNow()
            }
            record("window-close")
            receipt.put("status", "COMPLETE")
        } catch (error: Throwable) {
            receipt.put("errorType", error.javaClass.simpleName)
            throw error
        } finally {
            InstrumentationRegistry.getInstrumentation().sendStatus(2, Bundle().apply {
                putString("blockingAdmissionEvidence", receipt.toString())
            })
        }
    }

    private fun exchangeEcho(connection: OutboundTransport.TcpConnection, token: String): String {
        val sent = token.toByteArray(Charsets.US_ASCII)
        val received = ByteArray(sent.size)
        connection.write(sent)
        var offset = 0
        while (offset < received.size) {
            val read = connection.read(received, offset, received.size - offset)
            check(read > 0) { "Неполный echo" }
            offset += read
        }
        check(received.contentEquals(sent))
        return String(received, Charsets.US_ASCII)
    }

    private data class FixtureProof(val acceptedSocket: String, val peerPort: Int, val token: String)

    private companion object {
        const val FIXTURE_IO_TIMEOUT_MS = 20_000
    }
}
