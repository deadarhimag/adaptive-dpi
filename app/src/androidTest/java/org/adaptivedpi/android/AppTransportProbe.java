package org.adaptivedpi.android;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.net.ConnectivityManager;
import android.net.InetAddresses;
import android.net.LinkProperties;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.os.Bundle;
import android.os.Process;
import android.os.ResultReceiver;
import android.os.SystemClock;
import android.util.Base64;

import java.io.ByteArrayInputStream;
import java.io.DataInputStream;
import java.io.EOFException;
import java.io.IOException;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Proxy;
import java.net.Socket;
import java.net.SocketException;
import java.net.SocketTimeoutException;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.security.cert.Certificate;
import java.security.cert.CertificateFactory;
import java.util.Arrays;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;

import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLContext;
import javax.net.ssl.TrustManagerFactory;

/** Работает с UID пакета тестов, отдельно от процесса инструментализации VPN. */
public final class AppTransportProbe extends BroadcastReceiver {
    private static final int TIMEOUT = 4_000;
    static final int IPC_PENDING = 2;
    private static final AtomicReference<ParkedOpen> parkedOpen = new AtomicReference<>();

    private static final class ParkedOpen {
        final long ticket;
        final CountDownLatch release = new CountDownLatch(1);

        ParkedOpen(long ticket) { this.ticket = ticket; }
    }

    @Override
    @SuppressWarnings("deprecation")
    public void onReceive(Context context, Intent intent) {
        ResultReceiver receiver = intent.getParcelableExtra("reply");
        if (receiver == null) return;
        // Только исследовательская ветка: отложенная работа переживает доставку broadcast.
        // В первом опыте держатель PendingResult задерживал проверку сети до истечения барьера.
        PendingResult pending = "park-before-open".equals(intent.getStringExtra("capacityIpcControl"))
                ? null : goAsync();
        new Thread(() -> {
            Bundle result = new Bundle();
            try {
                inspectNetwork(context, result);
                if (intent.hasExtra("target")) {
                    InetAddress ip = InetAddresses.parseNumericAddress(intent.getStringExtra("target"));
                    require(ip instanceof Inet4Address && ip.isSiteLocalAddress(), "Недопустимый адрес стенда");
                    if (intent.hasExtra("capacityOperation")) {
                        if (capacityRequest(context, ip, intent, receiver, result)) return;
                    } else if (intent.hasExtra("tracePort")) {
                        traceTcp(ip, intent.getIntExtra("tracePort", -1), result);
                    } else {
                        if (intent.getBooleanExtra("scopeProbe", false)) {
                            scopeExchange(ip, intent.getStringExtra("certificate"), false, result);
                        } else {
                            exchange(ip, intent.getStringExtra("certificate"), result);
                        }
                    }
                }
                receiver.send(0, result);
            } catch (Exception error) {
                result.putString("error", error.getClass().getSimpleName() + ": " + error.getMessage());
                receiver.send(1, result);
            } finally {
                if (pending != null) pending.finish();
            }
        }, "Проверка транспорта приложения").start();
    }

    // Asset формируется только из закреплённого штатного профиля Qwen перед тестовой сборкой.
    static String capacityFixtureTarget(Context context) throws IOException {
        byte[] profile = new byte[30];
        try (DataInputStream input = new DataInputStream(context.getAssets().open("qwen-avd-capacity-v1.txt"))) {
            input.readFully(profile);
            require(input.read() == -1, "Неверный размер профиля HEV");
        }
        return decodeCapacityFixtureTarget(profile);
    }

