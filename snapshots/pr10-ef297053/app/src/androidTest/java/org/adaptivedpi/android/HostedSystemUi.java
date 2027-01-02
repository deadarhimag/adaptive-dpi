package org.adaptivedpi.android;

import android.accessibilityservice.AccessibilityService;
import android.accessibilityservice.AccessibilityServiceInfo;
import android.app.UiAutomation;
import android.os.SystemClock;
import android.view.accessibility.AccessibilityNodeInfo;
import java.util.ArrayDeque;
import java.util.Collections;
import java.util.Set;
import java.util.function.Predicate;
import java.util.function.Supplier;

/** Drives platform windows on the single disposable Android guest. */
final class HostedSystemUi {
    static final long OBSERVATION_MILLIS = 12_000;
    private final UiAutomation automation;

    HostedSystemUi(UiAutomation automation) {
        this.automation = automation;
    }

    void enableViewIds() {
        AccessibilityServiceInfo info = automation.getServiceInfo();
        info.flags |= AccessibilityServiceInfo.FLAG_REPORT_VIEW_IDS;
        automation.setServiceInfo(info);
    }

    String awaitPackage(Set<String> packages) {
        return await("Expected platform window did not appear", () -> {
            String name = packageName(automation.getRootInActiveWindow());
            return name != null && packages.contains(name) ? name : null;
        });
    }

    void clickLabel(Set<String> packages, String label) {
        click(node(packages, "Expected platform action is missing",
                item -> label.contentEquals(text(item.getText()))
                        || label.contentEquals(text(item.getContentDescription()))), packages);
    }

    AccessibilityNodeInfo node(Set<String> packages, String reason, Predicate<AccessibilityNodeInfo> matches) {
        return await(reason, () -> find(packages, matches));
    }

    AccessibilityNodeInfo find(Set<String> packages, Predicate<AccessibilityNodeInfo> matches) {
        AccessibilityNodeInfo root = automation.getRootInActiveWindow();
        String rootName = packageName(root);
        if (rootName == null || !packages.contains(rootName)) {
            return null;
        }
        return findInWindow(root, packages, matches);
    }

    AccessibilityNodeInfo findInActiveWindow(Set<String> packages, Predicate<AccessibilityNodeInfo> matches) {
        AccessibilityNodeInfo root = automation.getRootInActiveWindow();
        String rootName = packageName(root);
        if (rootName == null || !packages.contains(rootName) || root.getWindowId() < 0) {
            return null;
        }
        int windowId = root.getWindowId();
        return findInWindow(root, packages, node -> node.getWindowId() == windowId && matches.test(node));
    }

    boolean clickInActiveWindow(AccessibilityNodeInfo item, Set<String> packages) {
        String itemPackage = packageName(item);
        AccessibilityNodeInfo root = automation.getRootInActiveWindow();
        if (itemPackage == null || !packages.contains(itemPackage) || !itemPackage.equals(packageName(root))
                || item.getWindowId() < 0 || item.getWindowId() != root.getWindowId()
                || !item.isVisibleToUser() || !item.isEnabled() || !item.isClickable() || item.isSelected()) {
            return false;
        }
        return item.performAction(AccessibilityNodeInfo.ACTION_CLICK);
    }

    static AccessibilityNodeInfo findInWindow(AccessibilityNodeInfo root, Set<String> packages,
                                               Predicate<AccessibilityNodeInfo> matches) {
        ArrayDeque<AccessibilityNodeInfo> pending = new ArrayDeque<>();
        pending.add(root);
        int visited = 0;
        while (!pending.isEmpty()) {
            require(++visited <= 2048, "Platform view hierarchy exceeds the bound");
            AccessibilityNodeInfo item = pending.removeFirst();
            String name = packageName(item);
            if (name != null && packages.contains(name) && item.isVisibleToUser() && matches.test(item)) {
                return item;
            }
            for (int i = 0; i < item.getChildCount(); i++) {
                AccessibilityNodeInfo child = item.getChild(i);
                if (child != null) {
                    pending.addLast(child);
                }
            }
        }
        return null;
    }

