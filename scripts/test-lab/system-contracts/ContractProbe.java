package org.adaptivedpi.contractprobe;

import android.app.Activity;
import android.app.Instrumentation;
import android.os.Bundle;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.ParcelFileDescriptor;
import android.system.Os;
import android.system.OsConstants;
import android.system.StructPollfd;
import android.util.AtomicFile;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.util.Arrays;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;

public final class ContractProbe extends Instrumentation {
    private static final long WATCHDOG_SECONDS = 3;

    @Override public void onCreate(Bundle arguments) {
        super.onCreate(arguments);
        start();
    }

    @Override public void onStart() {
        Bundle result = new Bundle();
        StringBuilder rows = new StringBuilder();
        try {
            descriptor(rows);
            generation(rows, MATCH);
            generation(rows, ACCEPT_ALL);
            generation(rows, DROP_ALL);
            storage(rows);
            rows.append("{\"case\":\"complete\",\"status\":\"PASS\"}\n");
            result.putString("stream", "\n" + rows);
            finish(Activity.RESULT_OK, result);
        } catch (Exception | AssertionError failure) {
            result.putString("stream", "\n" + rows + "PROBE_FAILED " + failure + "\n");
            finish(Activity.RESULT_CANCELED, result);
        }
    }

    private static void require(boolean actual, String reason) {
        if (!actual) throw new AssertionError(reason);
    }

    private static boolean ready(ParcelFileDescriptor read) throws Exception {
        StructPollfd status = new StructPollfd();
        status.fd = read.getFileDescriptor();
        status.events = (short) (OsConstants.POLLIN | OsConstants.POLLHUP);
        int count = Os.poll(new StructPollfd[]{status}, 0);
        require((status.revents & (OsConstants.POLLERR | OsConstants.POLLNVAL)) == 0, "Invalid poll");
        return count == 1;
    }

    private static int readByte(ParcelFileDescriptor read) throws Exception {
        require(ready(read), "Expected readiness independently of app state");
        byte[] value = new byte[1];
        int received = Os.read(read.getFileDescriptor(), value, 0, 1);
        require(received == 0 || received == 1, "Invalid byte count");
        return received == 1 ? value[0] : -1;
    }

    private static void writeByte(ParcelFileDescriptor write, int value) throws Exception {
        require(Os.write(write.getFileDescriptor(), new byte[]{(byte) value}, 0, 1) == 1, "Incomplete write");
    }

    private static void descriptor(StringBuilder rows) throws Exception {
        ParcelFileDescriptor[] ends = ParcelFileDescriptor.createPipe();
        try (ParcelFileDescriptor reader = ends[0]; ParcelFileDescriptor wrapper = ends[1]) {
            try (ParcelFileDescriptor owner = ParcelFileDescriptor.adoptFd(wrapper.detachFd())) {
                wrapper.close();
                require(!ready(reader), "Closed wrapper is incorrectly treated as EOF");
                writeByte(owner, 5);
                require(readByte(reader) == 5, "Adopted owner could not write own byte");
                require(!ready(reader), "Unexpected pending bytes");
                rows.append("{\"case\":\"ownership\",\"wrapperCloseProducedEof\":false,\"adoptedOwnerByte\":5}\n");
            }
            require(readByte(reader) == -1, "Closing actual owner must signal EOF");
            rows.append("{\"case\":\"ownership\",\"actualOwnerCloseEof\":true}\n");
        }
    }

    private static final String MATCH = "MATCH";
    private static final String ACCEPT_ALL = "ACCEPT_ALL";
    private static final String DROP_ALL = "DROP_ALL";

    private static void enqueue(Handler handler, ParcelFileDescriptor writer, int token,
            AtomicInteger active, String policy, AtomicReference<Exception> error, CountDownLatch delivered) {
        require(handler.post(() -> {
            try {
                if (ACCEPT_ALL.equals(policy) || MATCH.equals(policy) && token == active.get()) {
                    writeByte(writer, token);
                }
            } catch (Exception failure) {
                error.set(failure);
            } finally {
                delivered.countDown();
            }
        }), "Message rejected");
    }

