package org.adaptivedpi.research.p08

import org.adaptivedpi.android.vpn.storage.writeAtomicFile
import org.adaptivedpi.research.p07.LoadResult
import org.adaptivedpi.research.p07.ProfileSnapshotIngress
import org.adaptivedpi.research.p07.SnapshotCodec
import org.adaptivedpi.research.p07.SnapshotFile
import java.io.File
import java.nio.file.Files
import java.nio.file.Path

internal interface ProfileCodec<T : Any> {
    fun encode(snapshot: T): ByteArray
    fun decode(bytes: ByteArray): T?
}

internal class PreparedProfileSnapshot(encoded: ByteArray) {
    private val bytes = encoded.copyOf()
    val sizeBytes: Int get() = bytes.size

    init {
        require(bytes.isNotEmpty())
    }

    fun writeTo(file: File) = writeAtomicFile(file, bytes)
}

internal interface ProfileStore<T : Any> {
    fun load(): LoadResult<T>
    fun save(snapshot: PreparedProfileSnapshot)
}

/**
 * Владеет локальным profiles.json. Адаптер передаёт каталог analysis,
 * а планировщик последовательно вызывает save с допущенным к записи снимком.
 */
internal class FileProfileStore<T : Any>(
    private val directory: Path,
    private val readLimitBytes: Int,
    private val codec: ProfileCodec<T>,
) : ProfileStore<T> {
    private val file = SnapshotFile.PROFILES
    private val target = directory.resolve(file.fileName)

    init {
        require(readLimitBytes > 0)
    }

    /** Размер относится к тем же неизменяемым байтам, которые получит save. */
    fun prepare(snapshot: T) = PreparedProfileSnapshot(codec.encode(snapshot))

    override fun save(snapshot: PreparedProfileSnapshot) = snapshot.writeTo(target.toFile())

    override fun load(): LoadResult<T> {
        var opened = false
        val ingress = ProfileSnapshotIngress(readLimitBytes, SnapshotCodec { codec.decode(it.getValue(file)) }) { path ->
            Files.newInputStream(path).also { opened = true }
        }
        val result = ingress.load(directory, setOf(file))
        // Опубликованный profiles.json нулевой длины означает повреждение.
        return if (opened && result == LoadResult.Empty) LoadResult.Corrupt else result
    }
}
