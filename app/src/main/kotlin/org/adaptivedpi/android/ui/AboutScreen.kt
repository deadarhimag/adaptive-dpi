package org.adaptivedpi.android.ui

import android.widget.Toast
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.res.stringResource
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.adaptivedpi.android.R
import org.adaptivedpi.android.designsystem.AdaptivePanel
import java.io.IOException
import java.io.InputStream

@Composable
internal fun AboutScreen(openNotice: ((NativeNotice) -> InputStream)? = null) {
    val context = LocalContext.current
    val uriHandler = LocalUriHandler.current
    var notice by rememberSaveable { mutableStateOf<NativeNotice?>(null) }
    val info = remember(context) {
        runCatching {
            @Suppress("DEPRECATION")
            context.packageManager.getPackageInfo(context.packageName, 0)
        }.getOrNull()
    }
    val unknown = stringResource(R.string.about_unknown)
    val revision = stringResource(R.string.build_git_revision).takeUnless { it == "unknown" }?.take(12)
    val modified = stringResource(R.string.build_git_modified) == "true"
    val buildNumber = stringResource(R.string.build_number)

    AdaptivePanel {
        Text(stringResource(R.string.app_name), style = MaterialTheme.typography.titleLarge)
        Text(stringResource(R.string.about_version, info?.versionName ?: unknown))
        val versionCode = info?.longVersionCode?.toString() ?: unknown
        Text(stringResource(R.string.about_version_code, versionCode))
        Text(
            if (buildNumber == "local") stringResource(R.string.about_local_build, versionCode)
            else stringResource(R.string.about_build, buildNumber),
        )
        SelectionContainer {
            Text(stringResource(R.string.about_git_commit, revision ?: unknown))
        }
        if (modified) Text(stringResource(R.string.about_local_changes))
        OutlinedButton(
            onClick = {
                runCatching { uriHandler.openUri(PROJECT_URL) }
                    .onFailure { Toast.makeText(context, R.string.about_link_unavailable, Toast.LENGTH_SHORT).show() }
            },
            modifier = Modifier.fillMaxWidth(),
        ) { Text(stringResource(R.string.about_github)) }
    }
    AdaptivePanel {
        Text(stringResource(R.string.about_licenses), style = MaterialTheme.typography.titleMedium)
        LicenseLink(R.string.about_mit, "${PROJECT_URL}/blob/main/LICENSE")
        LicenseLink(R.string.about_androidx, "https://android.googlesource.com/platform/frameworks/support/+/androidx-main/LICENSE.txt")
        LicenseLink(R.string.about_kotlin, "https://github.com/JetBrains/kotlin/blob/v2.3.21/license/LICENSE.txt")
        LicenseLink(R.string.about_coroutines, "https://github.com/Kotlin/kotlinx.coroutines/blob/1.10.2/LICENSE.txt")
        LicenseLink(R.string.about_symbols, "https://github.com/google/material-design-icons/blob/10ecc14790612ca8fd164e3f4ffe9c16fc50d5b7/LICENSE")
        for (item in NativeNotice.entries) {
            OutlinedButton(onClick = { notice = item }, modifier = Modifier.fillMaxWidth()) {
                Text(item.label)
            }
        }
    }
    notice?.let { item ->
        NativeNoticeDialog(
            notice = item,
            openNotice = { openNotice?.invoke(item) ?: context.assets.open(item.assetPath) },
            onDismiss = { notice = null },
        )
    }
}

internal enum class NativeNotice(val label: String, val assetPath: String) {
    Tunnel("hev-socks5-tunnel", "native-licenses/hev-socks5-tunnel.txt"),
    Core("hev-socks5-core", "native-licenses/hev-socks5-core.txt"),
    TaskSystem("hev-task-system", "native-licenses/hev-task-system.txt"),
    Lwip("lwIP", "native-licenses/lwip.txt"),
    Yaml("yaml", "native-licenses/yaml.txt"),
}

@Composable
private fun NativeNoticeDialog(
    notice: NativeNotice,
    openNotice: () -> InputStream,
    onDismiss: () -> Unit,
) {
    val result = produceState<Result<String>?>(initialValue = null, key1 = notice) {
        value = withContext(Dispatchers.IO) {
            try {
                val text = openNotice().bufferedReader(Charsets.UTF_8).use { it.readText() }
                if (text.isBlank()) throw IOException("Empty native notice")
                Result.success(text)
            } catch (error: IOException) {
                Result.failure(error)
            }
        }
    }.value
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(notice.label) },
        text = {
            val text = result?.getOrNull()
            when {
                result == null -> Text(stringResource(R.string.about_notice_loading))
                text == null -> Text(stringResource(R.string.about_notice_unavailable))
                else -> Column(Modifier.verticalScroll(rememberScrollState())) {
                    SelectionContainer { Text(text) }
                }
            }
        },
        confirmButton = {
            TextButton(onClick = onDismiss) { Text(stringResource(R.string.diagnostic_close)) }
        },
    )
}

@Composable
private fun LicenseLink(label: Int, url: String) {
    val context = LocalContext.current
    val uriHandler = LocalUriHandler.current
    OutlinedButton(
        onClick = {
            runCatching { uriHandler.openUri(url) }
                .onFailure { Toast.makeText(context, R.string.about_link_unavailable, Toast.LENGTH_SHORT).show() }
        },
        modifier = Modifier.fillMaxWidth(),
    ) { Text(stringResource(label)) }
}

private const val PROJECT_URL = "https://github.com/deadarhimag/adaptive-dpi"
