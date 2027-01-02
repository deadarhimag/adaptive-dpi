package org.adaptivedpi.android

import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.os.Build
import android.os.Process
import java.io.IOException
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.Socket
import java.util.UUID
import org.adaptivedpi.android.vpn.BasicTcpRelay
import org.adaptivedpi.android.vpn.RepeatedOriginHooks
import org.adaptivedpi.android.vpn.TcpPrepareTrace
import org.adaptivedpi.android.vpn.TransportSnapshot
import org.adaptivedpi.android.vpn.TransportTestHooks
import org.adaptivedpi.android.vpn.VpnController
import org.adaptivedpi.android.vpn.VpnState

internal fun basicTunSnapshotMatches(snapshot: TransportSnapshot, operation: UUID, state: VpnState) =
    state == VpnState.EngineRunning && snapshot.sessionId == operation && snapshot.running

internal enum class BasicTcpIngress { PRESENT, NONE, UNKNOWN }
internal enum class BasicTcpPath { MATCHED, NO_MATCH, UNKNOWN }

internal fun basicTcpPath(relay: BasicTcpRelay, ingress: BasicTcpIngress): BasicTcpPath = when {
    relay == BasicTcpRelay.MATCHED && ingress == BasicTcpIngress.PRESENT -> BasicTcpPath.MATCHED
    relay == BasicTcpRelay.NO_JOIN && ingress == BasicTcpIngress.NONE -> BasicTcpPath.NO_MATCH
    else -> BasicTcpPath.UNKNOWN
}

private val prepareStages = setOf(
    "UNOBSERVED", "RELAY_REQUEST", "SOCKET_CREATED", "PHYSICAL_NETWORK", "DESCRIPTOR",
    "PROTECT", "BIND", "HOOK", "DELIVERED", "AMBIGUOUS",
)
private val requestObservations = setOf("NOT_SEEN", "SLOT_BUSY", "REQUEST_SEEN", "AMBIGUOUS")

internal class BasicTcpConnectPathEvidence(
    current: Boolean,
    counts: LongArray?,
    prepare: Pair<String, String>?,
) : Exception(
    "tunIngress=${fixtureTcpIngress(counts.takeIf { current })} " +
        "relayRequest=${prepare?.second?.takeIf { current && it in requestObservations } ?: "UNKNOWN"} " +
        "prepareStage=${prepare?.first?.takeIf { current && it in prepareStages } ?: "UNKNOWN"}",
    null, false, false,
)

private fun fixtureTcpIngress(counts: LongArray?): BasicTcpIngress {
    val count = counts?.takeIf { it.size == 8 }?.first() ?: return BasicTcpIngress.UNKNOWN
    return when {
        count > 0L -> BasicTcpIngress.PRESENT
        count == 0L -> BasicTcpIngress.NONE
        else -> BasicTcpIngress.UNKNOWN
    }
}

