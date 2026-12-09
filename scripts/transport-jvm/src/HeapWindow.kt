package research.transport

import java.lang.management.ManagementFactory
import java.lang.management.MemoryPoolMXBean
import java.lang.management.MemoryType
import java.util.Base64

internal class HeapWindow {
    private val origin = System.nanoTime()
    private val reset = snapshot(resetPeaks = true)
    private val resetEnd = mark()

    fun mark(): Long = System.nanoTime() - origin

    fun finish(openStart: Long, cleanupEnd: Long): String {
        val final = snapshot(resetPeaks = false)
        val sampleEnd = mark()
        return """{"reset":$reset,"final":$final,"resetEnd":$resetEnd,"openStart":$openStart,"cleanupEnd":$cleanupEnd,"sampleEnd":$sampleEnd}"""
    }

    private fun snapshot(resetPeaks: Boolean): String = ManagementFactory.getMemoryPoolMXBeans()
        .filter { it.type == MemoryType.HEAP }
        .sortedBy { it.objectName.canonicalName }
        .joinToString(",", "[", "]") { pool ->
            val id = Base64.getUrlEncoder().withoutPadding()
                .encodeToString(pool.objectName.canonicalName.toByteArray(Charsets.UTF_8))
            val resetOk = resetPeaks && reset(pool)
            val used = pool.usage?.used
            val peak = pool.peakUsage?.used
            """["$id",$resetOk,$used,$peak]"""
        }

    private fun reset(pool: MemoryPoolMXBean): Boolean {
        if (!pool.isValid) return false
        return try {
            pool.resetPeakUsage()
            true
        } catch (_: SecurityException) {
            false
        } catch (_: UnsupportedOperationException) {
            false
        }
    }
}
