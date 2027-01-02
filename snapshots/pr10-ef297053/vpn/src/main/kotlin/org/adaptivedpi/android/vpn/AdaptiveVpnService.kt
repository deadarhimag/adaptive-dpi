package org.adaptivedpi.android.vpn

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.Uri
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.net.VpnService
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.ParcelFileDescriptor
import android.os.SystemClock
import android.util.Log
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import org.adaptivedpi.android.engine.TransportCategory
import org.adaptivedpi.android.engine.TransportCode
import org.adaptivedpi.android.engine.TransportFailure
import org.adaptivedpi.android.engine.TransportOperation
import org.adaptivedpi.android.engine.TransportSite
import org.adaptivedpi.android.engine.TransportSocketException
import org.adaptivedpi.android.engine.TransportSubsystem
import org.adaptivedpi.android.vpn.diagnostics.DiagnosticCode
import org.adaptivedpi.android.vpn.diagnostics.CleanupIssue
import org.adaptivedpi.android.vpn.diagnostics.CleanupStep
import org.adaptivedpi.android.vpn.diagnostics.ExceptionKind
import org.adaptivedpi.android.vpn.diagnostics.KnownFlag
import org.adaptivedpi.android.vpn.diagnostics.TransportDiagnostics
import org.adaptivedpi.android.vpn.diagnostics.TransportSessionDiagnostics
import org.adaptivedpi.android.vpn.diagnostics.VpnDiagnostics
import org.adaptivedpi.android.vpn.diagnostics.VpnEventHistory
import org.adaptivedpi.android.vpn.diagnostics.VpnEventType
import org.adaptivedpi.android.vpn.diagnostics.VpnSnapshot
import org.adaptivedpi.android.vpn.diagnostics.VpnCleanupDetails
import java.io.IOException
import java.net.Inet4Address
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap

class AdaptiveVpnService : VpnService() {
    private var sessionId: String? = null
    private var tunnel: ParcelFileDescriptor? = null
    private var foregroundRequested = false
    private var termination = VpnEvent.ServiceDestroyed
    private var terminationCode: DiagnosticCode? = null
    private var startupNetworkEvidence: VpnStartupNetworkEvidence? = null
    private var stopStartedAt = 0L
    @Volatile
    private var destroyed = false
    private val serviceDestroyed = CompletableDeferred<Unit>()
    private var vpnFlags = VpnSnapshot(VpnState.Idle)
    private var revokedDuringStop = false
    private val cleanupIssues = ConcurrentHashMap<CleanupStep, ExceptionKind>()
    private val slowSteps = ConcurrentHashMap<CleanupStep, Long>()
    @Volatile private var cleanupStep = CleanupStep.StartupDrain to 0L
    private data class Released(
        val details: VpnCleanupDetails,
        val snapshot: TransportSnapshot?,
        val coverage: VpnDiagnosticCoverage? = null,
    )
    private var released: Released? = null
    private val serviceScope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val shutdown = VpnShutdown(
        serviceScope, STOP_DELAY_MILLIS, SystemClock::elapsedRealtime,
        ::releaseResources, ::reportCleanupDelay, ::onCleanupComplete,
    )
    private val stopHandler = Handler(Looper.getMainLooper())
    private var sessionStart: Job? = null
    private var transportPoll: Job? = null
    private var transportStarted = false
    private var activeMarker: UUID? = null
    private var transport: ExperimentalTransport? = null
    private var transportDiagnostics: TransportSessionDiagnostics? = null
    private var closingTransport: ExperimentalTransport? = null
    private val networkCallbacks = VpnCallbackRegistrations<ConnectivityManager.NetworkCallback> {
        connectivity.unregisterNetworkCallback(it)
    }
    private val connectivity by lazy { checkNotNull(getSystemService(ConnectivityManager::class.java)) }
    private var transportReadyAt = 0L
    private var transportConfirmed = false
    private var diagnosticStartAtNanos: Long? = null
    private var diagnosticReadyAtNanos: Long? = null
    private var diagnosticTunInstalled: Boolean? = null
    private var diagnosticShutdownAtNanos: Long? = null
    private var diagnosticNetworkStop: VpnNetworkStopEvidence? = null
    private var diagnosticUserStop = false
    private var trafficConfirmed = false
    private var transportErrorReported = false
    private var pendingNetworkRecheck: (() -> Unit)? = null
    private val refreshTransport = Runnable {
        recheckPhysicalNetwork()
        if (!shutdown.started) transportPoll = serviceScope.launch { inspectTransport() }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (shutdown.started) {
            return START_NOT_STICKY
        }
        val id = intent?.getStringExtra(EXTRA_SESSION_ID)
        when (intent?.action) {
            ACTION_START -> if (sessionId == null) {
                val request = serviceScope.launch(start = CoroutineStart.LAZY) {
                    startSession(id, intent.getStringExtra(EXTRA_TARGET), intent.getStringExtra(EXTRA_APPLICATION))
                }
                sessionStart = request
                request.start()
            }
            ACTION_STOP -> {
                if (id != null) VpnController.stopFromNotification(id)
                if (sessionId == null) stopDeliveredStart(startId)
            }
            else -> if (sessionId == null) stopDeliveredStart(startId)
        }
        return START_NOT_STICKY
    }

    private fun stopDeliveredStart(startId: Int) {
        if (closingTransport?.finished?.isCompleted == false) return
        serviceScope.launch {
            withContext(SESSION_IO) { runCatching { stopSelfResult(startId) } }.onFailure(::recordServiceStopFailure)
        }
    }

    private fun recordCleanupFailure(step: CleanupStep, error: Throwable) {
        cleanupIssues[step] = ExceptionKind.from(error)
        transportDiagnostics?.reporter()?.recordError(LIFECYCLE_STOP, error, fallback = TransportCategory.CLEANUP)
    }

    private fun recordServiceStopFailure(error: Throwable) {
        if (cleanupIssues.containsKey(CleanupStep.ServiceStop)) return
        recordCleanupFailure(CleanupStep.ServiceStop, error)
        reportCleanup(DiagnosticCode.VpnCleanupFailed, sessionId, diagnosticSnapshot(),
            released?.details?.copy(issues = recordedIssues()) ?: pendingCleanup(), error)
    }

    private fun reportCleanup(
        code: DiagnosticCode, id: String?, snapshot: VpnSnapshot, details: VpnCleanupDetails,
        error: Throwable? = null, recordHistory: Boolean = true,
    ) {
        if (recordHistory) VpnEventHistory.record(VpnEventType.StopError, id?.toSessionUuid(), code, snapshot.state)
        Log.w("AdaptiveTun", "${code.name}: ${details.text()}")
        VpnDiagnostics.recordCleanupAsync(code, snapshot, details, error)
    }

