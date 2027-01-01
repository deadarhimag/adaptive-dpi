package org.adaptivedpi.android;

import android.app.Activity;
import android.net.InetAddresses;
import android.os.Build;
import android.os.Bundle;
import android.widget.TextView;

import java.io.DataInputStream;
import java.io.IOException;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Proxy;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;

/** Separate test-APK UID. The only endpoint is this AVD's synthetic host fixture. */
public final class HostedSessionEchoActivity extends Activity {
    private static final byte[] FRAME = "echo!".getBytes(StandardCharsets.US_ASCII);
    private static final int TIMEOUT_MILLIS = 4_000;

    @Override
    protected void onCreate(Bundle savedState) {
        super.onCreate(savedState);
        TextView status = new TextView(this);
        status.setText("Echo pending");
        setContentView(status);
        int port = getIntent().getIntExtra("fixturePort", -1);
        String fixtureHost = getIntent().getStringExtra("fixtureHost");
        if (savedState != null || Build.VERSION.SDK_INT != 34 || !"ranchu".equals(Build.HARDWARE)
                || !"x86_64".equals(Build.SUPPORTED_ABIS[0])
                || !"org.adaptivedpi.android.test".equals(getPackageName())
                || port < 1024 || port > 65535 || fixtureHost == null) {
            status.setText("Echo failed");
            return;
        }
        InetAddress address;
        try {
            address = InetAddresses.parseNumericAddress(fixtureHost);
        } catch (IllegalArgumentException invalid) {
            status.setText("Echo failed");
            return;
        }
        if (!(address instanceof Inet4Address) || !address.isSiteLocalAddress()) {
            status.setText("Echo failed");
            return;
        }
        new Thread(() -> {
            boolean verified = false;
            try (Socket socket = new Socket(Proxy.NO_PROXY)) {
                socket.setSoTimeout(TIMEOUT_MILLIS);
                socket.connect(new InetSocketAddress(address, port), TIMEOUT_MILLIS);
                socket.getOutputStream().write(FRAME);
                DataInputStream input = new DataInputStream(socket.getInputStream());
                byte[] reply = new byte[FRAME.length];
                input.readFully(reply);
                if (Arrays.equals(FRAME, reply)) {
                    socket.shutdownOutput();
                    verified = input.read() == -1;
                }
            } catch (IOException ignored) {
                // The visible result is fixed and contains no transport details.
            }
            String result = verified ? "Echo complete" : "Echo failed";
            runOnUiThread(() -> status.setText(result));
        }, "HostedSessionEcho").start();
    }
}
