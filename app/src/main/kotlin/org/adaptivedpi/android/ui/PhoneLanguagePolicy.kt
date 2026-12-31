package org.adaptivedpi.android.ui

import java.util.Locale

internal const val FALLBACK_LANGUAGE = "en"

internal fun primaryPhoneLocale(primary: Locale?, supportedLanguages: Set<String>): Locale =
    primary?.takeIf { it.language in supportedLanguages } ?: Locale.forLanguageTag(FALLBACK_LANGUAGE)
