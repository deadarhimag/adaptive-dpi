package org.adaptivedpi.android

import android.view.Window

@Suppress("UNUSED_PARAMETER")
internal inline fun applyAppearanceWindowBars(window: Window, dark: Boolean, enforceNavigationContrast: Boolean, update: () -> Unit) =
    update()
