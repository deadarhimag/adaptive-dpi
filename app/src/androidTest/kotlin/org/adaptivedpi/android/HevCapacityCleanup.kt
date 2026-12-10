package org.adaptivedpi.android

import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.withContext

/** После отмены проверяет Stop и отдельно закрывает сокеты UID фикстуры. */
internal suspend fun finishHevCapacityCleanup(
    primary: Throwable?,
    stop: suspend () -> Unit,
    closeSockets: suspend () -> Unit,
) = withContext(NonCancellable) {
    var failure = primary
    for (cleanup in listOf(stop, closeSockets)) {
        try {
            cleanup()
        } catch (error: Throwable) {
            if (failure == null) {
                failure = error
            } else if (failure !== error) {
                failure.addSuppressed(error)
            }
        }
    }
    if (primary == null) failure?.let { throw it }
}
