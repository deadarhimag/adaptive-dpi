package org.adaptivedpi.android.vpn

/** Служба забирает регистрации в очистку после завершения запуска. */
internal class VpnCallbackRegistrations<Callback>(
    private val unregister: (Callback) -> Unit,
) {
    private val registered = mutableListOf<Callback>()

    fun register(callback: Callback, register: (Callback) -> Unit) {
        register(callback)
        registered.add(callback)
    }

    /** Отвязывает регистрации сразу. Снятие выполняется на своём этапе очистки. */
    fun takeCleanup(): (onFailure: (Throwable) -> Unit) -> Unit {
        val callbacks = registered.toList()
        registered.clear()
        return { onFailure ->
            callbacks.forEach { callback ->
                runCatching { unregister(callback) }.onFailure(onFailure)
            }
        }
    }
}
