package org.adaptivedpi.android.vpn

import android.content.Context
import android.content.res.Configuration
import android.os.LocaleList
import androidx.core.content.ContextCompat
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import java.util.Locale

/** Локаль уведомлений от приложения, включая запуск службы до первой Activity. */
object VpnNotificationLanguage {
    private val current = MutableStateFlow<LocaleList?>(null)
    internal val changes = current.asStateFlow()

    @Volatile
    private var localeProvider: (() -> Locale)? = null

    fun install(provider: () -> Locale) {
        localeProvider = provider
    }

    fun refresh(context: Context) {
        current.value = locales(context)
    }

    private fun locales(context: Context): LocaleList =
        localeProvider?.invoke()?.let { LocaleList(it) }
            ?: ContextCompat.getContextForLanguage(context).resources.configuration.locales

    internal fun context(context: Context): Context =
        context.createConfigurationContext(Configuration().apply { setLocales(locales(context)) })
}
