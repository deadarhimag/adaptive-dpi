package org.adaptivedpi.android.vpn

internal object RepeatedOriginNative : OriginBackend {
    external override fun arm(epoch: Long, expected: Int, fixture: Int, relay: Int): Boolean
    external override fun armBasic(epoch: Long, fixture: Int, relay: Int): Boolean
    external override fun client(epoch: Long, id: Long, protocol: Int, src: Int, sport: Int, dst: Int, dport: Int): Boolean
    external override fun peer(epoch: Long, peer: Long, command: Int, src: Int, sport: Int, dst: Int, dport: Int): Boolean
    external override fun bindPeer(epoch: Long, peer: Long): Long
    external override fun closed(epoch: Long, client: Long)
    external override fun seal(epoch: Long, clean: Boolean): Boolean
    external override fun sealBasic(epoch: Long, clean: Boolean): Int
}
