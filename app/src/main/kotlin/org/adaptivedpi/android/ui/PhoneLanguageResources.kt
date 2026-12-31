package org.adaptivedpi.android.ui

import android.content.Context
import android.content.res.Configuration
import android.os.LocaleList
import androidx.core.app.LocaleManagerCompat
import androidx.core.os.LocaleListCompat
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import java.util.Locale

internal fun Context.withResourceLocale(locale: Locale): Context =
    createConfigurationContext(Configuration().apply { setLocales(LocaleList(locale)) })

/** Автоматическая локаль ресурсов. Список языков приложения при этом не меняется. */
internal class PhoneLanguageResources(
    private val base: Context,
    private val systemLocales: () -> LocaleListCompat = { LocaleManagerCompat.getSystemLocales(base) },
) {
    private val languages = languageOptions(base).map { it.locale.language }.toSet()

    private fun readPrimaryLocale(): Locale =
        primaryPhoneLocale(systemLocales().get(0), languages)

    private val currentLocale = MutableStateFlow(readPrimaryLocale())
    val locale = currentLocale.asStateFlow()

    @Volatile
    private var fallbackContext = base.withResourceLocale(currentLocale.value)
    val resources get() = fallbackContext.resources

    fun refresh() {
        val updated = readPrimaryLocale()
        if (updated != currentLocale.value) {
            fallbackContext = base.withResourceLocale(updated)
            currentLocale.value = updated
        }
    }
}
