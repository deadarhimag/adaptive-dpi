package org.adaptivedpi.android;

import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.net.Uri;
import android.os.Bundle;
import android.os.Process;
import android.provider.OpenableColumns;

import java.io.IOException;
import java.io.InputStream;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.regex.Pattern;

/** The chooser launches this standalone recipient under the AndroidTest package's own UID. */
public final class HostedDiagnosticShareActivity extends Activity {
    private static final String APP = "org.adaptivedpi.android";
    public static final String RECEIPT = "org.adaptivedpi.android.test.HOSTED_SHARE_RECEIPT";
    public static final String PERMISSION = "org.adaptivedpi.android.permission.TRANSPORT_PROBE";
    public static final String LABEL = "Adaptive DPI CI receiver";

    private static final Pattern FILE_NAME = Pattern.compile("adaptive-dpi-[0-9a-f-]{36}\\.txt");
    private static final String HEX = "0123456789abcdef";

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        new Thread(() -> {
            try {
                receiveAttachment();
            } catch (IOException ignored) {
                // A failed read produces no receipt.
            } finally {
                runOnUiThread(this::finish);
            }
        }, "hosted-diagnostic-share").start();
    }

    private void receiveAttachment() throws IOException {
        Intent request = getIntent();
        if (!Intent.ACTION_SEND.equals(request.getAction()) || !"text/plain".equals(request.getType())) {
            return;
        }
        Uri uri = request.getParcelableExtra(Intent.EXTRA_STREAM, Uri.class);
        if (uri == null || !"content".equals(uri.getScheme())
                || !(APP + ".diagnostic-reports").equals(uri.getAuthority())) {
            return;
        }
        int uid = Process.myUid();
        int readGrant = Intent.FLAG_GRANT_READ_URI_PERMISSION;
        if ((request.getFlags() & readGrant) == 0
                || checkUriPermission(uri, Process.myPid(), uid, readGrant) != PackageManager.PERMISSION_GRANTED) {
            return;
        }

        String name;
        try (Cursor cursor = getContentResolver().query(
                uri, new String[] {OpenableColumns.DISPLAY_NAME}, null, null, null)) {
            name = cursor != null && cursor.moveToFirst() ? cursor.getString(0) : null;
        }
        if (name == null || !FILE_NAME.matcher(name).matches()) {
            return;
        }

        byte[] bytes;
        try (InputStream input = getContentResolver().openInputStream(uri)) {
            if (input == null) {
                return;
            }
            bytes = input.readNBytes(HostedDocumentsUi.MAX_REPORT_BYTES + 1);
        }
        if (bytes.length == 0 || bytes.length > HostedDocumentsUi.MAX_REPORT_BYTES) {
            return;
        }

        Intent receipt = new Intent(RECEIPT).setPackage(APP)
                .putExtra("name", name)
                .putExtra("digest", reportDigest(bytes))
                .putExtra("length", bytes.length)
                .putExtra("readerUid", uid);
        sendBroadcast(receipt, PERMISSION);
    }

    public static String reportDigest(byte[] bytes) {
        byte[] digest;
        try {
            digest = MessageDigest.getInstance("SHA-256").digest(bytes);
        } catch (NoSuchAlgorithmException unavailable) {
            throw new IllegalStateException(unavailable);
        }
        StringBuilder hex = new StringBuilder(digest.length * 2);
        for (byte value : digest) {
            hex.append(HEX.charAt((value & 0xFF) >>> 4));
            hex.append(HEX.charAt(value & 0x0F));
        }
        return hex.toString();
    }
}
