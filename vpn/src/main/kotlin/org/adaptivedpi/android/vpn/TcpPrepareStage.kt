package org.adaptivedpi.android.vpn

internal enum class TcpPrepareStage {
    UNOBSERVED, RELAY_REQUEST, SOCKET_CREATED, PHYSICAL_NETWORK, DESCRIPTOR, PROTECT, BIND, HOOK, DELIVERED, AMBIGUOUS,
}