internal class BasicTcpWitness(
    private val operation: UUID,
    private val connectivity: ConnectivityManager,
    private val target: InetAddress,
    private val appUid: Int,
) {
    private enum class NetworkChoice { SAME_VPN, OTHER, ABSENT, UNKNOWN }
    private enum class VpnOwner { SAME_UID, OTHER_UID, UNKNOWN }
    private enum class ConfiguredUid { ALLOWED_APP, OTHER_UID, UNKNOWN }
    private data class NetworkFacts(
        val default: NetworkChoice = NetworkChoice.UNKNOWN,
        val bound: NetworkChoice = NetworkChoice.UNKNOWN,
        val owner: VpnOwner = VpnOwner.UNKNOWN,
    )

    private var started = false
    private var token = 0L
    private var armed = false
    private var echo = false
    private var client: Socket? = null
    private var facts = NetworkFacts()
    private var configuredUid = ConfiguredUid.UNKNOWN
    private var ingress = BasicTcpIngress.UNKNOWN
    private var relay = BasicTcpRelay.UNKNOWN
    private var prepareTrace: TcpPrepareTrace? = null
    private var connectFailure: Pair<IOException, BasicTcpConnectFailureObservation>? = null

    private fun runningSnapshot(): TransportSnapshot? {
        val snapshot = VpnController.transport.value ?: return null
        return snapshot.takeIf {
            basicTunSnapshotMatches(it, operation, VpnController.state.value) &&
                VpnController.transport.value?.sessionId == operation
        }
    }

    fun begin(payload: ByteArray) {
        started = true
        val snapshot = runningSnapshot() ?: return
        if (!snapshot.applicationMode) {
            // Fixture mode admits the app package in AdaptiveVpnService before establish().
            configuredUid = if (Process.myUid() == appUid) ConfiguredUid.ALLOWED_APP else ConfiguredUid.OTHER_UID
        }
        facts = runCatching { observeNetworks() }.getOrDefault(NetworkFacts())
        if (runningSnapshot() == null) return
        token = runCatching { TransportTestHooks.beginBasicTcpScope(target.address) }.getOrDefault(0L)
        armed = runCatching { RepeatedOriginHooks.beginBasicTcp(operation, payload) }.getOrDefault(false)
    }

    fun connected(socket: Socket) {
        if (!armed || runningSnapshot() == null) return
        RepeatedOriginHooks.connected(socket, "TCP", 0)
        client = socket
    }

    fun connectStarting() {
        if (runningSnapshot() != null) {
            prepareTrace = TransportTestHooks.observeTcpPrepare(operation, InetSocketAddress(target, 39_052))
        }
    }

    fun connectFinished() {
        takePrepareTrace()
    }

    fun connectFailed(primary: IOException) {
        val observedAtNs = android.os.SystemClock.elapsedRealtimeNanos()
        val running = runningSnapshot() != null
        connectFailure = primary to BasicTcpConnectFailureObservation(observedAtNs, running)
        val counts = finishTunSample()
        val prepare = takePrepareTrace()?.snapshot()
        // The scopes cover the fixture endpoint. Without a verified client tuple
        // they do not prove that the observed packet and request came from this Socket.
        primary.addSuppressed(BasicTcpConnectPathEvidence(running && runningSnapshot() != null, counts, prepare))
    }

    fun connectFailureObservation(primary: Throwable): BasicTcpConnectFailureObservation? =
        connectFailure?.takeIf { it.first === primary }?.second

    private fun takePrepareTrace(): TcpPrepareTrace? {
        val trace = prepareTrace ?: return null
        prepareTrace = null
        TransportTestHooks.endTcpPrepareObservation(trace)
        return trace
    }

    fun verified(socket: Socket) {
        if (!armed || client !== socket || runningSnapshot() == null) return
        RepeatedOriginHooks.verified(socket)
        echo = true
    }

    fun finish() {
        takePrepareTrace()
        val current = echo && runningSnapshot() != null
        val counts = finishTunSample()
        if (armed) {
            val closed = client?.let { runCatching { RepeatedOriginHooks.closed(it) }.isSuccess } ?: false
            relay = RepeatedOriginHooks.finishBasicTcp(operation, current && closed && runningSnapshot() != null)
        }
        if (!current || runningSnapshot() == null) {
            relay = BasicTcpRelay.UNKNOWN
        } else ingress = fixtureTcpIngress(counts)
    }

    private fun finishTunSample(): LongArray? {
        val owner = token
        if (owner == 0L) return null
        token = 0L
        val counts = runCatching { TransportTestHooks.finishTunScope(owner) }.getOrNull()
        if (counts == null) runCatching { TransportTestHooks.cancelTunScope(owner) }
        return counts
    }

    fun attach(primary: Throwable) {
        if (started) primary.addSuppressed(BasicTcpOriginEvidence(
            "path=${basicTcpPath(relay, ingress)} relay=$relay tunIngress=$ingress " +
                "defaultNetwork=${facts.default} boundNetwork=${facts.bound} vpnOwner=${facts.owner} configuredUid=$configuredUid",
        ))
    }

    @Suppress("DEPRECATION")
    private fun observeNetworks(): NetworkFacts {
        val matches = connectivity.allNetworks.mapNotNull { network ->
            val capabilities = connectivity.getNetworkCapabilities(network) ?: return@mapNotNull null
            if (!capabilities.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) return@mapNotNull null
            val routes = connectivity.getLinkProperties(network)?.routes ?: return@mapNotNull null
            if (routes.none { it.destination.address == target && it.destination.prefixLength == 32 }) null
            else network to capabilities
        }
        val (vpn, capabilities) = matches.singleOrNull() ?: return NetworkFacts()
        val ownerUid = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) capabilities.ownerUid else -1
        val owner = when (ownerUid) {
            -1 -> VpnOwner.UNKNOWN
            Process.myUid() -> VpnOwner.SAME_UID
            else -> VpnOwner.OTHER_UID
        }
        return NetworkFacts(choice(connectivity.activeNetwork, vpn), choice(connectivity.boundNetworkForProcess, vpn), owner)
    }

    private fun choice(network: Network?, vpn: Network): NetworkChoice = when (network) {
        null -> NetworkChoice.ABSENT
        vpn -> NetworkChoice.SAME_VPN
        else -> NetworkChoice.OTHER
    }
}

private class BasicTcpOriginEvidence(message: String) : Exception(message, null, false, false)