    private static String decodeCapacityFixtureTarget(byte[] profile) throws IOException {
        final byte[] digest;
        try {
            digest = MessageDigest.getInstance("SHA-256").digest(profile);
        } catch (NoSuchAlgorithmException error) {
            throw new IOException("Недоступна проверка профиля HEV", error);
        }
        StringBuilder hash = new StringBuilder(64);
        for (byte value : digest) {
            hash.append(Character.forDigit((value & 0xff) >>> 4, 16));
            hash.append(Character.forDigit(value & 0xf, 16));
        }
        require("ac83710db159e9e2c5b80c6690ba8d55182fed7268d05d83c37c17343c065af1".contentEquals(hash), "Не совпадает пин профиля HEV");
        String text = new String(profile, StandardCharsets.US_ASCII);
        return text.substring(text.indexOf('\n') + 1, text.length() - 1);
    }

    /** Возвращает true, когда заданный испытательный сценарий намеренно оставляет запрос без итогового ответа. */
    private static boolean capacityRequest(Context context, InetAddress ip, Intent intent, ResultReceiver receiver,
                                           Bundle result)
            throws Exception {
        long ticket = intent.getLongExtra("capacityTicket", 0);
        String operation = intent.getStringExtra("capacityOperation");
        int slot = intent.getIntExtra("capacitySlot", -1);
        int round = intent.getIntExtra("capacityRound", 0);
        String control = intent.getStringExtra("capacityIpcControl");
        if (control == null) {
            HevCapacityProbe.run(context, ip, ticket, operation, slot, round, result);
            return false;
        }
        require(capacityFixtureTarget(context).equals(ip.getHostAddress()) && ticket > 0 && "open".equals(operation)
                && (slot == 32 || slot == 33) && round == 1, "Недопустимый IPC-контроль");
        switch (control) {
            case "exit-after-open":
            case "omit-result":
                require(slot == 32, "Неверный слот контроля результата");
                HevCapacityProbe.run(context, ip, ticket, operation, slot, round, result);
                require("ok".equals(result.getString("capacityResult")), "Контрольный обмен не завершился");
                receiver.send(IPC_PENDING, result);
                if ("exit-after-open".equals(control)) Process.killProcess(Process.myPid());
                return true;
            case "park-before-open":
                require(slot == 33, "Неверный слот задержанного open");
                ParkedOpen gate = new ParkedOpen(ticket);
                require(parkedOpen.compareAndSet(null, gate), "Запрос уже ожидает разрешения");
                try {
                    receiver.send(IPC_PENDING, result);
                    require(gate.release.await(8, TimeUnit.SECONDS), "Барьер open не был снят");
                    HevCapacityProbe.run(context, ip, ticket, operation, slot, round, result);
                } finally {
                    parkedOpen.compareAndSet(gate, null);
                }
                return false;
            case "release-open":
                ParkedOpen waiting = parkedOpen.get();
                require(slot == 33 && waiting != null && waiting.ticket == ticket, "Билет ожидающего запроса не совпадает");
                waiting.release.countDown();
                return false;
            default:
                throw new IOException("Неизвестный IPC-контроль");
        }
    }

    private static void inspectNetwork(Context context, Bundle result) {
        result.putInt("uid", Process.myUid());
        result.putInt("pid", Process.myPid());
        ConnectivityManager manager = context.getSystemService(ConnectivityManager.class);
        Network network = manager.getActiveNetwork();
        if (network == null) return;
        NetworkCapabilities capabilities = manager.getNetworkCapabilities(network);
        if (capabilities == null) return;
        result.putBoolean("network", true);
        result.putBoolean("vpn", capabilities.hasTransport(NetworkCapabilities.TRANSPORT_VPN));
        LinkProperties link = manager.getLinkProperties(network);
        if (link == null) return;
        result.putBoolean("ipv4Default", link.getRoutes().stream().anyMatch(route ->
                route.isDefaultRoute() && route.getDestination().getAddress() instanceof Inet4Address));
        result.putBoolean("ipv6Default", link.getRoutes().stream().anyMatch(route ->
                route.isDefaultRoute() && !(route.getDestination().getAddress() instanceof Inet4Address)));
        result.putBoolean("ipv4Dns", !link.getDnsServers().isEmpty() && link.getDnsServers().stream().allMatch(a -> a instanceof Inet4Address));
    }

