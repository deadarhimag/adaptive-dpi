package org.adaptivedpi.android

import android.app.Application
import android.content.res.Configuration
import android.content.res.Resources
import android.os.Build
import android.widget.Toast
import androidx.core.app.LocaleManagerCompat
import org.adaptivedpi.android.ui.PhoneLanguageResources
import org.adaptivedpi.android.ui.withResourceLocale
import org.adaptivedpi.android.vpn.diagnostics.TransportDiagnostics
import org.adaptivedpi.android.vpn.diagnostics.VpnDiagnostics
import org.adaptivedpi.android.vpn.diagnostics.VpnEventHistory

class AdaptiveDpiApplication : Application() {
    internal val phoneLanguage by lazy { PhoneLanguageResources(baseContext) }

    internal val settings by lazy {
        AppSettings(getSharedPreferences(AppSettings.FILE_NAME, MODE_PRIVATE)) {
            val locale = LocaleManagerCompat.getApplicationLocales(baseContext)[0] ?: phoneLanguage.locale.value
            Toast.makeText(this, withResourceLocale(locale).getString(R.string.theme_save_failed), Toast.LENGTH_LONG).show()
        }
    }

    override fun getResources(): Resources =
        // AppCompat on API 29–32 uses Application resources for its automatic locale.
        if (Build.VERSION.SDK_INT < 33 && baseContext != null) phoneLanguage.resources else super.getResources()

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        phoneLanguage.refresh()
    }

    override fun onCreate() {
        super.onCreate()
        VpnEventHistory.install(this)
        TransportDiagnostics.install(this)
        runCatching { VpnDiagnostics.install(this) }
    }
}
