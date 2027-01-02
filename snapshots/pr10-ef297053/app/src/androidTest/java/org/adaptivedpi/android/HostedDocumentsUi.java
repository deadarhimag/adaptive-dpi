package org.adaptivedpi.android;

import static org.adaptivedpi.android.HostedSystemUi.require;
import static org.adaptivedpi.android.HostedSystemUi.text;

import android.app.UiAutomation;
import android.os.Bundle;
import android.os.ParcelFileDescriptor;
import android.os.SystemClock;
import android.system.ErrnoException;
import android.system.Os;
import android.system.OsConstants;
import android.system.StructPollfd;
import android.view.accessibility.AccessibilityNodeInfo;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.Base64;
import java.util.Collections;
import java.util.HashSet;
import java.util.Set;
import java.util.UUID;
import java.util.function.Predicate;

/** Real ACTION_CREATE_DOCUMENT UI and bounded inspection of its Downloads output. */
final class HostedDocumentsUi {
    static final int MAX_REPORT_BYTES = 1_048_576;
    private static final Set<String> PICKERS = new HashSet<>(
            Arrays.asList("com.android.documentsui", "com.google.android.documentsui"));

    private final HostedSystemUi ui;
    private final UiAutomation automation;
    private final String application;

    HostedDocumentsUi(HostedSystemUi ui, UiAutomation automation, String application) {
        this.ui = ui;
        this.automation = automation;
        this.application = application;
    }