    static void traceTcp(InetAddress ip, int port, Bundle result) throws Exception {
        require(ip instanceof Inet4Address && ip.isSiteLocalAddress(), "Недопустимый IPv4-адрес стенда");
        require(port == 39060 || port == 39061, "Недопустимый порт тестового потока");
        try (Socket socket = new Socket(Proxy.NO_PROXY)) {
            socket.setSoTimeout(TIMEOUT);
            socket.setTcpNoDelay(true);
            socket.connect(new InetSocketAddress(ip, port), TIMEOUT);
            DataInputStream input = new DataInputStream(socket.getInputStream());
            byte[] frame = new byte[128];
            byte[] received = new byte[frame.length];
            for (int step = 0; step < 16; step++) {
                Arrays.fill(frame, (byte) (port + step));
                socket.getOutputStream().write(frame);
                input.readFully(received);
                require(Arrays.equals(frame, received), "Неверные данные независимого тестового потока");
                if (step == 0) result.putLong("firstPayloadNs", SystemClock.elapsedRealtimeNanos());
                if (step == 15) result.putLong("lastPayloadNs", SystemClock.elapsedRealtimeNanos());
                Thread.sleep(25);
            }
            socket.shutdownOutput();
            require(input.read() == -1, "Ожидается EOF тестового потока");
        }
        result.putInt("traceBytes", 16 * 128);
        result.putInt("tracePort", port);
    }

    static void exchange(InetAddress ip, String certificate, Bundle result) throws Exception {
        exchange(ip, certificate, 39052, result);
    }

    static void scopeExchange(InetAddress ip, String certificate, boolean excluded, Bundle result) throws Exception {
        exchange(ip, certificate, excluded ? 39191 : 39188, result);
    }

    private static void exchange(InetAddress ip, String certificate, int echoPort, Bundle result) throws Exception {
        byte[] tcp = {7, 6, 5, 4, 3};
        try (Socket socket = new Socket(Proxy.NO_PROXY)) {
            socket.setSoTimeout(TIMEOUT);
            socket.connect(new InetSocketAddress(ip, echoPort), TIMEOUT);
            socket.getOutputStream().write(tcp);
            byte[] reply = new byte[tcp.length];
            new DataInputStream(socket.getInputStream()).readFully(reply);
            require(Arrays.equals(tcp, reply), "Неверный TCP-ответ");
        }
        result.putBoolean("tcp", true);
        byte[] udp = {3, 4, 5, 6, 7};
        require(Arrays.equals(udp, datagram(ip, echoPort, udp)), "Неверный UDP-ответ");
        result.putBoolean("udp", true);

        byte[] large = new byte[1400];
        for (int i = 0; i < large.length; i++) large[i] = (byte) i;
        require(Arrays.equals(large, datagram(ip, echoPort, "adaptive-udp-large".getBytes(StandardCharsets.US_ASCII))),
                "Неверный фрагментированный UDP-ответ");
        result.putBoolean("udpLarge", true);

        byte[] query = {0x12, 0x34, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0,
                7, 'e', 'x', 'a', 'm', 'p', 'l', 'e', 4, 't', 'e', 's', 't', 0, 0, 1, 0, 1};
        byte[] dns = Arrays.copyOf(query, query.length + 16);
        dns[2] = (byte) 0x81;
        dns[3] = (byte) 0x80;
        dns[7] = 1;
        byte[] answer = {(byte) 0xc0, 12, 0, 1, 0, 1, 0, 0, 0, 60, 0, 4, (byte) 192, 0, 2, 45};
        System.arraycopy(answer, 0, dns, query.length, answer.length);
        require(Arrays.equals(dns, datagram(ip, echoPort + 1, query)), "Неверный DNS A-ответ");
        result.putBoolean("dns", true);

        https(ip, certificate, echoPort + 2);
        result.putBoolean("https", true);
    }

