package org.adaptivedpi.android.engine

import java.net.InetSocketAddress
import java.net.Socket

fun interface RepeatedRelayObserver {
    fun payload(peer: Socket, outbound: Any, endpoint: InetSocketAddress, udp: Boolean,
                received: Boolean, bytes: ByteArray, offset: Int, size: Int)
}
