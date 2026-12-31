package org.adaptivedpi.android.engine

import java.io.ByteArrayInputStream
import java.net.SocketTimeoutException
import java.util.concurrent.TimeUnit

/** Контроль без сокетов. stdout содержит первичку, stderr — результаты проверок. */
fun main(args: Array<String>) {
    when (args.single()) {
        "relay" -> relayControl()
        "fixture" -> fixtureControl()
        else -> error("Ожидается relay или fixture")
    }
}

private fun relayControl() {
    var now = 100L
    val marks = TimeoutMarks { now }
    val udp = marks.openSession(TimeoutProtocol.UDP)
    val tcp = marks.openSession(TimeoutProtocol.TCP)

    now += 1
    check(runCatching { tcp(TimeoutEvent.UDP_RECEIVE_RETRY) }.exceptionOrNull() is IllegalArgumentException)

    println(udp(TimeoutEvent.UDP_RECEIVE_RETRY))
    println(udp(TimeoutEvent.RELAY_IDLE_REARM))
    now += 1
    println(udp(TimeoutEvent.RELAY_UDP_IDLE))
    println(tcp(TimeoutEvent.RELAY_TCP_IDLE))
    now += 1
    println(udp(TimeoutEvent.STOP))

    // У другого сеанса уже начат кадр. Подставные часы доводят чтение до
    // существующей границы RelayHandshakeInput раньше обращения к input.
    val partial = marks.openSession(TimeoutProtocol.UDP)
    val input = RelayHandshakeInput(
        ByteArrayInputStream(byteArrayOf(42)),
        { error("Просроченный кадр не должен обновлять сокетный таймер") },
        acceptedAt = now,
        nanoTime = { now },
    )
    println(partial(TimeoutEvent.STOP))
    now += TimeUnit.SECONDS.toNanos(5)
    check(runCatching { input.read() }.exceptionOrNull() is SocketTimeoutException)
    println(partial(TimeoutEvent.RELAY_UDP_FRAME))

    now -= 1
    check(runCatching { udp(TimeoutEvent.UDP_RECEIVE_RETRY) }.exceptionOrNull() is IllegalStateException)
    now += 1
    println(tcp(TimeoutEvent.STOP))
    System.err.println("PASS T05-RELAY: две ветки RelayIdle, retry, Stop и поздний кадр; неверный протокол и часы отклонены")
}

private fun fixtureControl() {
    var now = 900L
    val fixture = TimeoutMarks { now }.openSession(TimeoutProtocol.TCP)
    now += 2
    println(fixture(TimeoutEvent.FIXTURE_TCP_IO))
    System.err.println("PASS T05-FIXTURE: отдельные часы, псевдоним и решение синтетического владельца")
}