    private static byte[] datagram(InetAddress ip, int port, byte[] payload) throws IOException {
        try (DatagramSocket socket = new DatagramSocket()) {
            socket.setSoTimeout(TIMEOUT);
            socket.connect(ip, port);
            socket.send(new DatagramPacket(payload, payload.length));
            DatagramPacket reply = new DatagramPacket(new byte[1500], 1500);
            socket.receive(reply);
            return Arrays.copyOf(reply.getData(), reply.getLength());
        }
    }

    private static void https(InetAddress ip, String encodedCertificate, int port) throws Exception {
        Certificate cert = CertificateFactory.getInstance("X.509").generateCertificate(
                new ByteArrayInputStream(Base64.decode(encodedCertificate, Base64.DEFAULT)));
        KeyStore trust = KeyStore.getInstance(KeyStore.getDefaultType());
        trust.load(null);
        trust.setCertificateEntry("fixture", cert);
        TrustManagerFactory manager = TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm());
        manager.init(trust);
        SSLContext tls = SSLContext.getInstance("TLS");
        tls.init(null, manager.getTrustManagers(), null);
        URL url = new URL("https", ip.getHostAddress(), port, "/probe");
        HttpsURLConnection client = (HttpsURLConnection) url.openConnection(Proxy.NO_PROXY);
        try {
            client.setSSLSocketFactory(tls.getSocketFactory());
            client.setConnectTimeout(TIMEOUT);
            client.setReadTimeout(TIMEOUT);
            client.setInstanceFollowRedirects(false);
            client.setUseCaches(false);
            require(client.getResponseCode() == 200, "Неверный статус HTTPS стенда");
            byte[] expected = "adaptive-tun-https\n".getBytes(StandardCharsets.UTF_8);
            try (DataInputStream body = new DataInputStream(client.getInputStream())) {
                byte[] response = new byte[expected.length];
                body.readFully(response);
                require(Arrays.equals(expected, response) && body.read() == -1, "Неверное содержимое HTTPS стенда");
            }
        } finally {
            client.disconnect();
        }
    }

    private static void require(boolean valid, String message) throws IOException {
        if (!valid) throw new IOException(message);
    }

    /** Удерживает синтетические сокеты отдельного UID между запросами AndroidTest. */
    static final class HevCapacityProbe {
        static final int PORT = 39060;
        private static final int TIMEOUT = 4000;
        private static final Socket[] sockets = new Socket[35];
        private static DatagramSocket scopedUdp;
        private static long owner;
        private static long retiredThrough;

        static synchronized void run(Context context, InetAddress ip, long ticket, String operation,
                                     int slot, int round, Bundle result)
                throws IOException {
            if (!capacityFixtureTarget(context).equals(ip.getHostAddress()) || ticket <= 0 || slot < 0 || slot >= sockets.length) {
                throw new IOException("Недопустимый адрес или индекс стенда HEV");
            }
            if (owner != 0 && owner != ticket) throw new IOException("Сокеты принадлежат другому запуску");
            if ("close-all".equals(operation)) {
                retiredThrough = Math.max(retiredThrough, ticket);
                closeAll(result);
                if (scopedUdp == null && Arrays.stream(sockets).allMatch(socket -> socket == null)) owner = 0;
                return;
            }
            // Broadcast, чей ответ уже перестали ждать, может войти в monitor после очистки.
            if (ticket <= retiredThrough) throw new IOException("Запуск стенда уже завершён");
            owner = ticket;
            try {
                switch (operation) {
                    case "open":
                        if (sockets[slot] != null) throw new IOException("Слот уже открыт");
                        Socket socket = new Socket(Proxy.NO_PROXY);
                        sockets[slot] = socket;
                        socket.setTcpNoDelay(true);
                        socket.setSoTimeout(TIMEOUT);
                        socket.connect(new InetSocketAddress(ip, PORT + slot), TIMEOUT);
                        exchange(socket, slot, round);
                        break;
                    case "echo":
                        exchange(sockets[slot], slot, round);
                        break;
                    case "peer-close":
                        result.putString("capacityResult", sockets[slot].getInputStream().read() == -1 ? "eof" : "data");
                        return;
                    case "udp":
                        udp(ip, slot, round);
                        break;
                    case "udp-hold":
                        if (scopedUdp != null) throw new IOException("Ассоциация UDP уже открыта");
                        scopedUdp = new DatagramSocket();
                        scopedUdp.setSoTimeout(TIMEOUT);
                        scopedUdp.connect(ip, 39188);
                        udpExchange(scopedUdp, slot, round);
                        break;
                    case "udp-echo":
                        if (scopedUdp == null) throw new IOException("Ассоциация UDP отсутствует");
                        udpExchange(scopedUdp, slot, round);
                        break;
                    case "close":
                        close(slot);
                        break;
                    default:
                        throw new IOException("Недопустимая операция стенда HEV");
                }
                result.putString("capacityResult", "ok");
            } catch (EOFException expected) {
                result.putString("capacityResult", "eof");
            } catch (SocketTimeoutException expected) {
                result.putString("capacityResult", "timeout");
            } catch (SocketException expected) {
                result.putString("capacityResult", "socket-error");
            }
        }

        private static void close(int slot) throws IOException {
            Socket socket = sockets[slot];
            if (socket == null) return;
            try {
                socket.close();
                sockets[slot] = null;
            } finally {
                if (socket.isClosed()) sockets[slot] = null;
            }
        }

        private static void closeAll(Bundle result) {
            StringBuilder failures = new StringBuilder();
            for (int slot = 0; slot < sockets.length; slot++) {
                try {
                    close(slot);
                } catch (IOException | RuntimeException error) {
                    if (failures.length() != 0) failures.append(',');
                    failures.append(slot).append(':').append(error.getClass().getSimpleName());
                }
            }
            if (scopedUdp != null) {
                try {
                    scopedUdp.close();
                } catch (RuntimeException error) {
                    if (failures.length() != 0) failures.append(',');
                    failures.append("udp:").append(error.getClass().getSimpleName());
                } finally {
                    if (scopedUdp.isClosed()) scopedUdp = null;
                }
            }
            result.putString("capacityResult", failures.length() == 0 ? "ok" : "close-errors");
            result.putString("capacityFailures", failures.toString());
        }

        static void direct(InetAddress ip) throws IOException {
            try (Socket socket = new Socket(Proxy.NO_PROXY)) {
                socket.setTcpNoDelay(true);
                socket.setSoTimeout(TIMEOUT);
                socket.connect(new InetSocketAddress(ip, PORT + 33), TIMEOUT);
                exchange(socket, 33, 1);
            }
        }

        private static void exchange(Socket socket, int slot, int round) throws IOException {
            byte[] frame = {72, (byte) slot, (byte) round};
            byte[] received = new byte[frame.length];
            socket.getOutputStream().write(frame);
            new DataInputStream(socket.getInputStream()).readFully(received);
            if (!Arrays.equals(frame, received)) throw new IOException("Ответ из другого слота или раунда");
        }

        private static void udp(InetAddress ip, int slot, int round) throws IOException {
            try (DatagramSocket socket = new DatagramSocket()) {
                socket.setSoTimeout(TIMEOUT);
                socket.connect(ip, PORT + slot);
                udpExchange(socket, slot, round);
            }
        }

        private static void udpExchange(DatagramSocket socket, int slot, int round) throws IOException {
            byte[] frame = {85, (byte) slot, (byte) round};
            socket.send(new DatagramPacket(frame, frame.length));
            DatagramPacket reply = new DatagramPacket(new byte[frame.length + 1], frame.length + 1);
            socket.receive(reply);
            if (!Arrays.equals(frame, Arrays.copyOf(reply.getData(), reply.getLength()))) {
                throw new IOException("Неверный UDP-ответ слота");
            }
        }
    }
}
