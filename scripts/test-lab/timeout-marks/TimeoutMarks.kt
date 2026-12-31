package org.adaptivedpi.android.engine

internal enum class TimeoutProtocol { TCP, UDP }

internal enum class TimeoutEvent(val owner: Owner, val kind: Kind, val protocol: TimeoutProtocol? = null) {
    RELAY_TCP_IDLE(Owner.RELAY, Kind.EXPIRE, TimeoutProtocol.TCP),
    RELAY_UDP_IDLE(Owner.RELAY, Kind.EXPIRE, TimeoutProtocol.UDP),
    RELAY_UDP_FRAME(Owner.RELAY, Kind.EXPIRE, TimeoutProtocol.UDP),
    RELAY_IDLE_REARM(Owner.RELAY, Kind.WITNESS),
    UDP_RECEIVE_RETRY(Owner.RELAY, Kind.WITNESS, TimeoutProtocol.UDP),
    FIXTURE_TCP_IO(Owner.FIXTURE, Kind.EXPIRE, TimeoutProtocol.TCP),
    STOP(Owner.SCOPE, Kind.STOP);

    enum class Owner { RELAY, FIXTURE, SCOPE }
    enum class Kind(val wire: String) { EXPIRE("expire"), WITNESS("witness"), STOP("stop") }
}

/**
 * Один экземпляр на первичный поток записей с общей монотонной шкалой.
 * Вызывается на границе решения владельца. Возвращает запись без ввода-вывода.
 */
internal class TimeoutMarks(private val nanoTime: () -> Long) {
    private val origin = nanoTime()
    private var sessions = 0L
    private var sequence = 0L
    private var lastTick = 0L

    @Synchronized
    fun openSession(protocol: TimeoutProtocol): (TimeoutEvent) -> String {
        val session = ++sessions
        return { event -> mark(session, protocol, event) }
    }

    @Synchronized
    private fun mark(session: Long, protocol: TimeoutProtocol, event: TimeoutEvent): String {
        require(event.protocol == null || event.protocol == protocol)
        val tick = nanoTime() - origin
        check(tick >= lastTick) { "Монотонная шкала сместилась назад" }
        lastTick = tick
        return """{"owner":"${event.owner.name}","kind":"${event.kind.wire}","type":"${event.name}","session":$session,"protocol":"${protocol.name}","sequence":${++sequence},"tickNanos":$tick}"""
    }
}
