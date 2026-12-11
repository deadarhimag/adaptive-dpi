import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.runBlocking

fun main() = runBlocking {
    // The test releases a real subscriber using an explicit barrier.
    withTimeout(3_000) {
        val state = MutableStateFlow(0)
        val entered = CompletableDeferred<Unit>()
        val resume = CompletableDeferred<Unit>()
        val terminalSeen = CompletableDeferred<Unit>()
        val rendered = mutableListOf<Int>()
        val producerSamples = mutableListOf<Int>()
        val subscription = launch(start = CoroutineStart.UNDISPATCHED) {
            state.collect { value ->
                rendered += value
                if (value == 0) {
                    entered.complete(Unit)
                    resume.await()
                }
                if (value == 5) terminalSeen.complete(Unit)
            }
        }
        try {
            entered.await()
            for (counter in 1..5) {
                producerSamples += counter
                state.value = counter
            }
            val published = state.value
            check(published == producerSamples.last() && rendered == listOf(0))
            resume.complete(Unit)
            terminalSeen.await()
            check(rendered == listOf(0, 5))
            check(rendered.filter { it > 0 } != producerSamples)
            println("""{"case":"state_flow","producerSamples":$producerSamples,"published":$published,"collector":$rendered,"completeHistoryClaimRejected":true}""")
        } finally {
            resume.complete(Unit)
            subscription.cancelAndJoin()
        }
        check(subscription.isCompleted)

        val mailbox = Channel<Int>(capacity = 1)
        try {
            check(mailbox.trySend(1).isSuccess)
            check(mailbox.trySend(2).isFailure)
            check(mailbox.receive() == 1)
            check(mailbox.tryReceive().isFailure)
            println("""{"case":"bounded_channel","firstAccepted":true,"secondRejectedWhileFull":true,"drained":true}""")
        } finally {
            mailbox.cancel()
        }
        check(mailbox.trySend(3).isClosed)
        println("""{"case":"complete","subscriberJoined":true,"mailboxClosed":true,"status":"PASS"}""")
    }
}
