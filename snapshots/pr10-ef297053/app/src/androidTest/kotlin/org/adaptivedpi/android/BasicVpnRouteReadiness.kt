package org.adaptivedpi.android

import android.app.Instrumentation
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.RouteInfo
import android.os.Build
import android.os.Looper
import android.os.Process
import java.net.Inet4Address
import java.util.UUID
import org.adaptivedpi.android.vpn.TransportTestHooks
import org.adaptivedpi.android.vpn.TransportSnapshot
import org.adaptivedpi.android.vpn.VpnController

internal enum class BasicVpnReadinessReason {
    BASELINE_UNAVAILABLE, CALLER_UID_MISMATCH, PROCESS_BOUND, OPERATION_NOT_RUNNING,
    TUN_IDENTITY_UNAVAILABLE, DEFAULT_UNAVAILABLE, STALE_NETWORK, DEFAULT_NOT_VPN,
    CAPABILITIES_UNAVAILABLE, OWNER_UNCONFIRMED, FOREIGN_OWNER, LINK_UNAVAILABLE,
    TUN_INTERFACE_MISMATCH, ROUTE_MISMATCH, DEFAULT_CHANGED, READBACK_UNAVAILABLE, DEADLINE_EXPIRED,
}

internal class BasicVpnReadinessEvidence(reason: BasicVpnReadinessReason) :
    Exception("reason=${reason.name}", null, false, false)

internal class BasicVpnRouteDeadline(startNs: Long, timeoutMillis: Int) {
    private val expiresNs = startNs + timeoutMillis * 1_000_000L

    fun remainingMillis(nowNs: Long): Long {
        val remainingNs = expiresNs - nowNs
        return if (remainingNs <= 0) 0 else (remainingNs + 999_999) / 1_000_000
    }
}

internal data class BasicVpnCapabilities(val vpn: Boolean, val ownerUid: Int?)
internal data class BasicVpnLink(val interfaceName: String?, val routesMatch: Boolean)
internal data class BasicVpnTunIdentity(val interfaceName: String, val generation: Any)

internal interface BasicVpnRouteSource<N> {
    fun callerUid(): Int
    fun processBound(): Boolean
    fun operationRunning(): Boolean
    fun tunIdentity(): BasicVpnTunIdentity?
    fun defaultNetwork(): N?
    fun capabilities(network: N): BasicVpnCapabilities?
    fun link(network: N): BasicVpnLink?
}