    void prepare(String suggestedName, String outputName) {
        require(readDownload(outputName) == null, "The generated document name already exists");
        String picker = ui.awaitPackage(PICKERS);
        Set<String> active = Collections.singleton(picker);
        String savePanel = picker + ":id/container_save";
        AccessibilityNodeInfo fileName = ui.node(active, "DocumentsUI filename field did not appear",
                item -> item.isEditable() && within(item, savePanel));
        String offered = text(fileName.getText());
        String withoutSuffix = suggestedName.endsWith(".txt")
                ? suggestedName.substring(0, suggestedName.length() - 4) : suggestedName;
        require(offered.equals(suggestedName) || offered.equals(withoutSuffix),
                "DocumentsUI offered an unexpected filename");

        String roots = picker + ":id/roots_list";
        String toolbar = picker + ":id/toolbar";
        if (ui.find(active, item -> roots.equals(item.getViewIdResourceName())) == null) {
            AccessibilityNodeInfo openRoots = ui.node(active, "DocumentsUI roots button did not appear",
                    item -> "android.widget.ImageButton".contentEquals(text(item.getClassName()))
                            && item.isClickable() && "Show roots".equals(text(item.getContentDescription()))
                            && within(item, toolbar));
            ui.click(openRoots, active);
        }
        Predicate<AccessibilityNodeInfo> downloadsRoot =
                item -> "Downloads".equals(text(item.getText())) && within(item, roots);
        AccessibilityNodeInfo downloads = ui.node(active, "DocumentsUI Downloads root did not appear", downloadsRoot);
        ui.clickDownloadsRoot(downloads, active, downloadsRoot);
        ui.node(active, "DocumentsUI did not enter Downloads",
                item -> "Downloads".equals(text(item.getText())) && within(item, toolbar));
        AccessibilityNodeInfo field = ui.node(active, "DocumentsUI filename field disappeared",
                item -> item.isEditable() && within(item, savePanel));
        Bundle arguments = new Bundle();
        arguments.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, outputName);
        require(field.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, arguments),
                "DocumentsUI rejected the generated filename");
        ui.node(active, "DocumentsUI did not display the generated name",
                item -> item.isEditable() && within(item, savePanel) && outputName.equals(text(item.getText())));
    }

    void save() {
        save(null);
    }

    void save(Runnable beforeClick) {
        String picker = ui.awaitPackage(PICKERS);
        Set<String> active = Collections.singleton(picker);
        AccessibilityNodeInfo button = ui.node(active, "DocumentsUI Save button did not appear",
                item -> "android:id/button1".equals(item.getViewIdResourceName()) && item.isEnabled()
                        && within(item, picker + ":id/container_save"));
        if (beforeClick != null) {
            beforeClick.run();
        }
        ui.click(button, active);
        ui.awaitPackage(Collections.singleton(application));
    }

    void cancel() {
        ui.backFromPicker(PICKERS, application);
    }

    byte[] readDownload(String name) {
        String path = downloadPath(name);
        int limit = MAX_REPORT_BYTES + 1;
        // Encoding keeps the final success marker distinct from every possible report byte.
        String command = "if [ -L '" + path + "' ]; then printf x; "
                + "elif [ -f '" + path + "' ]; then set -o pipefail && printf s && "
                + "head -c " + limit + " '" + path + "' | base64 -w 0 && printf .; "
                + "elif [ ! -e '" + path + "' ]; then printf n; else printf x; fi";
        byte[] raw = readShell(automation, command, ((limit + 2) / 3) * 4 + 3);
        if (Arrays.equals(raw, new byte[]{'n'})) {
            return null;
        }
        require(raw.length >= 2 && raw[0] == 's' && raw[raw.length - 1] == '.',
                "The guest Downloads read was unavailable or exceeded its limit");
        byte[] contents = Base64.getDecoder().decode(Arrays.copyOfRange(raw, 1, raw.length - 1));
        require(contents.length <= MAX_REPORT_BYTES, "The guest Downloads read exceeded its limit");
        return contents;
    }

    void deleteDownload(String name) {
        String path = downloadPath(name);
        String command = "rm -f -- '" + path + "' && [ ! -e '" + path
                + "' ] && [ ! -L '" + path + "' ] && printf d";
        require(Arrays.equals(readShell(automation, command, 2), new byte[]{'d'}),
                "Guest cleanup was not confirmed");
        require(readDownload(name) == null, "The generated document was not removed");
    }

    private static String downloadPath(String name) {
        require(name.matches("adaptive-dpi-ci-[0-9a-f]{32}\\.txt"), "Unexpected Downloads filename");
        return "/sdcard/Download/" + name;
    }

    static boolean within(AccessibilityNodeInfo node, String resource) {
        for (int i = 0; i < 12 && node != null; i++, node = node.getParent()) {
            if (resource.equals(node.getViewIdResourceName())) {
                return true;
            }
        }
        return false;
    }

    static String uniqueName() {
        return "adaptive-dpi-ci-" + UUID.randomUUID().toString().replace("-", "") + ".txt";
    }

    static byte[] readShell(UiAutomation automation, String script, int limit) {
        require(limit > 0, "Invalid guest shell limit");
        long deadline = SystemClock.uptimeMillis() + HostedSystemUi.OBSERVATION_MILLIS;
        // UiAutomation on Android 14 tokenizes the command. Send shell syntax through stdin.
        ParcelFileDescriptor[] pipes = automation.executeShellCommandRw("/system/bin/sh");
        try (ParcelFileDescriptor stdout = pipes[0]) {
            try (ParcelFileDescriptor.AutoCloseOutputStream input =
                         new ParcelFileDescriptor.AutoCloseOutputStream(pipes[1])) {
                input.write((script + "\n").getBytes(StandardCharsets.UTF_8));
            }
            int readable = OsConstants.POLLIN | OsConstants.POLLHUP;
            int invalid = OsConstants.POLLERR | OsConstants.POLLNVAL;
            StructPollfd event = new StructPollfd();
            event.fd = stdout.getFileDescriptor();
            event.events = (short) readable;
            StructPollfd[] events = {event};
            ByteArrayOutputStream output = new ByteArrayOutputStream();
            byte[] buffer = new byte[Math.min(8192, limit)];
            while (output.size() < limit) {
                long remaining = deadline - SystemClock.uptimeMillis();
                require(remaining > 0 && Os.poll(events, (int) remaining) > 0, "Guest shell output timed out");
                require((event.revents & invalid) == 0 && (event.revents & readable) != 0,
                        "Guest shell output was unavailable");
                int count = Os.read(event.fd, buffer, 0, Math.min(buffer.length, limit - output.size()));
                if (count == 0) {
                    break;
                }
                output.write(buffer, 0, count);
            }
            return output.toByteArray();
        } catch (IOException | ErrnoException error) {
            throw new IllegalStateException("Guest shell output was unavailable", error);
        }
    }
}
