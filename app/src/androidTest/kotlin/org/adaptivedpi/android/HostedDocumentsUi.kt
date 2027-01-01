package org.adaptivedpi.android

import android.app.UiAutomation

internal fun UiAutomation.readHostedShellScript(script: String, limit: Int): ByteArray =
    HostedDocumentsUi.readShell(this, script, limit)