    private fun recordedIssues() = cleanupIssues.map { (step, exception) -> CleanupIssue(step, exception) }

    private fun cleanupStage(step: CleanupStep) {
        val now = SystemClock.elapsedRealtime()
        val (previous, since) = cleanupStep
        val elapsed = now - since
        if (since != 0L && elapsed >= SLOW_STEP_MILLIS) slowSteps.merge(previous, elapsed, ::maxOf)
        cleanupStep = step to now
    }

    private fun pendingCleanup(): VpnCleanupDetails {
        val (step, since) = cleanupStep.let {
            if (it.first == CleanupStep.NativeExit) closingTransport?.finalizationStep ?: it else it
        }
        val now = SystemClock.elapsedRealtime()
        val snapshot = released?.details ?: VpnCleanupDetails(
            sessionId?.toSessionUuid(), 0, closingTransport?.tunClosed?.takeIf { it }, null,
            null, null, null, null, recordedIssues(),
        )
        return snapshot.copy(elapsedMillis = (now - stopStartedAt).coerceAtLeast(0), waitingFor = step,
            stepMillis = (now - maxOf(since, stopStartedAt)).coerceAtLeast(0), slowSteps = slowSteps.toMap())
    }

    private suspend fun startSession(id: String?, experimentalTarget: String?, applicationPackage: String?) {
        if (id != null && VpnController.attachService(id) { finishSession(userStop = it) }) {
            sessionId = id
            diagnosticStartAtNanos = SystemClock.elapsedRealtimeNanos()
        }
        var startupStep = VpnStartupStep.FOREGROUND
        var failureCode = DiagnosticCode.ForegroundFailed
        try {
            // Даже устаревший ACTION_START мог прийти через startForegroundService.
            val attachedId = sessionId
            val experiment = experimentalTarget != null || applicationPackage != null
            if (experiment) transportDiagnostics = attachedId?.toSessionUuid()?.let(TransportDiagnostics::newSession)
            if (attachedId != null && VpnController.state.value == VpnState.Stopping) finishSession()
            withContext(SESSION_IO) { showForegroundNotification(attachedId, experiment) }
            if (shutdown.started) return
            if (attachedId == null || VpnController.state.value == VpnState.Stopping) {
                if (attachedId == sessionId) finishSession()
                return
            }
            vpnFlags = withContext(SESSION_IO) {
                VpnSnapshot(VpnState.Idle, systemFlag { isAlwaysOn }, systemFlag { isLockdownEnabled })
            }
            if (shutdown.started) return

            startupStep = VpnStartupStep.PREVIOUS_TRANSPORT
            failureCode = DiagnosticCode.VpnCleanupFailed
            withContext(SESSION_IO) { ExperimentalTransport.requirePreviousTransportReleased() }
            if (shutdown.started) return
            startupStep = VpnStartupStep.TUN_BUILDER
            failureCode = DiagnosticCode.TunnelFailed
            val builder = Builder()
                .setSession(getString(R.string.vpn_service_name))
                .addAddress("192.0.2.1", 32)
            if (applicationPackage != null) {
                failureCode = DiagnosticCode.TransportApplicationUnavailable
                require(experimentalTarget == null && applicationPackage != packageName && ExperimentalApplication.isPackageName(applicationPackage))
                withContext(SESSION_IO) {
                    // Android 14 может принять отсутствующий пакет при заполнении списка VPN.
                    @Suppress("DEPRECATION")
                    packageManager.getApplicationInfo(applicationPackage, 0)
                    builder.addAllowedApplication(applicationPackage)
                }
                failureCode = DiagnosticCode.TunnelFailed
            } else {
                withContext(SESSION_IO) { builder.addAllowedApplication(packageName) }
            }
            if (shutdown.started) return
            if (experimentalTarget == null && applicationPackage == null) {
                builder.addAddress("2001:db8::1", 128)
            } else {
                val startupReference = TransportTestHooks.takeFixtureStartupDefault(attachedId)
                val target = experimentalTarget?.let { ExperimentalTarget.parse(it) ?: throw IOException("Недопустимый тестовый адрес.") }
                startupStep = VpnStartupStep.PHYSICAL_NETWORK
                val available = withContext(SESSION_IO) { awaitPhysicalNetwork(startupReference) }
                if (shutdown.started) return
                val selection = available
                    ?: throw TransportSocketException(TransportCode.NO_PHYSICAL_NETWORK, TransportCategory.UNREACHABLE)
                val networkContext = VpnController.selectNetwork(attachedId) ?: return
                requireCurrentStartupFallback(selection)
                val physical = selection.network
                startupStep = VpnStartupStep.NETWORK_CONFIGURATION
                builder.setMtu(1280).setUnderlyingNetworks(arrayOf(physical))
                if (target != null) {
                    builder.addRoute(target, 32)
                } else {
                    failureCode = DiagnosticCode.TransportIpv4Unavailable
                    val link = withContext(SESSION_IO) { connectivity.getLinkProperties(physical) }
                    val dns = link?.dnsServers.orEmpty().filterIsInstance<Inet4Address>()
                        .filterNot { it.isLoopbackAddress || it.isAnyLocalAddress || it.isMulticastAddress }
                    if (link?.linkAddresses?.any { it.address is Inet4Address } != true || dns.isEmpty()) {
                        throw TransportSocketException(TransportCode.IPV4_DNS_UNAVAILABLE, TransportCategory.UNREACHABLE)
                    }
                    builder.addRoute("0.0.0.0", 0).setMetered(false)
                    dns.forEach { builder.addDnsServer(it) }
                    failureCode = DiagnosticCode.TunnelFailed
                }
                startupStep = VpnStartupStep.TUN_ESTABLISH
                val descriptor = establishTunnel(builder, selection) ?: return
                VpnController.transportTunCreated(attachedId)
                transportDiagnostics?.stateChanged(VpnState.TransportStarting)
                if (applicationPackage != null) recordTransportEvent(VpnEventType.ApplicationRoutesConfigured)
                activeMarker = VpnDiagnostics.markActive(diagnosticSnapshot(), attachedId.toSessionUuid())
                startupStep = VpnStartupStep.ENGINE_START
                failureCode = DiagnosticCode.EngineFailed
                recordTransportEvent(VpnEventType.TransportInitializing)
                val started = withContext(SESSION_IO) {
                    ExperimentalTransport(this@AdaptiveVpnService, physical, target, descriptor, checkNotNull(transportDiagnostics)) {
                        mainExecutor.execute { failTransport(attachedId) }
                    }
                }
                transport = started
                tunnel = null // Дескриптор закрывает рабочий поток после выхода HEV.
                if (shutdown.started) return
                transportReadyAt = SystemClock.elapsedRealtime() + 5_000
                withContext(SESSION_IO) {
                    TransportTestHooks.beforeStartupRecheck(attachedId.toSessionUuid())
                    requireCurrentStartupFallback(selection, established = true)
                    started.start { failed ->
                        if (failed) mainExecutor.execute { failTransport(attachedId) }
                    }
                    // Cleanup waits for sessionStart before reading worker ownership.
                    transportStarted = true
                    if (target != null) TransportTestHooks.fixtureRouteStarted(this@AdaptiveVpnService, physical)
                    watchPhysicalNetwork(networkContext, selection)
                }
                if (!shutdown.started) stopHandler.post(refreshTransport)
                return
            }

            startupStep = VpnStartupStep.TUN_ESTABLISH
            establishTunnel(builder) ?: return
            activeMarker = VpnDiagnostics.markActive(diagnosticSnapshot(VpnState.TestSessionRunning), attachedId.toSessionUuid())
            VpnController.serviceStarted(attachedId)
        } catch (exception: CancellationException) {
            throw exception
        } catch (exception: Exception) {
            recordTransportStartFailure(startupStep, failureCode, exception)
            finishSession(VpnEvent.ServiceFailed, failureCode.takeIf { sessionId != null }, exception)
        } catch (error: LinkageError) {
            recordTransportStartFailure(startupStep, DiagnosticCode.EngineFailed, error)
            finishSession(VpnEvent.ServiceFailed, DiagnosticCode.EngineFailed, error)
        }
    }

