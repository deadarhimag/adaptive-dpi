package org.adaptivedpi.android

import android.content.Intent
import android.widget.Toast

@Suppress("UNUSED_PARAMETER")
internal class HostedSafResultProbe private constructor() {
    fun picker(present: Boolean) = Unit

    fun callback(uriPresent: Boolean) = Unit

    fun handling(accepted: Boolean) = Unit

    fun showingFeedback(toast: Toast, resource: Int) = Unit

    companion object {
        fun from(intent: Intent?): HostedSafResultProbe? = null
    }
}
