package org.adaptivedpi.android.vpn

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ForegroundNoticeTest {
    @Test fun acceptedStopUpdatesOnceEvenWithUnchangedLanguage() {
        for (experiment in listOf(false, true)) {
            val active = ForegroundNotice("A", experiment, "ru", stopping = false)
            assertEquals("A", active.stopSessionId)
            assertNull(active.updateFor("A", stopping = false, languageTags = "ru"))

            val stopping = checkNotNull(active.updateFor("A", stopping = true, languageTags = "ru"))
            assertTrue(stopping.stopping)
            assertEquals(experiment, stopping.experiment)
            assertNull(stopping.stopSessionId)
            assertNull(stopping.updateFor("A", stopping = true, languageTags = "ru"))
            assertNull(stopping.updateFor("A", stopping = false, languageTags = "de"))
        }
    }

    @Test fun firstNoticeDuringShutdownHasNoStopAction() {
        val first = ForegroundNotice("A", experiment = true, languageTags = "es", stopping = true)
        assertNull(first.stopSessionId)
        assertNull(first.updateFor("A", stopping = true, languageTags = "en"))
        val detached = ForegroundNotice(null, false, "en", stopping = false)
        assertNull(detached.stopSessionId)
        assertNull(detached.updateFor(null, stopping = true, languageTags = "ru"))
    }

    @Test fun lateNoticeCannotUpdateAfterDetachOrReplaceNewOwner() {
        val old = ForegroundNotice("A", true, "ru", stopping = false)
        assertNull(old.updateFor(null, stopping = true, languageTags = "ru"))
        assertNull(old.updateFor("B", stopping = true, languageTags = "ru"))
        assertNull(old.updateFor("B", stopping = false, languageTags = "es"))

        val current = ForegroundNotice("B", false, "ru", stopping = false)
        val translated = checkNotNull(current.updateFor("B", stopping = false, languageTags = "es"))
        assertEquals("es", translated.languageTags)
        assertFalse(translated.stopping)
        assertEquals("B", translated.stopSessionId)
    }
}

class ForegroundNoticeRefreshTest {
    private val active = ForegroundNotice("A", false, "ru", stopping = false)
    private val stopping = checkNotNull(active.updateFor("A", stopping = true, languageTags = "ru"))

    @Test fun ordinaryStopRespectsVisibility() {
        assertFalse(stopping.shouldPublish(stopDuringPublication = false) { false })
        assertTrue(stopping.shouldPublish(stopDuringPublication = false) { true })
    }

    @Test fun onlyOverlappingStopCanSkipVisibility() {
        assertTrue(stopping.shouldPublish(stopDuringPublication = true) { error("Публикация ещё не видна") })
        assertFalse(active.shouldPublish(stopDuringPublication = true) { false })
    }

    @Test fun failedStopUpdateIsReportedOnceAndRetiresSnapshot() {
        val failure = SecurityException()
        val errors = mutableListOf<Throwable>()
        var attempts = 0
        val next = active.refresh(stopping = true, onStopFailure = { errors.add(it) }) {
            attempts++
            throw failure
        }
        assertNull(next)
        assertEquals(1, attempts)
        assertEquals(listOf(failure), errors)
    }

    @Test fun skippedOrSuccessfulStopRetiresSnapshotWithoutFailure() {
        assertNull(active.refresh(true, { throw it }) { null })
        assertNull(active.refresh(true, { throw it }) { stopping })
    }

    @Test fun languageFailureKeepsSnapshotWithoutStopWarning() {
        assertEquals(active, active.refresh(false, { throw it }) { error("language") })
    }
}
