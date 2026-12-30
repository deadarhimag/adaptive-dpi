package org.adaptivedpi.android.vpn

import java.net.InetSocketAddress
import java.net.Socket
import java.util.UUID
import java.util.concurrent.CompletableFuture

/** One fixture destination within one test-owned transport session. */
class TcpPrepareTrace internal constructor(
    private val session: UUID,
    private val endpoint: InetSocketAddress,
) {
    private data class State(val stage: TcpPrepareStage, val socket: Socket? = null)

    private var state = State(TcpPrepareStage.UNOBSERVED)

    @Synchronized
    fun stage(): String = state.stage.name

    @Synchronized
    fun completePrepared(socket: Socket, prepared: CompletableFuture<Pair<Socket, Thread>>): Boolean {
        if (state.stage != TcpPrepareStage.HOOK || state.socket !== socket) return false
        if (!prepared.complete(socket to Thread.currentThread())) return false
        state = State(TcpPrepareStage.DELIVERED, socket)
        return true
    }

    @Synchronized
    internal fun begin(session: UUID, endpoint: InetSocketAddress): ((Socket) -> Unit)? {
        if (this.session != session || this.endpoint != endpoint) return null
        if (state.stage != TcpPrepareStage.UNOBSERVED) {
            state = State(TcpPrepareStage.AMBIGUOUS)
            return null
        }
        val request = State(TcpPrepareStage.RELAY_REQUEST)
        state = request
        return { socket ->
            synchronized(this) {
                if (state === request) state = State(TcpPrepareStage.SOCKET_CREATED, socket)
            }
        }
    }

    @Synchronized
    internal fun advance(socket: Socket, stage: TcpPrepareStage) {
        if (state.socket === socket) state = State(stage, socket)
    }
}