    private static void generation(StringBuilder rows, String policy) throws Exception {
        HandlerThread worker = new HandlerThread("contract-probe");
        worker.start();
        CountDownLatch gate = new CountDownLatch(1);
        AtomicReference<Exception> error = new AtomicReference<>();
        ParcelFileDescriptor[] ends = ParcelFileDescriptor.createPipe();
        try (ParcelFileDescriptor reader = ends[0]; ParcelFileDescriptor writer = ends[1]) {
            Handler handler = new Handler(worker.getLooper());
            AtomicInteger active = new AtomicInteger(1);
            CountDownLatch entered = new CountDownLatch(1);
            CountDownLatch oldDelivered = new CountDownLatch(1);
            require(handler.post(() -> {
                entered.countDown();
                try {
                    if (!gate.await(WATCHDOG_SECONDS, TimeUnit.SECONDS)) {
                        error.set(new IllegalStateException("Gate not released"));
                    }
                } catch (InterruptedException stopped) {
                    Thread.currentThread().interrupt();
                    error.set(stopped);
                }
            }), "Initial message rejected");
            require(entered.await(WATCHDOG_SECONDS, TimeUnit.SECONDS), "Initial message did not run");
            int token = active.get();
            enqueue(handler, writer, token, active, policy, error, oldDelivered);
            active.set(2);
            gate.countDown();
            require(oldDelivered.await(WATCHDOG_SECONDS, TimeUnit.SECONDS), "Delayed message did not run");
            require(error.get() == null, "Handler failed");
            boolean staleByte = ready(reader);
            require(staleByte == (ACCEPT_ALL.equals(policy)), "Stale-byte oracle disagrees");
            if (staleByte) require(readByte(reader) == 1, "Expected stale marker");

            CountDownLatch currentDelivered = new CountDownLatch(1);
            enqueue(handler, writer, 2, active, policy, error, currentDelivered);
            require(currentDelivered.await(WATCHDOG_SECONDS, TimeUnit.SECONDS), "Current message did not run");
            require(error.get() == null, "Handler failed");
            boolean currentByte = ready(reader);
            require(currentByte == (!DROP_ALL.equals(policy)), "Current-byte oracle disagrees");
            if (currentByte) require(readByte(reader) == 2, "Expected current marker");
            rows.append("{\"case\":\"generation\",\"policy\":\"").append(policy)
                .append("\",\"delayedCallbackDelivered\":true,\"staleByteObserved\":").append(staleByte)
                .append(",\"currentCallbackDelivered\":true,\"currentByteObserved\":").append(currentByte)
                .append("}\n");
        } finally {
            gate.countDown();
            worker.quitSafely();
            worker.join(TimeUnit.SECONDS.toMillis(WATCHDOG_SECONDS));
            require(!worker.isAlive(), "Handler thread did not terminate");
        }
    }

    private static void replace(AtomicFile file, byte[] payload) throws IOException {
        FileOutputStream out = file.startWrite();
        try {
            out.write(payload);
        } catch (IOException failure) {
            file.failWrite(out);
            throw failure;
        }
        file.finishWrite(out);
    }

    private void storage(StringBuilder rows) throws Exception {
        AtomicFile file = new AtomicFile(new File(getTargetContext().getCacheDir(), "contract-probe-state"));
        byte[] before = {1};
        byte[] after = {2};
        try {
            replace(file, before);
            FileOutputStream staged = file.startWrite();
            try {
                staged.write(after);
            } finally {
                file.failWrite(staged);
            }
            require(Arrays.equals(file.readFully(), before), "Abort did not preserve prior contents");
            staged = file.startWrite();
            try {
                staged.write(after);
                require(Arrays.equals(file.readFully(), before), "Concurrent read did not return prior contents");
            } finally {
                file.finishWrite(staged);
            }
            boolean uncoordinatedCommit = Arrays.equals(file.readFully(), after);
            require(!uncoordinatedCommit, "API 34 interference case did not reproduce");
            replace(file, after);
            require(Arrays.equals(file.readFully(), after), "Serialized commit did not persist bytes");
            rows.append("{\"case\":\"storage\",\"explicitAbortPreservedPrior\":true,")
                .append("\"interleavedReadCommitObserved\":false,\"serializedCommitPersisted\":true}\n");
        } finally {
            file.delete();
        }
    }
}
