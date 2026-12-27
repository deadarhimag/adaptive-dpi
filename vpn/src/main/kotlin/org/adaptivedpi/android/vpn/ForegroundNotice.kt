package org.adaptivedpi.android.vpn

/** Снимок опубликованного уведомления службы. */
internal data class ForegroundNotice(
    val sessionId: String?,
    val experiment: Boolean,
    val languageTags: String,
    val stopping: Boolean,
) {
    val stopSessionId: String? get() = if (stopping) null else sessionId

    fun updateFor(currentSessionId: String?, stopping: Boolean, languageTags: String): ForegroundNotice? {
        if (sessionId == null || sessionId != currentSessionId || this.stopping) return null
        if (!stopping && this.languageTags == languageTags) return null
        return copy(stopping = stopping, languageTags = languageTags)
    }

    fun shouldPublish(stopDuringPublication: Boolean, visible: () -> Boolean): Boolean =
        (stopping && stopDuringPublication) || visible()

    /** После единственной попытки при Stop снимок больше не участвует в обновлениях языка. */
    fun refresh(
        stopping: Boolean,
        onStopFailure: (Throwable) -> Unit,
        publish: () -> ForegroundNotice?,
    ): ForegroundNotice? {
        val published = runCatching(publish).onFailure {
            if (stopping) onStopFailure(it)
        }.getOrNull()
        return if (stopping) null else published ?: this
    }
}