internal class BasicVpnRouteReadiness<N>(
    private val source: BasicVpnRouteSource<N>,
    private val expectedUid: Int,
    private val excludedNetworks: Set<N>,
) {
    data class Ready<N>(val network: N, val tun: BasicVpnTunIdentity)
    data class Sample<N>(val ready: Ready<N>? = null, val reason: BasicVpnReadinessReason? = null)

    fun sample(expected: Ready<N>? = null): Sample<N> = try {
        read(expected)
    } catch (_: RuntimeException) {
        unavailable(BasicVpnReadinessReason.READBACK_UNAVAILABLE)
    } catch (_: LinkageError) {
        unavailable(BasicVpnReadinessReason.TUN_IDENTITY_UNAVAILABLE)
    }

    private fun unavailable(reason: BasicVpnReadinessReason) = Sample<N>(reason = reason)

    private fun read(expected: Ready<N>?): Sample<N> {
        if (source.callerUid() != expectedUid) return unavailable(BasicVpnReadinessReason.CALLER_UID_MISMATCH)
        if (source.processBound()) return unavailable(BasicVpnReadinessReason.PROCESS_BOUND)
        if (!source.operationRunning()) return unavailable(BasicVpnReadinessReason.OPERATION_NOT_RUNNING)
        val tun = source.tunIdentity() ?: return unavailable(BasicVpnReadinessReason.TUN_IDENTITY_UNAVAILABLE)
        if (expected != null && tun != expected.tun) return unavailable(BasicVpnReadinessReason.TUN_IDENTITY_UNAVAILABLE)
        val network = source.defaultNetwork() ?: return unavailable(BasicVpnReadinessReason.DEFAULT_UNAVAILABLE)
        if (expected != null && network != expected.network) return unavailable(BasicVpnReadinessReason.DEFAULT_CHANGED)
        val capabilities = source.capabilities(network) ?: return unavailable(BasicVpnReadinessReason.CAPABILITIES_UNAVAILABLE)
        if (!capabilities.vpn) return unavailable(BasicVpnReadinessReason.DEFAULT_NOT_VPN)
        val owner = capabilities.ownerUid ?: return unavailable(BasicVpnReadinessReason.OWNER_UNCONFIRMED)
        if (owner != expectedUid) return unavailable(BasicVpnReadinessReason.FOREIGN_OWNER)
        if (network in excludedNetworks) return unavailable(BasicVpnReadinessReason.STALE_NETWORK)
        val link = source.link(network) ?: return unavailable(BasicVpnReadinessReason.LINK_UNAVAILABLE)
        if (link.interfaceName != tun.interfaceName) return unavailable(BasicVpnReadinessReason.TUN_INTERFACE_MISMATCH)
        if (!link.routesMatch) return unavailable(BasicVpnReadinessReason.ROUTE_MISMATCH)
        if (source.tunIdentity() != tun) return unavailable(BasicVpnReadinessReason.TUN_IDENTITY_UNAVAILABLE)
        if (source.defaultNetwork() != network) return unavailable(BasicVpnReadinessReason.DEFAULT_CHANGED)
        if (source.processBound()) return unavailable(BasicVpnReadinessReason.PROCESS_BOUND)
        if (!source.operationRunning()) return unavailable(BasicVpnReadinessReason.OPERATION_NOT_RUNNING)
        return Sample(ready = Ready(network, tun))
    }
}

internal class AndroidBasicVpnRouteSource(
    private val instrumentation: Instrumentation,
    private val connectivity: ConnectivityManager,
    private val operation: UUID,
    private val fixture: Inet4Address,
) : BasicVpnRouteSource<Network> {
    override fun callerUid(): Int = Process.myUid()
    override fun processBound(): Boolean = connectivity.boundNetworkForProcess != null
    override fun operationRunning(): Boolean = runningSnapshot() != null

    fun runningSnapshot(): TransportSnapshot? {
        var current: TransportSnapshot? = null
        val read = Runnable {
            if (VpnController.currentSessionId != operation) return@Runnable
            current = VpnController.transport.value?.takeIf {
                !it.applicationMode && !it.finalized && basicTunSnapshotMatches(it, operation, VpnController.state.value)
            }
        }
        if (Looper.myLooper() == Looper.getMainLooper()) read.run() else instrumentation.runOnMainSync(read)
        return current
    }

    override fun tunIdentity(): BasicVpnTunIdentity? =
        TransportTestHooks.fixtureTunIdentity(operation)?.let { BasicVpnTunIdentity(it.interfaceName, it.generation) }
    override fun defaultNetwork(): Network? = connectivity.activeNetwork

    override fun capabilities(network: Network): BasicVpnCapabilities? {
        val capabilities = connectivity.getNetworkCapabilities(network) ?: return null
        return BasicVpnCapabilities(
            capabilities.hasTransport(NetworkCapabilities.TRANSPORT_VPN),
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) capabilities.ownerUid.takeIf { it >= 0 } else null,
        )
    }

    override fun link(network: Network): BasicVpnLink? {
        val link = connectivity.getLinkProperties(network) ?: return null
        val name = link.interfaceName
        val routes = link.routes.filter { Build.VERSION.SDK_INT < 33 || it.type == RouteInfo.RTN_UNICAST }
        val installed = routes.any {
            it.destination.address == fixture && it.destination.prefixLength == 32 && it.getInterface() == name
        }
        val onlyFixture = routes.all {
            val address = it.destination.address
            address is Inet4Address && it.destination.prefixLength == 32 &&
                (address == fixture || address.address.contentEquals(byteArrayOf(192.toByte(), 0, 2, 1)))
        }
        return BasicVpnLink(name, installed && onlyFixture)
    }
}
