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
}
