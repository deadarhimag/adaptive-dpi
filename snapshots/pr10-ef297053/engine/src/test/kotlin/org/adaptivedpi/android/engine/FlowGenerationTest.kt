package org.adaptivedpi.android.engine

import org.adaptivedpi.android.engine.flow.FlowKey
import org.adaptivedpi.android.engine.flow.FlowObservationGeneration
import org.adaptivedpi.android.engine.flow.FlowObserver
import org.adaptivedpi.android.engine.flow.FlowOutcomeRecorder
import org.adaptivedpi.android.engine.flow.FlowPipeline
import org.adaptivedpi.android.engine.flow.FlowRecord
import org.adaptivedpi.android.engine.flow.FlowTracker
import org.adaptivedpi.android.engine.flow.UdpRecord
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.adaptivedpi.android.testing.JvmMethodJournal
import org.junit.Test
import org.junit.Rule
import java.net.InetAddress
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

class FlowGenerationTest {
    @get:Rule(order = Int.MIN_VALUE) val methodJournal = JvmMethodJournal.forEngine()

    private fun evidence() = JvmMethodEvidence(methodJournal)
    @Test
    fun measurementDelayedUntilAfterClearRaisesNewPeakWithoutDoubleCounting() {
        val trace = evidence()
        val source = FlowObservationGeneration()
        val captured = CountDownLatch(1)
        val measure = CountDownLatch(1)
        val first = AtomicBoolean(true)
        val samples = CopyOnWriteArrayList<Pair<Long, Int>>()
        var recorder = FlowOutcomeRecorder()
        fun <T> pauseBeforeFirstMeasurement(value: T): T {
            if (first.compareAndSet(true, false)) {
                captured.countDown()
                trace.await("resume-first-measurement", measure, 5_000, assertion = false)
            }
            return value
        }
        val observer = object : FlowObserver {
            override val generation get() = pauseBeforeFirstMeasurement(source)
            // Старая реализация сначала считывала само число поколения.
            override val epoch get() = pauseBeforeFirstMeasurement(source.current)
            override fun onOutcome(outcome: FlowRecord) = Unit
            override fun onActive(active: Int, epoch: Long) {
                samples.add(epoch to active)
                if (epoch == source.current) recorder.onActive(active)
            }
        }
        val pipeline = FlowPipeline(observer, {})
        val key = FlowKey(InetAddress.getByAddress(byteArrayOf(127, 0, 0, 1)), 443)
        val executor = Executors.newSingleThreadExecutor()
        try {
            val a = executor.submit<FlowTracker> { pipeline.begin(key, 0, epoch = 0) }
            trace.await("capture-before-clear", captured, 5_000)
            source.advance()
            recorder = FlowOutcomeRecorder()
            val b = pipeline.begin(key, 0, epoch = source.current)
            assertEquals(listOf(1L to 1), samples.toList())
            assertEquals(1, recorder.snapshot().peakActive)

            measure.countDown()
            val resumed = trace.result("complete-first-flow", a, 5_000)
            assertEquals(listOf(1L to 1, 1L to 2), samples.toList())
            assertEquals(2, recorder.snapshot().peakActive)
            resumed.finish()
            b.finish()
            pipeline.begin(key, 0).finish()
            assertEquals(listOf(1L to 1, 1L to 2, 1L to 1), samples.toList())
        } finally {
            measure.countDown()
            executor.shutdownNow()
        }
    }

    @Test
    fun delayedPeakSampleCarriesItsMeasurementGenerationAndKeepsTheActiveCount() {
        val trace = evidence()
        val measured = CountDownLatch(1)
        val resume = CountDownLatch(1)
        val samples = CopyOnWriteArrayList<Pair<Long, Int>>()
        val flowGeneration = FlowObservationGeneration()
        val observer = object : FlowObserver {
            override val generation = flowGeneration
            override fun onOutcome(outcome: FlowRecord) = Unit
            override fun onActive(active: Int, epoch: Long) {
                if (epoch == 0L) {
                    measured.countDown()
                    trace.await("resume-delayed-peak-sample", resume, 5_000, assertion = false)
                }
                samples.add(epoch to active)
            }
        }
        val pipeline = FlowPipeline(observer, {})
        val key = FlowKey(InetAddress.getByAddress(byteArrayOf(127, 0, 0, 1)), 443)
        val executor = Executors.newSingleThreadExecutor()
        try {
            val pending = executor.submit<FlowTracker> { pipeline.begin(key, 0) }
            trace.await("measure-peak-before-clear", measured, 5_000)
            flowGeneration.advance()
            // Подключение началось раньше, а рабочий счётчик снят уже после очистки.
            val next = pipeline.begin(key, 0, epoch = 0)
            assertEquals(listOf(1L to 2), samples.toList())
            resume.countDown()
            trace.result("complete-delayed-flow", pending, 5_000).finish()
            next.finish()
            pipeline.begin(key, 0).finish()
            assertEquals(listOf(1L to 2, 0L to 1, 1L to 1), samples.toList())
        } finally {
            resume.countDown()
            executor.shutdownNow()
        }
    }

    @Test
    fun syntheticCountersRetainTheGenerationFromBeforeConnection() {
        val tcp = mutableListOf<Pair<Long, Long>>()
        val udp = mutableListOf<Pair<Long, Long>>()
        val flowGeneration = FlowObservationGeneration()
        val observer = object : FlowObserver {
            override val generation = flowGeneration
            override fun onOutcome(outcome: FlowRecord) = error("Нет поколения TCP")
            override fun onOutcome(outcome: FlowRecord, epoch: Long) {
                tcp.add(epoch to outcome.bytesFromServer)
            }
            override fun onUdp(association: UdpRecord, epoch: Long) {
                udp.add(epoch to association.outDatagrams)
            }
        }
        val pipeline = FlowPipeline(observer, {})
        val key = FlowKey(InetAddress.getByAddress(byteArrayOf(127, 0, 0, 1)), 443)
        val active = pipeline.begin(key, 0)
        active.receivedFromServer(18)
        val udpGeneration = pipeline.observationEpoch()
        flowGeneration.advance()
        assertTrue(tcp.isEmpty())
        active.finish()
        pipeline.udpEnded(UdpRecord(443, 7, 0), udpGeneration)
        val next = pipeline.begin(key, 0)
        next.receivedFromServer(5)
        next.finish()
        pipeline.udpEnded(UdpRecord(443, 2, 1), pipeline.observationEpoch())
        assertEquals(listOf(0L to 18L, 1L to 5L), tcp)
        assertEquals(listOf(0L to 7L, 1L to 2L), udp)
    }
}