    private suspend fun establishTunnel(
        builder: Builder,
        selection: StartupPhysicalNetwork? = null,
    ): ParcelFileDescriptor? {
        // Android проверяет право при establish(). Повторный prepare здесь мог бы сменить VPN,
        // выбранный пользователем между запуском службы и созданием TUN.
        if (shutdown.started) return null
        tunnel = withContext(SESSION_IO) {
            selection?.let { requireCurrentStartupFallback(it) }
            builder.establish()
        }
        diagnosticTunInstalled = tunnel != null
        if (shutdown.started) return null // Владелец очистки дождётся выхода задачи запуска.
        if (tunnel == null) {
            transportDiagnostics?.reporter()?.record(TransportFailure(
                TUN_INIT, TransportCategory.CANCELLED, TransportCode.VPN_PERMISSION_REVOKED,
            ))
            finishSession(VpnEvent.ConsentRevoked)
        }
        return tunnel
    }

    private suspend fun awaitPhysicalNetwork(reference: Network?): StartupPhysicalNetwork? {
        // После переключения Android может ещё не вернуть физическую сеть по умолчанию.
        var lastDefault = VpnDefaultNetworkState.ABSENT
        var fallback = VpnFallbackObservation()
        var firstRead: StartupNetworkRead<Network>? = null
        var lastRead: StartupNetworkRead<Network>? = null
        fun startupNetwork(): StartupPhysicalNetwork? {
            fallback = VpnFallbackObservation()
            val network = connectivity.activeNetwork
            val capabilities = network?.let(connectivity::getNetworkCapabilities)
            lastDefault = when {
                network == null -> VpnDefaultNetworkState.ABSENT
                capabilities == null -> VpnDefaultNetworkState.CAPABILITIES_UNAVAILABLE
                capabilities.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN) -> VpnDefaultNetworkState.NOT_VPN
                capabilities.hasTransport(NetworkCapabilities.TRANSPORT_VPN) -> VpnDefaultNetworkState.VPN
                else -> VpnDefaultNetworkState.NOT_VPN_MISSING
            }
            val selected = when (lastDefault) {
                VpnDefaultNetworkState.NOT_VPN -> network?.let { StartupPhysicalNetwork(it) }
                VpnDefaultNetworkState.VPN -> network?.let { vpn ->
                    physicalBehindVpn(vpn, fallback)?.let { StartupPhysicalNetwork(it, vpn) }
                }
                else -> null
            }
            val read = StartupNetworkRead(network, lastDefault, fallback.policy, fallback.candidate, fallback.observedCandidates)
            if (firstRead == null) firstRead = read
            lastRead = read
            return selected
        }

