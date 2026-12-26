package org.adaptivedpi.android.vpn

import android.content.Context
import android.content.res.Configuration
import android.os.LocaleList
import androidx.core.content.ContextCompat
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow

/** Эффективные ресурсы Activity для уведомлений, пока приложение работает в том же процессе. */
object VpnNotificationLanguage {
    private val current = MutableStateFlow<LocaleList?>(null)
    internal val changes = current.asStateFlow()

    fun update(locales: LocaleList) {
        current.value = locales
    }

    internal fun context(context: Context): Context {
        val locales = current.value ?: return ContextCompat.getContextForLanguage(context)
        return context.createConfigurationContext(Configuration().apply { setLocales(locales) })
    }
}
