package org.adaptivedpi.research.p07

import java.io.ByteArrayOutputStream
import java.io.IOException
import java.io.InputStream
import java.nio.file.Files
import java.nio.file.NoSuchFileException
import java.nio.file.Path

internal enum class SnapshotFile(val fileName: String) {
    PROFILES("profiles.json"),
    KEYS("keys.json"),
    OVERRIDES("overrides.json"),
    BUDGETS("budgets.json"),
    CAPABILITIES("capabilities.json"),
}

internal sealed interface LoadResult<out T> {
    data class Loaded<T>(val snapshot: T) : LoadResult<T>
    data object Empty : LoadResult<Nothing>
    data object Corrupt : LoadResult<Nothing>
    data object TooLarge : LoadResult<Nothing>
    data object ReadFailed : LoadResult<Nothing>
}

/** Возвращает полный снимок либо null, если хотя бы один вход повреждён. */
internal fun interface SnapshotCodec<T : Any> {
    fun decode(files: Map<SnapshotFile, ByteArray>): T?
}

/**
 * Каталог и состав снимка выбирает владелец хранилища. Каждый файл данного
 * состава обязателен. Нулевые файлы и отсутствующие файлы обрабатываются
 * здесь, а синтаксис и совместимость формата проверяет codec.
 */
internal class ProfileSnapshotIngress<T : Any>(
    private val limitBytes: Int,
    private val codec: SnapshotCodec<T>,
    private val openFile: (Path) -> InputStream = { Files.newInputStream(it) },
) {
    init {
        require(limitBytes > 0)
    }

    fun load(directory: Path, expectedFiles: Set<SnapshotFile>): LoadResult<T> {
        require(expectedFiles.isNotEmpty())
        val files = mutableMapOf<SnapshotFile, ByteArray>()
        val chunk = ByteArray(minOf(limitBytes, 8192))
        var remaining = limitBytes
        var missingCount = 0

        try {
            for (file in expectedFiles) {
                val input = try {
                    openFile(directory.resolve(file.fileName))
                } catch (_: NoSuchFileException) {
                    missingCount++
                    continue
                }
                input.use {
                    val contents = ByteArrayOutputStream(0)
                    while (remaining > 0) {
                        val count = input.read(chunk, 0, minOf(chunk.size, remaining))
                        if (count == -1) break
                        contents.write(chunk, 0, count)
                        remaining -= count
                    }
                    // Один байт отличает точное попадание в лимит от переполнения.
                    if (remaining == 0 && input.read() != -1) return LoadResult.TooLarge
                    files[file] = contents.toByteArray()
                }
            }
        } catch (_: IOException) {
            return LoadResult.ReadFailed
        }

        if (missingCount == expectedFiles.size) return LoadResult.Empty
        if (missingCount > 0) return LoadResult.Corrupt
        if (files.values.all { it.isEmpty() }) return LoadResult.Empty
        if (files.values.any { it.isEmpty() }) return LoadResult.Corrupt
        val decoded = codec.decode(files) ?: return LoadResult.Corrupt
        return LoadResult.Loaded(decoded)
    }
}