    void click(AccessibilityNodeInfo item, Set<String> packages) {
        click(item, packages, null);
    }

    void clickDownloadsRoot(AccessibilityNodeInfo item, Set<String> packages,
                            Predicate<AccessibilityNodeInfo> matches) {
        click(item, packages, matches);
    }

    private void click(AccessibilityNodeInfo item, Set<String> packages,
                       Predicate<AccessibilityNodeInfo> downloadsMatch) {
        AccessibilityNodeInfo selected = item;
        for (int i = 0; i < 8 && item != null; i++, item = item.getParent()) {
            String name = packageName(item);
            if (name != null && packages.contains(name) && item.isEnabled() && item.isClickable()) {
                boolean performed = item.performAction(AccessibilityNodeInfo.ACTION_CLICK);
                try {
                    require(performed, "Platform action did not run");
                } catch (IllegalStateException failure) {
                    if (downloadsMatch != null) {
                        failure.addSuppressed(downloadsClickEvidence(selected, packages, downloadsMatch));
                    }
                    throw failure;
                }
                return;
            }
        }
        throw new IllegalStateException("Platform action did not run");
    }

    private HostedDownloadsClickEvidence downloadsClickEvidence(AccessibilityNodeInfo selected, Set<String> packages,
                                                                Predicate<AccessibilityNodeInfo> matches) {
        String window = "UNAVAILABLE";
        String node = "UNAVAILABLE";
        try {
            AccessibilityNodeInfo root = automation.getRootInActiveWindow();
            String activePackage = packageName(root);
            if (root == null) {
                window = "VANISHED";
            } else if (root.getWindowId() != selected.getWindowId() ||
                    activePackage == null || !packages.contains(activePackage)) {
                window = "DIFFERENT";
            } else {
                window = "SAME";
                AccessibilityNodeInfo current = findInWindow(root, packages, matches);
                node = current == null ? "VANISHED" : current.equals(selected) ? "SAME" : "DIFFERENT";
            }
        } catch (RuntimeException ignored) {
            // Readback can fail independently of the original rejected action.
        }
        return new HostedDownloadsClickEvidence(window, node);
    }

    private static final class HostedDownloadsClickEvidence extends Exception {
        HostedDownloadsClickEvidence(String window, String node) {
            super("stage=DOWNLOADS_ROOT window=" + window + " node=" + node, null, false, false);
        }
    }

    void backFromPicker(Set<String> pickers, String application) {
        awaitPackage(pickers);
        require(automation.performGlobalAction(AccessibilityService.GLOBAL_ACTION_BACK), "Back did not run");
        if (poll(2_000, () -> application.equals(packageName(automation.getRootInActiveWindow()))
                ? application : null) == null) {
            // The first Back may only dismiss the on-screen keyboard.
            awaitPackage(pickers);
            require(automation.performGlobalAction(AccessibilityService.GLOBAL_ACTION_BACK), "Back did not run");
        }
        awaitPackage(Collections.singleton(application));
    }

    static <T> T await(String reason, Supplier<T> read) {
        T result = poll(OBSERVATION_MILLIS, read);
        require(result != null, reason);
        return result;
    }

    private static <T> T poll(long waitMillis, Supplier<T> read) {
        long deadline = SystemClock.uptimeMillis() + waitMillis;
        do {
            T found = read.get();
            if (found != null) {
                return found;
            }
            SystemClock.sleep(100);
        } while (SystemClock.uptimeMillis() < deadline);
        return null;
    }

    private static String packageName(AccessibilityNodeInfo node) {
        return node == null || node.getPackageName() == null ? null : node.getPackageName().toString();
    }

    static String text(CharSequence text) {
        return text == null ? "" : text.toString();
    }

    static void require(boolean valid, String reason) {
        if (!valid) {
            throw new IllegalStateException(reason);
        }
    }
}
