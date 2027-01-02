package org.adaptivedpi.android.vpn

import org.junit.Rule
import org.junit.Assert.assertEquals
import org.junit.Assert.assertSame
import org.junit.Assert.assertThrows
import org.junit.Test

class VpnCallbackRegistrationsTest {
    @get:Rule(order = Int.MIN_VALUE)
    internal val evidence = VpnTestEvidence()

    @Test
    fun failedRegistrationLeavesOnlyTheSuccessfullyRegisteredInstanceForCleanup() {
        val selected = Callback("N")
        val rejected = Callback("N")
        val failure = IllegalStateException("Отказ второй регистрации")
        val attempts = mutableListOf<Callback>()
        val removed = mutableListOf<Callback>()
        val registrations = VpnCallbackRegistrations<Callback> { removed.add(it) }

        registrations.register(selected) { attempts.add(it) }
        val error = assertThrows(IllegalStateException::class.java) {
            registrations.register(rejected) {
                attempts.add(it)
                throw failure
            }
        }

        assertSame(failure, error)
        assertEquals(2, attempts.size)
        assertSame(selected, attempts[0])
        assertSame(rejected, attempts[1])
        val cleanup = registrations.takeCleanup()
        registrations.takeCleanup().invoke { throw AssertionError(it) }
        assertEquals(0, removed.size)

        cleanup { throw AssertionError(it) }
        assertSame(selected, removed.single())
    }

    @Test
    fun detachedCleanupUsesOnlyItsInstancesAndContinuesAfterAnUnregisterFailure() {
        val firstA = Callback("N")
        val secondA = Callback("N")
        val firstB = Callback("N")
        val failure = IllegalStateException("Отказ снятия первой регистрации")
        val attemptedRemovals = mutableListOf<Callback>()
        val errors = mutableListOf<Throwable>()
        val unregister: (Callback) -> Unit = {
            attemptedRemovals.add(it)
            if (it === firstA) throw failure
        }
        val registrationsA = VpnCallbackRegistrations(unregister)
        val registrationsB = VpnCallbackRegistrations(unregister)

        registrationsA.register(firstA) {}
        registrationsA.register(secondA) {}
        val cleanupA = registrationsA.takeCleanup()
        registrationsB.register(firstB) {}
        cleanupA { errors.add(it) }

        assertSame(failure, errors.single())
        assertEquals(2, attemptedRemovals.size)
        assertSame(firstA, attemptedRemovals[0])
        assertSame(secondA, attemptedRemovals[1])

        val cleanupB = registrationsB.takeCleanup()
        cleanupB { throw AssertionError(it) }
        assertEquals(3, attemptedRemovals.size)
        assertSame(firstB, attemptedRemovals[2])
    }

    private data class Callback(val network: String)
}