        val physical = startupNetwork() ?: withTimeoutOrNull(3_000) {
            var candidate = startupNetwork()
            while (candidate == null && !shutdown.started) {
                delay(100)
                candidate = startupNetwork()
            }
            candidate
        }
        if (physical == null && !shutdown.started) {
            val window = firstRead?.let { first -> lastRead?.let { last -> startupNetworkWindow(first, last, reference) } }
            startupNetworkEvidence = VpnStartupNetworkEvidence(
                lastDefault, visibleNonVpnNetworks(), fallback.policy, fallback.candidate, window,
            )
        }
        if (!shutdown.started && lastDefault == VpnDefaultNetworkState.VPN) {
            runCatching {
                val outcome = if (physical == null) "UNSELECTED" else "SELECTED"
                Log.i("AdaptiveVpnStartup",
                    "VPN_STARTUP_FALLBACK_V1 outcome=$outcome policy=${fallback.policy.name} candidate=${fallback.candidate.name}")
            }
        }
        return physical
    }

    @Suppress("DEPRECATION")
    private fun physicalBehindVpn(vpnDefault: Network, observation: VpnFallbackObservation): Network? {
        return try {
            if (!canSelectBehindDefaultVpn(vpnDefault, observation)) return null
            val observedCandidates = mutableSetOf<Network>()
            observation.observedCandidates = observedCandidates
            selectPhysicalBehindVpn(
                vpnDefault,
                connectivity.allNetworks.asIterable(),
                isPhysical = {
                    val physical = connectivity.getNetworkCapabilities(it)?.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN)
                    if (physical == true) observedCandidates.add(it)
                    physical
                },
                currentDefault = {
                    val current = connectivity.activeNetwork
                    val checked = current?.takeIf { canSelectBehindDefaultVpn(it, observation) }
                    if (current != vpnDefault) observation.policy = VpnFallbackPolicy.DEFAULT_CHANGED
                    checked
                },
                observe = { observation.candidate = it },
            )
        } catch (_: SecurityException) {
            if (observation.policy == VpnFallbackPolicy.NOT_CHECKED) {
                observation.policy = VpnFallbackPolicy.OWNER_UNAVAILABLE
            } else {
                observation.candidate = VpnFallbackCandidate.CAPABILITIES_UNAVAILABLE
            }
            null
        }
    }

    private fun canSelectBehindDefaultVpn(network: Network, observation: VpnFallbackObservation): Boolean =
        canSelectBehindDefaultVpn(connectivity.getNetworkCapabilities(network), observation)

    private fun canSelectBehindDefaultVpn(capabilities: NetworkCapabilities?, observation: VpnFallbackObservation): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R || capabilities == null) {
            observation.policy = VpnFallbackPolicy.OWNER_UNAVAILABLE
            return false
        }
        if (!capabilities.hasTransport(NetworkCapabilities.TRANSPORT_VPN) ||
            capabilities.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN)
        ) {
            observation.policy = VpnFallbackPolicy.DEFAULT_CHANGED
            return false
        }
        if (capabilities.ownerUid != applicationInfo.uid) {
            observation.policy = VpnFallbackPolicy.FOREIGN_OR_HIDDEN_OWNER
            return false
        }
        val alwaysOn = systemFlag { isAlwaysOn }
        val lockdown = systemFlag { isLockdownEnabled }
        val allowed = allowsVpnStartupFallback(alwaysOn, lockdown)
        observation.policy = when {
            allowed -> VpnFallbackPolicy.OWN_UNMANAGED
            alwaysOn == KnownFlag.Yes || lockdown == KnownFlag.Yes -> VpnFallbackPolicy.MANAGED_OR_LOCKDOWN
            else -> VpnFallbackPolicy.POLICY_UNAVAILABLE
        }
        return allowed
    }

    @Suppress("DEPRECATION")
    private fun visibleNonVpnNetworks(): VpnVisibleNetworkState = runCatching {
        var unknown = false
        for (network in connectivity.allNetworks) {
            val capabilities = connectivity.getNetworkCapabilities(network)
            if (capabilities?.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN) == true) {
                return@runCatching VpnVisibleNetworkState.PRESENT
            }
            if (capabilities == null) unknown = true
        }
        if (unknown) VpnVisibleNetworkState.UNAVAILABLE else VpnVisibleNetworkState.NONE_VISIBLE
    }.getOrDefault(VpnVisibleNetworkState.UNAVAILABLE)

    private fun recordTransportStartFailure(step: VpnStartupStep, code: DiagnosticCode, error: Throwable) {
        val diagnostics = transportDiagnostics ?: return
        TransportTestHooks.startupPrimaryFailure(diagnostics.id, error)
        val reporter = diagnostics.reporter()
        val failure = when (code) {
            DiagnosticCode.EngineFailed -> reporter.classify(HEV_INIT, error, fallback = TransportCategory.HEV_INIT)
            DiagnosticCode.TransportIpv4Unavailable -> reporter.classify(DNS_INIT, error, fallback = TransportCategory.UNREACHABLE)
            DiagnosticCode.TunnelFailed -> reporter.classify(TUN_INIT, error, fallback = TransportCategory.TUN_IO)
            else -> reporter.classify(LIFECYCLE_START, error, fallback = TransportCategory.INTERNAL)
        }
        reporter.record(failure)
        VpnController.publishStartupFailure(
            VpnStartupFailure(
                diagnostics.id, step, code, failure, ExceptionKind.from(error).name,
                startupNetworkEvidence.takeIf { failure.code == TransportCode.NO_PHYSICAL_NETWORK },
            ),
        )
    }

    private fun isPhysical(network: Network): Boolean =
        connectivity.getNetworkCapabilities(network)?.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN) == true

    private fun requireCurrentStartupFallback(selection: StartupPhysicalNetwork, established: Boolean = false) {
        if (!isStartupFallbackCurrent(selection, established)) {
            throw TransportSocketException(TransportCode.NO_PHYSICAL_NETWORK, TransportCategory.UNREACHABLE)
        }
    }

    private fun isStartupFallbackCurrent(selection: StartupPhysicalNetwork, established: Boolean): Boolean {
        val originalVpn = selection.fallbackFrom ?: return true
        return try {
            val current = connectivity.activeNetwork
            isVpnStartupFallbackCurrent(
                originalVpn, selection.network, current, established,
                physicalStillAvailable = { isPhysical(selection.network) },
                ownUnmanagedVpn = { canSelectBehindDefaultVpn(it, VpnFallbackObservation()) },
                unmanagedPolicy = { allowsVpnStartupFallback(systemFlag { isAlwaysOn }, systemFlag { isLockdownEnabled }) },
            )
        } catch (_: SecurityException) {
            false
        }
    }

    private fun watchPhysicalNetwork(context: SelectedNetworkContext, selection: StartupPhysicalNetwork) {
        val vanished = object : ConnectivityManager.NetworkCallback() {
            override fun onLost(network: Network) {
                if (network == selection.network) reconcileActiveNetwork(context, selection, VpnNetworkSignal.SELECTED_LOST_CALLBACK)
            }
        }
        val defaultChanged = object : ConnectivityManager.NetworkCallback() {
            override fun onCapabilitiesChanged(network: Network, capabilities: NetworkCapabilities) {
                reconcileActiveNetwork(context, selection, VpnNetworkSignal.DEFAULT_CAPABILITIES_CALLBACK)
            }

            override fun onLost(network: Network) {
                reconcileActiveNetwork(context, selection, VpnNetworkSignal.DEFAULT_LOST_CALLBACK)
            }
        }
        networkCallbacks.register(vanished) { callback ->
            connectivity.registerNetworkCallback(
                NetworkRequest.Builder().addCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN).build(),
                callback, stopHandler,
            )
        }
        networkCallbacks.register(defaultChanged) { callback ->
            connectivity.registerDefaultNetworkCallback(callback, stopHandler)
        }
        mainExecutor.execute {
            reconcileActiveNetwork(context, selection, VpnNetworkSignal.INITIAL_READBACK)
        }
    }

    private fun reconcileActiveNetwork(
        context: SelectedNetworkContext,
        selection: StartupPhysicalNetwork,
        signal: VpnNetworkSignal,
        rechecked: Boolean = false,
    ) {
        if (context.operationId != sessionId || shutdown.started) return
        VpnController.onSelectedNetworkEvent(context) {
            val read = readActiveNetworkStop(selection, signal, rechecked)
            pendingNetworkRecheck = if (read.uncertain && !rechecked) {
                { reconcileActiveNetwork(context, selection, signal, rechecked = true) }
            } else null
            read.stop?.let { stopForNetwork(context, it) }
        }
    }

    private fun recheckPhysicalNetwork() {
        // Consume once on the existing transport refresh, before issuing another transport poll.
        val pending = pendingNetworkRecheck
        pendingNetworkRecheck = null
        pending?.invoke()
    }

    private data class ActiveNetworkRead(val stop: VpnNetworkStopEvidence? = null, val uncertain: Boolean = false)

    @Suppress("DEPRECATION")
    private fun readActiveNetworkStop(
        selection: StartupPhysicalNetwork,
        signal: VpnNetworkSignal,
        rechecked: Boolean,
    ): ActiveNetworkRead {
        val selected = selection.network
        val usedFallback = selection.fallbackFrom != null
        try {
            val current = connectivity.activeNetwork
            val selectedCapabilities = connectivity.getNetworkCapabilities(selected)
            val availability = when {
                selectedCapabilities?.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN) == true ->
                    VpnSelectedAvailability.AVAILABLE
                selectedCapabilities != null -> VpnSelectedAvailability.LOST
                current != selected && selected !in connectivity.allNetworks -> VpnSelectedAvailability.LOST
                else -> VpnSelectedAvailability.UNKNOWN
            }
            val relation = when (current) {
                selected -> VpnDefaultRelation.SELECTED
                null -> VpnDefaultRelation.ABSENT
                else -> VpnDefaultRelation.OTHER
            }
            val capabilities = if (current == selected) selectedCapabilities else current?.let(connectivity::getNetworkCapabilities)
            val otherPhysical = relation == VpnDefaultRelation.OTHER &&
                capabilities?.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN) == true
            val policy = when {
                !usedFallback -> ActiveFallbackPolicy.NOT_APPLICABLE
                relation == VpnDefaultRelation.SELECTED ->
                    activeFallbackPolicy(systemFlag { isAlwaysOn }, systemFlag { isLockdownEnabled })
                otherPhysical -> ActiveFallbackPolicy.UNKNOWN
                else -> activeDefaultVpnPolicy(capabilities)
            }
            // The callback only triggers a read. Its older Network/capabilities are not a decision input.
            val consistent = connectivity.activeNetwork == current
            val trigger = activeNetworkStopDecision(availability, otherPhysical, policy, consistent)
                ?: return ActiveNetworkRead(uncertain = !consistent || availability == VpnSelectedAvailability.UNKNOWN ||
                    relation == VpnDefaultRelation.ABSENT ||
                    relation == VpnDefaultRelation.OTHER && capabilities == null)
            return ActiveNetworkRead(stop = VpnNetworkStopEvidence(
                trigger, signal, availability.takeIf { consistent } ?: VpnSelectedAvailability.UNKNOWN,
                relation.takeIf { consistent } ?: VpnDefaultRelation.UNKNOWN, usedFallback, consistent, rechecked,
            ))
        } catch (_: SecurityException) {
            return if (usedFallback) ActiveNetworkRead(stop = VpnNetworkStopEvidence(
                VpnNetworkStopTrigger.FALLBACK_UNVERIFIED, signal, VpnSelectedAvailability.UNKNOWN,
                VpnDefaultRelation.UNKNOWN, usedStartupFallback = true, consistentRead = false, rechecked = rechecked,
            )) else ActiveNetworkRead(uncertain = true)
        }
    }

    private fun activeDefaultVpnPolicy(capabilities: NetworkCapabilities?): ActiveFallbackPolicy {
        val observation = VpnFallbackObservation()
        if (canSelectBehindDefaultVpn(capabilities, observation)) return ActiveFallbackPolicy.ALLOWED
        return when (observation.policy) {
            VpnFallbackPolicy.MANAGED_OR_LOCKDOWN, VpnFallbackPolicy.DEFAULT_CHANGED -> ActiveFallbackPolicy.DENIED
            VpnFallbackPolicy.FOREIGN_OR_HIDDEN_OWNER ->
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R && (capabilities?.ownerUid ?: -1) >= 0)
                    ActiveFallbackPolicy.DENIED else ActiveFallbackPolicy.UNKNOWN
            else -> ActiveFallbackPolicy.UNKNOWN
        }
    }

    private fun stopForNetwork(context: SelectedNetworkContext, evidence: VpnNetworkStopEvidence) {
        val (event, code) = when (evidence.trigger) {
            VpnNetworkStopTrigger.SELECTED_LOST -> VpnEventType.TransportNetworkLost to TransportCode.NETWORK_LOST
            VpnNetworkStopTrigger.DEFAULT_CHANGED -> VpnEventType.TransportNetworkChanged to TransportCode.NETWORK_CHANGED
            VpnNetworkStopTrigger.FALLBACK_DENIED ->
                VpnEventType.TransportNetworkFallbackStopped to TransportCode.NETWORK_FALLBACK_DENIED
            VpnNetworkStopTrigger.FALLBACK_UNVERIFIED ->
                VpnEventType.TransportNetworkFallbackStopped to TransportCode.NETWORK_FALLBACK_UNVERIFIED
        }
        val category = when (evidence.trigger) {
            VpnNetworkStopTrigger.SELECTED_LOST -> TransportCategory.UNREACHABLE
            VpnNetworkStopTrigger.DEFAULT_CHANGED -> TransportCategory.CANCELLED
            else -> TransportCategory.PROTECTION
        }
        transportDiagnostics?.reporter()?.record(TransportFailure(LIFECYCLE_STOP, category, code))
        recordTransportEvent(event)
        VpnController.serviceStopping(context.operationId)
        finishSession(networkStop = evidence)
    }

    private suspend fun inspectTransport() {
        val engine = transport ?: return
        val id = sessionId ?: return
        val trackReady = !transportConfirmed
        val request = VpnController.pendingSessionPoll(id)
        val startAt = diagnosticStartAtNanos
        val readyAt = diagnosticReadyAtNanos
        val diagnostics = transportDiagnostics
        var sample: VpnSessionPoll? = null
        val stats = try {
            observeTransportPoll(warnAfterMillis = 5_000, onDelay = {
                if (sessionId == id) {
                    recordTransportEvent(VpnEventType.TransportPollDelayed)
                    Log.w("AdaptiveTun", "Опрос HEV не вернулся за 5 с. Владение ресурсами сохраняется.")
                }
            }) {
                withContext(TRANSPORT_POLL_IO) {
                    val sampleAt = if (request != null) SystemClock.elapsedRealtimeNanos() else null
                    engine.snapshot().also {
                        if (sampleAt != null && startAt != null && readyAt != null) {
                            val failures = if (request?.includeBaselineFailures == true) diagnostics?.baselineFailures() else null
                            sample = VpnSessionPoll(it, startAt, readyAt, sampleAt, diagnostics?.coverage(), failures)
                        }
                        if (it.running && trackReady && !shutdown.started) engine.stateChanged(VpnState.EngineRunning)
                    }
                }
            }
        } catch (error: Exception) {
            if (!shutdown.started) finishSession(VpnEvent.CriticalFailure, DiagnosticCode.EngineFailed, error)
            return
        } catch (error: LinkageError) {
            if (!shutdown.started) finishSession(VpnEvent.CriticalFailure, DiagnosticCode.EngineFailed, error)
            return
        }
        if (shutdown.started || sessionId != id) return
        logConnectionChanges(stats)
        VpnController.updateTransport(stats)
        if (stats.running && !transportConfirmed) {
            transportConfirmed = true
            VpnController.engineConfirmed(id)
            diagnosticReadyAtNanos = SystemClock.elapsedRealtimeNanos()
            recordTransportEvent(VpnEventType.TransportStarted)
        }
        if (request != null) sample?.let { VpnController.finishSessionPoll(request, it) }
        if (stats.transferred && !trafficConfirmed) {
            trafficConfirmed = true
            recordTransportEvent(VpnEventType.TransportTraffic)
        }
        // Общий счётчик отказов включает штатные тайм-ауты и отмены; предупреждение - только по первому неожиданному или неизвестному.
        if (!transportErrorReported && (transportDiagnostics?.problems ?: 0L) > 0L) {
            transportErrorReported = true
            recordTransportEvent(VpnEventType.TransportOperationFailed)
        }
        if (!stats.running && SystemClock.elapsedRealtime() >= transportReadyAt) {
            transportDiagnostics?.reporter()?.record(TransportFailure(HEV_INIT,
                TransportCategory.HEV_INIT, TransportCode.HEV_READY_TIMEOUT))
            failTransport(id)
            return
        }
        stopHandler.postDelayed(refreshTransport, 500)
    }

    private fun logConnectionChanges(stats: TransportSnapshot) {
        if (!stats.applicationMode) return
        val previous = VpnController.transport.value
        if (previous != null && previous.openedTcp == stats.openedTcp && previous.closedTcp == stats.closedTcp &&
            previous.openedUdp == stats.openedUdp && previous.closedUdp == stats.closedUdp) return
        Log.i("AdaptiveTun", "Соединения за сеанс, открыто/закрыто: TCP ${stats.openedTcp}/${stats.closedTcp}, UDP ${stats.openedUdp}/${stats.closedUdp}")
    }

    private fun failTransport(id: String) {
        if (id != sessionId || shutdown.started) return
        finishSession(VpnEvent.CriticalFailure, DiagnosticCode.EngineFailed)
    }

    private fun recordTransportEvent(type: VpnEventType) {
        VpnEventHistory.record(type, sessionId?.toSessionUuid(), state = VpnController.state.value)
    }

    override fun onRevoke() {
        // Android может вызвать отзыв разрешения вне главного потока.
        mainExecutor.execute {
            val id = sessionId ?: return@execute
            if (shutdown.started) {
                if (!revokedDuringStop && termination != VpnEvent.SystemConsentRevoked) {
                    revokedDuringStop = true
                    VpnEventHistory.record(VpnEventType.SystemRevoked, id.toSessionUuid(), state = VpnController.state.value)
                }
            } else {
                transportDiagnostics?.reporter()?.record(TransportFailure(LIFECYCLE_STOP,
                    TransportCategory.CANCELLED, TransportCode.VPN_PERMISSION_REVOKED))
                finishSession(VpnEvent.SystemConsentRevoked)
                VpnRevokedNotice.show(this)
            }
        }
    }

    override fun onDestroy() {
        destroyed = true
        try {
            if (!shutdown.started) {
                if (sessionId != null && VpnController.state.value != VpnState.Stopping) {
                    finishSession(VpnEvent.CriticalFailure, DiagnosticCode.VpnUnexpectedStop)
                } else {
                    finishSession()
                }
            }
        } finally {
            super.onDestroy()
            serviceDestroyed.complete(Unit)
        }
    }

    private fun reportCleanupDelay() {
        val id = sessionId ?: return
        val details = released?.details?.takeIf { serviceDestroyed.isCompleted }
            ?.copy(elapsedMillis = SystemClock.elapsedRealtime() - stopStartedAt) ?: pendingCleanup()
        details.waitingFor?.let { VpnController.cleanupDelayed(id, it.title) }
        reportCleanup(DiagnosticCode.VpnCleanupDelayed, id, diagnosticSnapshot(), details, recordHistory = false)
        val relayTransport = closingTransport
        val step = details.waitingFor
        if (relayTransport != null && step != null) {
            val startedAt = stopStartedAt
            serviceScope.launch(Dispatchers.Default) {
                logRelayShutdown(relayTransport, id, startedAt, "cleanup-delayed", step, includeStacks = step == CleanupStep.RelayWait)
            }
        }
    }

    private fun logRelayShutdown(
        relayTransport: ExperimentalTransport,
        id: String,
        startedAt: Long,
        checkpoint: String,
        step: CleanupStep,
        includeStacks: Boolean,
    ) {
        val elapsed = (SystemClock.elapsedRealtime() - startedAt).coerceAtLeast(0)
        val prefix = "sessionId=$id elapsedMs=$elapsed step=$step checkpoint=$checkpoint"
        try {
            relayTransport.relayShutdownDiagnostics(includeStacks).forEach { Log.i(RELAY_WAIT_TAG, "$prefix $it") }
        } catch (error: Exception) {
            Log.w(RELAY_WAIT_TAG, "$prefix diagnosticError=${error.javaClass.simpleName}")
        }
    }

    private fun observeRelayWait(relayTransport: ExperimentalTransport, id: String, startedAt: Long): Job =
        serviceScope.launch(Dispatchers.Default) {
            for ((checkpoint, atMillis) in RELAY_WAIT_CHECKPOINTS) {
                delay((startedAt + atMillis - SystemClock.elapsedRealtime()).coerceAtLeast(0))
                if (cleanupStep.first != CleanupStep.RelayWait) return@launch
                logRelayShutdown(relayTransport, id, startedAt, checkpoint, CleanupStep.RelayWait, includeStacks = true)
            }
        }

    private fun onCleanupComplete(result: Result<Released>) {
        val completed = result.getOrElse {
            recordCleanupFailure(cleanupStep.first, it)
            Released(pendingCleanup(), null)
        }
        released = null
        val id = sessionId
        sessionId = null
        if (id == null) {
            serviceScope.cancel()
            return
        }
        val snapshot = diagnosticSnapshot()
        val cleanup = completed.details.copy(
            issues = (completed.details.issues + recordedIssues()).distinct(),
            slowSteps = slowSteps.toMap(),
        )
        val cleanupFailed = cleanup.incomplete
        if (result.isSuccess && closingTransport != null) {
            TransportTestHooks.recordS1TerminalCleanup(id, cleanup)
        }
        val failedDuringStop = termination == VpnEvent.ServiceFailed && VpnController.state.value == VpnState.Stopping
        val event = when {
            cleanupFailed -> VpnEvent.CleanupFailed
            failedDuringStop -> VpnEvent.CriticalFailure
            else -> termination
        }
        val code = if (cleanupFailed) DiagnosticCode.VpnCleanupFailed else terminationCode
        transportDiagnostics?.let { diagnostics ->
            val last = VpnController.transport.value?.takeIf { it.sessionId == diagnostics.id }
            val final = (completed.snapshot ?: last?.copy(errors = diagnostics.total, running = false))
                ?.let { it.copy(finalized = it.finalized && !cleanupFailed) }
            final?.let {
                logConnectionChanges(it)
                VpnController.updateTransport(it)
            }
            if (!cleanupFailed) diagnostics.finish()
        }
        if (closingTransport != null) {
            val session = id.toSessionUuid()
            if (cleanup.relay?.terminated == true && cleanup.nativeReleased == true && cleanup.sockets?.confirmed == true) {
                VpnEventHistory.record(VpnEventType.TransportStopped, session, state = snapshot.state)
            }
            if (cleanup.tunClosed == true) VpnEventHistory.record(VpnEventType.TransportTunClosed, session, state = snapshot.state)
        }
        if (!cleanupFailed) activeMarker?.let { VpnDiagnostics.endActive(it) }
        activeMarker = null
        val diagnosticId = id.toSessionUuid()?.takeIf {
            transportDiagnostics?.id == it && VpnController.currentSessionId == it
        }
        VpnController.serviceEnded(id, event, code, released = !cleanupFailed)
        diagnosticId?.let {
            VpnController.publishSessionTerminal(VpnSessionTerminal(
                it, VpnController.state.value, diagnosticShutdownAtNanos, SystemClock.elapsedRealtimeNanos(),
                diagnosticUserStop,
                completed.snapshot?.takeIf { snapshot -> snapshot.sessionId == it }
                    ?.let { snapshot -> snapshot.copy(finalized = snapshot.finalized && !cleanupFailed) },
                completed.snapshot?.finalized, diagnosticTunInstalled, cleanup.tunClosed, code,
                cleanupFailed || cleanup.issues.isNotEmpty(), completed.coverage,
                diagnosticNetworkStop,
            ))
        }
        if (cleanupFailed || cleanup.issues.isNotEmpty()) {
            reportCleanup(DiagnosticCode.VpnCleanupFailed, id, snapshot.copy(state = VpnController.state.value), cleanup,
                error = result.exceptionOrNull(), recordHistory = !cleanupFailed)
        }
        serviceScope.cancel()
    }

    private fun finishSession(
        event: VpnEvent = VpnEvent.ServiceDestroyed,
        code: DiagnosticCode? = null,
        error: Throwable? = null,
        userStop: Boolean = false,
        networkStop: VpnNetworkStopEvidence? = null,
    ) {
        if (shutdown.started) return
        pendingNetworkRecheck = null
        sessionId?.let {
            TransportTestHooks.takeFixtureStartupDefault(it)
            VpnController.clearSelectedNetwork(it)
        }
        termination = event
        terminationCode = code
        stopStartedAt = SystemClock.elapsedRealtime()
        if (diagnosticShutdownAtNanos == null) {
            diagnosticShutdownAtNanos = SystemClock.elapsedRealtimeNanos()
            diagnosticUserStop = userStop
            diagnosticNetworkStop = networkStop
        }
        transport?.stopAcceptingNewConnections()
        cleanupStage(CleanupStep.StartupDrain)
        if (code != null) {
            val snapshot = diagnosticSnapshot()
            val marker = retainActiveMarker()
            VpnDiagnostics.persistCritical(code, error, snapshot, marker)
        }
        if (event != VpnEvent.ServiceFailed) sessionId?.let(VpnController::serviceStopping)
        stopHandler.removeCallbacks(refreshTransport)
        val previous = VpnController.transport.value
        if (previous != null && transportDiagnostics?.id == previous.sessionId) {
            VpnController.updateTransport(previous.copy(running = false))
        }
        shutdown.start()
    }

    private fun retainActiveMarker(): UUID? = activeMarker?.also {
        activeMarker = null
        VpnDiagnostics.endActive(it, keepMarker = true)
    }

    private suspend fun releaseResources(): Released {
        sessionStart?.join()
        sessionStart = null
        TransportTestHooks.fixtureRouteEnded(this)
        val runningTransport = transport
        transport = null
        closingTransport = runningTransport
        val unregisterCallbacks = networkCallbacks.takeCleanup()
        val descriptor = tunnel
        tunnel = null
        val last = VpnController.transport.value?.takeIf { it.sessionId == transportDiagnostics?.id }
        val stopSession = sessionId
        val startedAt = stopStartedAt
        val id = stopSession?.toSessionUuid()
        val started = transportStarted
        val removeForeground = foregroundRequested
        foregroundRequested = false
        var tunClosed: Boolean? = null
        requestStopAndAwaitPoll(transportPoll) {
            withContext(SESSION_IO) {
                if (runningTransport != null) {
                    if (started) runningTransport.stop(::cleanupStage) else {
                        cleanupStage(CleanupStep.NativeExit)
                        runningTransport.abortBeforeStart()
                    }
                    if (stopSession != null) {
                        logRelayShutdown(runningTransport, stopSession, startedAt, "after-close", cleanupStep.first, includeStacks = false)
                    }
                }
            }
            if (transportPoll?.isCompleted == false) cleanupStage(CleanupStep.TransportSnapshot)
        }
        transportPoll = null
        withContext(SESSION_IO) {
            val steps = listOf(
                CleanupStep.TunClose to {
                    descriptor?.let {
                        val fd = it.fileDescriptor
                        try { if (fd.valid()) it.close() } finally { tunClosed = !fd.valid() }
                    }
                    Unit
                },
            )
            releaseVpnResources(::recordCleanupFailure, *steps.map { (step, operation) ->
                step to { cleanupStage(step); operation() }
            }.toTypedArray())
            cleanupStage(CleanupStep.NetworkCallback)
            unregisterCallbacks { recordCleanupFailure(CleanupStep.NetworkCallback, it) }
        }
        if (runningTransport != null) {
            cleanupStage(CleanupStep.NativeExit)
            runningTransport.finished.await()
            withContext(SESSION_IO) {
                runningTransport.awaitWorkerExit()
                cleanupStage(CleanupStep.RelayWait)
                val observer = stopSession?.let { observeRelayWait(runningTransport, it, startedAt) }
                try {
                    runningTransport.awaitRelayRelease()
                } finally {
                    observer?.cancel()
                }
            }
        }
        val resources = withContext(SESSION_IO) {
            cleanupStage(CleanupStep.ForegroundNotification)
            if (removeForeground) runCatching { stopForeground(STOP_FOREGROUND_REMOVE) }
                .onFailure { recordCleanupFailure(CleanupStep.ForegroundNotification, it) }
            cleanupStage(CleanupStep.ServiceStop)
            if (!destroyed) runCatching { stopSelf() }.onFailure { recordCleanupFailure(CleanupStep.ServiceStop, it) }
            cleanupStage(CleanupStep.TransportSnapshot)
            val elapsed = SystemClock.elapsedRealtime() - stopStartedAt
            Released(
                runningTransport?.cleanupDetails(elapsed, recordedIssues())
                    ?: VpnCleanupDetails(id, elapsed, tunClosed, null, null, null, null, null, recordedIssues()),
                runningTransport?.stoppedSnapshot(last),
                transportDiagnostics?.coverage(),
            )
        }
        released = resources
        cleanupStage(CleanupStep.ServiceStop)
        if (!cleanupIssues.containsKey(CleanupStep.ServiceStop)) serviceDestroyed.await()
        return resources.copy(details = resources.details.copy(elapsedMillis = SystemClock.elapsedRealtime() - stopStartedAt))
    }

    private fun diagnosticSnapshot(state: VpnState = VpnController.state.value) = vpnFlags.copy(state = state)

    private fun systemFlag(read: () -> Boolean) = runCatching {
        if (read()) KnownFlag.Yes else KnownFlag.No
    }.getOrDefault(KnownFlag.Unknown)

    private fun showForegroundNotification(id: String?, experiment: Boolean) {
        val manager = checkNotNull(getSystemService(NotificationManager::class.java))
        VpnRevokedNotice.cancel(this)
        manager.createNotificationChannel(
            NotificationChannel(CHANNEL_ID, getString(R.string.vpn_channel_name), NotificationManager.IMPORTANCE_LOW),
        )
        val builder = Notification.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_vpn_notification)
            .setContentTitle(getString(if (experiment) R.string.vpn_notification_experiment_title else R.string.vpn_notification_title))
            .setContentText(getString(if (experiment) R.string.vpn_notification_experiment else R.string.vpn_notification_message))
            .setOngoing(true)
            .setShowWhen(false)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            builder.setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_IMMEDIATE)
        }

        if (id != null) {
            // Extras не участвуют в идентичности PendingIntent. URI разделяет уведомления сеансов.
            val intent = Intent(this, AdaptiveVpnService::class.java)
                .setAction(ACTION_STOP)
                .setData(Uri.fromParts("adaptive-dpi", id, null))
                .putExtra(EXTRA_SESSION_ID, id)
            val stopIntent = PendingIntent.getService(this, 0, intent, PendingIntent.FLAG_IMMUTABLE)
            builder.addAction(Notification.Action.Builder(null, getString(R.string.vpn_notification_stop), stopIntent).build())
        }

        packageManager.getLaunchIntentForPackage(packageName)?.let { launchIntent ->
            builder.setContentIntent(PendingIntent.getActivity(this, 0, launchIntent, PendingIntent.FLAG_IMMUTABLE))
        }

        val notification = builder.build()
        foregroundRequested = true
        val type = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            ServiceInfo.FOREGROUND_SERVICE_TYPE_SYSTEM_EXEMPTED
        } else {
            ServiceInfo.FOREGROUND_SERVICE_TYPE_NONE
        }
        startForeground(NOTIFICATION_ID, notification, type)
    }

    companion object {
        internal const val ACTION_START = "org.adaptivedpi.android.vpn.START"
        internal const val EXTRA_SESSION_ID = "org.adaptivedpi.android.vpn.SESSION_ID"
        internal const val EXTRA_TARGET = "org.adaptivedpi.android.vpn.TARGET"
        internal const val EXTRA_APPLICATION = "org.adaptivedpi.android.vpn.APPLICATION"
        private const val ACTION_STOP = "org.adaptivedpi.android.vpn.STOP"
        private const val CHANNEL_ID = "vpn_session"
        private const val NOTIFICATION_ID = 1
        private const val STOP_DELAY_MILLIS = 4_000L
        private const val SLOW_STEP_MILLIS = 1_000L
        private const val RELAY_WAIT_TAG = "RelayWaitDiag"
        // Последний снимок должен появиться до 20-секундного watchdog инструментального теста.
        private val RELAY_WAIT_CHECKPOINTS = listOf("still-waiting" to 10_000L, "before-test-watchdog" to 19_000L)
        private val SESSION_IO = Dispatchers.IO.limitedParallelism(1)
        private val TRANSPORT_POLL_IO = Dispatchers.IO.limitedParallelism(1)
        private val HEV_INIT = TransportSite(TransportSubsystem.HEV, TransportOperation.INIT)
        private val TUN_INIT = TransportSite(TransportSubsystem.TUN, TransportOperation.INIT)
        private val DNS_INIT = TransportSite(TransportSubsystem.DNS, TransportOperation.INIT)
        private val LIFECYCLE_START = TransportSite(TransportSubsystem.LIFECYCLE, TransportOperation.INIT)
        private val LIFECYCLE_STOP = TransportSite(TransportSubsystem.LIFECYCLE, TransportOperation.STOP)
    }
}

private class VpnFallbackObservation {
    var policy = VpnFallbackPolicy.NOT_CHECKED
    var candidate = VpnFallbackCandidate.NOT_CHECKED
    var observedCandidates: Set<Network> = emptySet()
}

private data class StartupPhysicalNetwork(val network: Network, val fallbackFrom: Network? = null)
