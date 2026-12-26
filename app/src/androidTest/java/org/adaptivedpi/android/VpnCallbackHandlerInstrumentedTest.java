package org.adaptivedpi.android;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertSame;
import static org.junit.Assert.assertThrows;
import static org.junit.Assert.assertTrue;

import android.net.ConnectivityManager;
import android.net.NetworkCapabilities;
import android.net.NetworkRequest;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.Looper;
import androidx.test.platform.app.InstrumentationRegistry;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;
import kotlin.Unit;
import org.adaptivedpi.android.vpn.VpnCallbackRegistrations;
import org.junit.Test;

public class VpnCallbackHandlerInstrumentedTest {
    @Test
    public void partialRegistrationRemovesItsCallbackBeforeQueuedAppWorkRuns() throws Exception {
        ConnectivityManager manager = InstrumentationRegistry.getInstrumentation()
                .getTargetContext().getSystemService(ConnectivityManager.class);
        assertNotNull(manager);

        HandlerThread thread = new HandlerThread("VpnCallbackHandlerTest");
        thread.start();
        try {
            Handler handler = new Handler(thread.getLooper());
            NetworkRequest request = new NetworkRequest.Builder()
                    .addCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN)
                    .build();
            // Android может уведомить пассивного наблюдателя. Эти уведомления не участвуют в проверке.
            ConnectivityManager.NetworkCallback first = new ConnectivityManager.NetworkCallback();
            ConnectivityManager.NetworkCallback rejected = new ConnectivityManager.NetworkCallback();
            List<ConnectivityManager.NetworkCallback> registered = new ArrayList<>();
            List<ConnectivityManager.NetworkCallback> attemptedRemovals = new ArrayList<>();
            List<ConnectivityManager.NetworkCallback> removed = new ArrayList<>();
            VpnCallbackRegistrations<ConnectivityManager.NetworkCallback> registrations =
                    new VpnCallbackRegistrations<>(callback -> {
                        attemptedRemovals.add(callback);
                        manager.unregisterNetworkCallback(callback);
                        removed.add(callback);
                        return Unit.INSTANCE;
                    });

            // Это работа приложения. ConnectivityManager не вызывает этот Runnable.
            FutureTask<Void> appWork = new FutureTask<>(() -> {
                assertSame(handler.getLooper(), Looper.myLooper());
                assertEquals(1, removed.size());
                assertSame(first, removed.get(0));
                return null;
            });
            FutureTask<Void> registrationAndCleanup = new FutureTask<>(() -> {
                try {
                    registrations.register(first, callback -> {
                        manager.registerNetworkCallback(request, callback, handler);
                        registered.add(callback);
                        return Unit.INSTANCE;
                    });
                    IllegalStateException failure = new IllegalStateException("Отказ второй регистрации");
                    assertSame(failure, assertThrows(IllegalStateException.class, () ->
                            registrations.register(rejected, callback -> {
                                assertSame(rejected, callback);
                                throw failure;
                            })));
                    assertTrue(handler.post(appWork));
                    assertFalse(appWork.isDone());
                } finally {
                    registrations.takeCleanup().invoke(error -> {
                        throw new AssertionError(error);
                    });
                }
                assertEquals(1, registered.size());
                assertSame(first, registered.get(0));
                assertEquals(1, attemptedRemovals.size());
                assertSame(first, attemptedRemovals.get(0));
                return null;
            });

            assertTrue(handler.post(registrationAndCleanup));
            registrationAndCleanup.get(5, TimeUnit.SECONDS);
            appWork.get(5, TimeUnit.SECONDS);
        } finally {
            thread.quitSafely();
            thread.join(5_000);
            assertFalse("Тестовый HandlerThread не завершился", thread.isAlive());
        }
    }
}
