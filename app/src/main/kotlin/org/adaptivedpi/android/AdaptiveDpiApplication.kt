package org.adaptivedpi.android

import android.app.Application
import android.widget.Toast
import androidx.core.content.ContextCompat
import org.adaptivedpi.android.vpn.diagnostics.TransportDiagnostics
import org.adaptivedpi.android.vpn.diagnostics.VpnDiagnostics
import org.adaptivedpi.android.vpn.diagnostics.VpnEventHistory

class AdaptiveDpiApplication : Application() {
    internal val settings by lazy {
        AppSettings(
            getSharedPreferences(AppSettings.FILE_NAME, MODE_PRIVATE),
            onThemeWriteFailed = {
                Toast.makeText(this, ContextCompat.getString(this, R.string.theme_save_failed), Toast.LENGTH_LONG).show()
            },
        )
    }

    override fun onCreate() {
        super.onCreate()
        VpnEventHistory.install(this)
        TransportDiagnostics.install(this)
        runCatching { VpnDiagnostics.install(this) }
    }
}
