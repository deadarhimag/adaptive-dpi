package org.adaptivedpi.android

import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Bundle
import android.os.Process
import android.provider.OpenableColumns
import java.security.MessageDigest

/** The system chooser starts this recipient under the AndroidTest package's own UID. */
class HostedDiagnosticShareActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        Thread({
            try {
                receiveAttachment()
            } finally {
                runOnUiThread { finish() }
            }
        }, "hosted-diagnostic-share").start()
    }

    private fun receiveAttachment() {
        val request = intent
        if (request.action != Intent.ACTION_SEND || request.type != "text/plain") return
        val uri = request.getParcelableExtra(Intent.EXTRA_STREAM, Uri::class.java) ?: return
        if (uri.scheme != "content" || uri.authority != "$APP.diagnostic-reports") return
        if (request.flags and Intent.FLAG_GRANT_READ_URI_PERMISSION == 0 ||
            checkUriPermission(uri, Process.myPid(), Process.myUid(), Intent.FLAG_GRANT_READ_URI_PERMISSION) !=
            PackageManager.PERMISSION_GRANTED) return

        val name = contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use {
            if (it.moveToFirst()) it.getString(0) else null
        } ?: return
        if (!Regex("adaptive-dpi-[0-9a-f-]{36}\\.txt").matches(name)) return
        val bytes = contentResolver.openInputStream(uri)?.use { it.readNBytes(HostedDocumentsUi.MAX_REPORT_BYTES + 1) }
            ?: return
        if (bytes.isEmpty() || bytes.size > HostedDocumentsUi.MAX_REPORT_BYTES) return

        sendBroadcast(Intent(RECEIPT).setPackage(APP).apply {
            putExtra("name", name)
            putExtra("digest", hostedReportDigest(bytes))
            putExtra("length", bytes.size)
            putExtra("readerUid", Process.myUid())
        }, PERMISSION)
    }

    companion object {
        const val APP = "org.adaptivedpi.android"
        const val RECEIPT = "org.adaptivedpi.android.test.HOSTED_SHARE_RECEIPT"
        const val PERMISSION = "org.adaptivedpi.android.permission.TRANSPORT_PROBE"
        const val LABEL = "Adaptive DPI CI receiver"
    }
}

internal fun hostedReportDigest(bytes: ByteArray): String =
    MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }
