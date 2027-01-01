package org.adaptivedpi.android

import android.accessibilityservice.AccessibilityServiceInfo
import android.app.UiAutomation
import android.os.Bundle
import android.os.ParcelFileDescriptor
import android.os.SystemClock
import android.system.Os
import android.system.OsConstants
import android.system.StructPollfd
import android.view.accessibility.AccessibilityNodeInfo
import java.io.ByteArrayOutputStream
import java.util.Base64
import java.util.UUID

private const val HOSTED_OBSERVATION_MILLIS = 12_000L

internal fun UiAutomation.readHostedShellScript(script: String, limit: Int): ByteArray {
    require(limit > 0)
    val deadline = SystemClock.uptimeMillis() + HOSTED_OBSERVATION_MILLIS
    // UiAutomation on Android 14 tokenizes the command. Send shell syntax through stdin.
    val (stdout, stdin) = executeShellCommandRw("/system/bin/sh")
    return stdout.use { pipe ->
        ParcelFileDescriptor.AutoCloseOutputStream(stdin).use { input ->
            input.write((script + "\n").toByteArray(Charsets.UTF_8))
        }
        val readable = OsConstants.POLLIN or OsConstants.POLLHUP
        val invalid = OsConstants.POLLERR or OsConstants.POLLNVAL
        val event = StructPollfd().apply {
            fd = pipe.fileDescriptor
            events = readable.toShort()
        }
        val events = arrayOf(event)
        val output = ByteArrayOutputStream()
        val buffer = ByteArray(minOf(8192, limit))
        while (output.size() < limit) {
            val remaining = deadline - SystemClock.uptimeMillis()
            check(remaining > 0 && Os.poll(events, remaining.toInt()) > 0) { "Guest shell output timed out" }
            val flags = event.revents.toInt()
            check((flags and invalid) == 0 && (flags and readable) != 0) { "Guest shell output was unavailable" }
            val count = Os.read(pipe.fileDescriptor, buffer, 0, minOf(buffer.size, limit - output.size()))
            if (count == 0) break
            output.write(buffer, 0, count)
        }
        output.toByteArray()
    }
}

/** Drives platform windows on the single disposable CI guest. */
internal class HostedSystemUi(private val automation: UiAutomation) {
    fun enableViewIds() {
        val info = automation.serviceInfo
        info.flags = info.flags or AccessibilityServiceInfo.FLAG_REPORT_VIEW_IDS
        automation.serviceInfo = info
    }

    fun awaitPackage(packages: Set<String>): String =
        await("Expected platform window did not appear") {
            automation.rootInActiveWindow?.packageName?.toString()?.takeIf(packages::contains)
        }

    fun clickLabel(packages: Set<String>, label: String) {
        val item = node(packages, "Expected platform action is missing") {
            it.text?.toString() == label || it.contentDescription?.toString() == label
        }
        click(item, packages)
    }

    fun node(packages: Set<String>, reason: String, matches: (AccessibilityNodeInfo) -> Boolean): AccessibilityNodeInfo =
        await(reason) { find(packages, matches) }

    fun find(packages: Set<String>, matches: (AccessibilityNodeInfo) -> Boolean): AccessibilityNodeInfo? {
        val root = automation.rootInActiveWindow ?: return null
        if (root.packageName?.toString() !in packages) return null
        return descendants(root).firstOrNull {
            it.packageName?.toString() in packages && it.isVisibleToUser && matches(it)
        }
    }

    fun click(item: AccessibilityNodeInfo, packages: Set<String>) {
        val action = generateSequence(item) { it.parent }.take(8).firstOrNull {
            it.packageName?.toString() in packages && it.isEnabled && it.isClickable
        }
        check(action?.performAction(AccessibilityNodeInfo.ACTION_CLICK) == true) { "Platform action did not run" }
    }

    fun backFromPicker(pickers: Set<String>, application: String) {
        awaitPackage(pickers)
        check(automation.performGlobalAction(android.accessibilityservice.AccessibilityService.GLOBAL_ACTION_BACK))
        if (poll(2_000) { automation.rootInActiveWindow?.packageName?.toString()?.takeIf { it == application } } == null) {
            // The first Back may only dismiss the on-screen keyboard.
            awaitPackage(pickers)
            check(automation.performGlobalAction(android.accessibilityservice.AccessibilityService.GLOBAL_ACTION_BACK))
        }
        awaitPackage(setOf(application))
    }

    private fun descendants(root: AccessibilityNodeInfo): Sequence<AccessibilityNodeInfo> = sequence {
        val pending = ArrayDeque<AccessibilityNodeInfo>()
        pending.add(root)
        var visited = 0
        while (pending.isNotEmpty()) {
            check(++visited <= 2048) { "Platform view hierarchy exceeds the bound" }
            val item = pending.removeFirst()
            yield(item)
            for (index in 0 until item.childCount) item.getChild(index)?.let(pending::addLast)
        }
    }

