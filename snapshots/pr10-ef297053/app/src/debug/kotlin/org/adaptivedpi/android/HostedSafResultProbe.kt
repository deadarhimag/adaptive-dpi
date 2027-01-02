package org.adaptivedpi.android

import android.content.Intent
import android.os.Build
import android.os.SystemClock
import android.util.Log
import android.widget.Toast
import java.io.File

internal class HostedSafResultProbe private constructor(private val attempt: String, private val birth: Long) {
    fun picker(present: Boolean) {
        event(if (present) "PICKER_PRESENT" else "PICKER_ABSENT")
    }

    fun callback(uriPresent: Boolean) {
        event(if (uriPresent) "CALLBACK_URI" else "CALLBACK_NULL")
    }

    fun handling(accepted: Boolean) {
        event(if (accepted) "HANDLING_ACCEPTED" else "HANDLING_REFUSED")
    }

    fun showingFeedback(toast: Toast, resource: Int) {
        val phase = when (resource) {
            R.string.diagnostic_missing -> "STALE"
            R.string.diagnostic_saved -> "SAVED"
            else -> return
        }
        event("${phase}_FEEDBACK")
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            runCatching {
                toast.addCallback(object : Toast.Callback() {
                    override fun onToastShown() {
                        event("${phase}_TOAST_SHOWN")
                    }
                })
            }
        }
    }

    private fun event(value: String) {
        runCatching {
            val at = SystemClock.elapsedRealtimeNanos()
            Log.i("AdaptiveSafResult", "ADPI_SAF_RESULT_V2 attempt=$attempt birth=$birth at=$at event=$value")
        }
    }

    companion object {
        private val tokenPattern = Regex("[a-f0-9]{32}")

        fun from(intent: Intent?): HostedSafResultProbe? {
            val attempt = runCatching {
                intent?.getStringExtra("org.adaptivedpi.android.test.HOSTED_SAF_RESULT_ATTEMPT")
            }.getOrNull()?.takeIf(tokenPattern::matches) ?: return null
            // The first field following the parenthesized comm is field 3; starttime is field 22.
            val birth = runCatching {
                File("/proc/self/stat").bufferedReader().use { reader ->
                    parseProcessBirth(reader.readLine().orEmpty())
                }
            }.getOrNull() ?: return null
            return HostedSafResultProbe(attempt, birth)
        }

        internal fun parseProcessBirth(stat: String): Long? =
            stat.substringAfterLast(") ", "").split(' ').getOrNull(19)?.toLongOrNull()?.takeIf { it > 0 }
    }
}
