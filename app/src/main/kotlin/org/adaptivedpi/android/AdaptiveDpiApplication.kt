package org.adaptivedpi.android

import android.app.Application
import android.content.res.Configuration
import android.content.res.Resources
import android.os.Build
import android.widget.Toast
import androidx.appcompat.app.AppCompatDelegate
import androidx.core.app.LocaleManagerCompat
import org.adaptivedpi.android.ui.PhoneLanguageResources
import org.adaptivedpi.android.ui.withResourceLocale
import org.adaptivedpi.android.vpn.VpnNotificationLanguage
import org.adaptivedpi.android.vpn.diagnostics.TransportDiagnostics
import org.adaptivedpi.android.vpn.diagnostics.VpnDiagnostics
import org.adaptivedpi.android.vpn.diagnostics.VpnEventHistory
import java.util.Locale

class AdaptiveDpiApplication : Application() {
    internal val phoneLanguage by lazy { PhoneLanguageResources(baseContext) }
    @Volatile private var activityLanguageReady = false

    override fun getResources(): Resources =
        // AppCompat на API 29–32 берёт язык автоматического режима из ресурсов Application.
        if (Build.VERSION.SDK_INT < 33 && baseContext != null) phoneLanguage.resources else super.getResources()

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        phoneLanguage.refresh()
        VpnNotificationLanguage.refresh(this)
    }

    private fun userFacingLocale(): Locale {
        val requested = if (Build.VERSION.SDK_INT >= 33 || !activityLanguageReady) {
            LocaleManagerCompat.getApplicationLocales(baseContext)
        } else {
            AppCompatDelegate.getApplicationLocales()
        }
        return requested.get(0) ?: phoneLanguage.locale.value
    }

    internal fun onActivityLanguageReady() {
        activityLanguageReady = true
        VpnNotificationLanguage.refresh(this)
    }

    internal val settings by lazy {
        AppSettings(
            getSharedPreferences(AppSettings.FILE_NAME, MODE_PRIVATE),
            onThemeWriteFailed = {
                val message = withResourceLocale(userFacingLocale()).getString(R.string.theme_save_failed)
                Toast.makeText(this, message, Toast.LENGTH_LONG).show()
            },
        )
    }

    override fun onCreate() {
        super.onCreate()
        VpnNotificationLanguage.install { userFacingLocale() }
        VpnEventHistory.install(this)
        TransportDiagnostics.install(this)
        runCatching { VpnDiagnostics.install(this) }
    }
}