    companion object {
        internal fun <T : Any> await(reason: String, read: () -> T?): T =
            checkNotNull(poll(HOSTED_OBSERVATION_MILLIS, read)) { reason }

        private fun <T : Any> poll(waitMillis: Long, read: () -> T?): T? {
            val deadline = SystemClock.uptimeMillis() + waitMillis
            do {
                read()?.let { return it }
                SystemClock.sleep(100)
            } while (SystemClock.uptimeMillis() < deadline)
            return null
        }
    }
}

/** Real ACTION_CREATE_DOCUMENT UI and read-only inspection of its Downloads output. */
internal class HostedDocumentsUi(
    private val ui: HostedSystemUi,
    private val automation: UiAutomation,
    private val application: String,
) {
    private val pickers = setOf("com.android.documentsui", "com.google.android.documentsui")

    fun prepare(suggestedName: String, outputName: String) {
        check(readDownload(outputName) == null) { "The generated document name already exists" }
        val picker = ui.awaitPackage(pickers)
        val active = setOf(picker)
        val savePanel = "$picker:id/container_save"
        val fileName = ui.node(active, "DocumentsUI filename field did not appear") {
            it.isEditable && within(it, savePanel)
        }
        check(fileName.text?.toString() in setOf(suggestedName, suggestedName.removeSuffix(".txt"))) {
            "DocumentsUI offered an unexpected filename"
        }

        val roots = "$picker:id/roots_list"
        if (ui.find(active) { it.viewIdResourceName == roots } == null) {
            val openRoots = ui.node(active, "DocumentsUI roots button did not appear") {
                it.className == "android.widget.ImageButton" && it.isClickable &&
                    it.contentDescription?.toString() == "Show roots" && within(it, "$picker:id/toolbar")
            }
            ui.click(openRoots, active)
        }
        val downloads = ui.node(active, "DocumentsUI Downloads root did not appear") {
            it.text?.toString() == "Downloads" && within(it, roots)
        }
        ui.click(downloads, active)
        ui.node(active, "DocumentsUI did not enter Downloads") {
            it.text?.toString() == "Downloads" && within(it, "$picker:id/toolbar")
        }
        val field = ui.node(active, "DocumentsUI filename field disappeared") {
            it.isEditable && within(it, savePanel)
        }
        check(field.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, Bundle().apply {
            putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, outputName)
        })) { "DocumentsUI rejected the generated filename" }
        ui.node(active, "DocumentsUI did not display the generated name") {
            it.isEditable && within(it, savePanel) && it.text?.toString() == outputName
        }
    }

    fun save() {
        val picker = ui.awaitPackage(pickers)
        val active = setOf(picker)
        val button = ui.node(active, "DocumentsUI Save button did not appear") {
            it.viewIdResourceName == "android:id/button1" && it.isEnabled && within(it, "$picker:id/container_save")
        }
        ui.click(button, active)
        ui.awaitPackage(setOf(application))
    }

    fun cancel() = ui.backFromPicker(pickers, application)

    fun readDownload(name: String): ByteArray? {
        val path = downloadPath(name)
        val limit = MAX_REPORT_BYTES + 1
        // Encoding keeps the final success marker distinct from every possible report byte.
        val command = "if [ -L '$path' ]; then printf x; " +
            "elif [ -f '$path' ]; then set -o pipefail && printf s && " +
            "head -c $limit '$path' | base64 -w 0 && printf .; " +
            "elif [ ! -e '$path' ]; then printf n; else printf x; fi"
        val raw = automation.readHostedShellScript(command, ((limit + 2) / 3) * 4 + 3)
        return decodeDownload(raw)
    }

    private fun decodeDownload(raw: ByteArray): ByteArray? {
        return when {
            raw.contentEquals(byteArrayOf('n'.code.toByte())) -> null
            raw.size >= 2 && raw.first() == 's'.code.toByte() && raw.last() == '.'.code.toByte() ->
                Base64.getDecoder().decode(raw.copyOfRange(1, raw.lastIndex)).also {
                    check(it.size <= MAX_REPORT_BYTES) { "The guest Downloads read exceeded its limit" }
                }
            else -> error("The guest Downloads read was unavailable or exceeded its limit")
        }
    }

    fun deleteDownload(name: String) {
        val path = downloadPath(name)
        val command = "rm -f -- '$path' && [ ! -e '$path' ] && [ ! -L '$path' ] && printf d"
        val output = automation.readHostedShellScript(command, 2)
        check(output.contentEquals(byteArrayOf('d'.code.toByte()))) { "Guest cleanup was not confirmed" }
        check(readDownload(name) == null) { "The generated document was not removed" }
    }

    private fun downloadPath(name: String): String {
        require(Regex("adaptive-dpi-ci-[0-9a-f]{32}\\.txt").matches(name))
        return "/sdcard/Download/$name"
    }

    private fun within(node: AccessibilityNodeInfo, resource: String): Boolean =
        generateSequence(node) { it.parent }.take(12).any { it.viewIdResourceName == resource }

    companion object {
        const val MAX_REPORT_BYTES = 1_048_576
        fun uniqueName(): String = "adaptive-dpi-ci-${UUID.randomUUID().toString().replace("-", "")}.txt"
    }
}
