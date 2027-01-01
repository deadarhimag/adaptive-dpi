package org.adaptivedpi.android

import java.io.File
import java.io.FileOutputStream
import java.nio.file.Files
import java.nio.file.LinkOption.NOFOLLOW_LINKS
import java.nio.file.NoSuchFileException
import java.nio.file.StandardCopyOption.ATOMIC_MOVE
import java.nio.file.StandardCopyOption.REPLACE_EXISTING
import java.nio.file.attribute.BasicFileAttributes
import java.util.UUID

private const val POINTER = ".current"
private const val PREFIX = "generation-"
private val generationName = Regex("generation-[0-9a-f-]{36}")
private val snapshotName = Regex("[0-9a-f-]{36}\\.txt(?:\\.tmp|\\.writing)?")

private fun File.blockMarker() = File(parentFile, "$name.blocked")

private fun File.hasBlockMarker(): Boolean = try {
    Files.readAttributes(blockMarker().toPath(), BasicFileAttributes::class.java, NOFOLLOW_LINKS)
    true
} catch (_: NoSuchFileException) {
    false
}

internal fun File.resolvePendingGeneration(): File? {
    if (hasBlockMarker()) return null
    val pointer = File(this, POINTER).toPath()
    val name = try {
        val attrs = Files.readAttributes(pointer, BasicFileAttributes::class.java, NOFOLLOW_LINKS)
        check(attrs.isRegularFile && attrs.size() == (PREFIX.length + 36).toLong())
        Files.newBufferedReader(pointer, Charsets.UTF_8).use { it.readLine() }
    } catch (_: NoSuchFileException) {
        return this
    }
    check(name != null && generationName.matches(name))
    return File(this, name)
}

internal data class PendingExportClear(
    val rotated: Boolean,
    val deleted: Boolean,
    val restartSafe: Boolean = rotated || deleted,
)

/** Вызывается под монитором владельца снимков. Корневой каталог до первого сброса — прежний формат. */
internal fun rotatePendingGeneration(
    root: File,
    deleteSnapshot: (File) -> Boolean = ::deleteOwnedSnapshot,
    persistBlock: (File) -> Boolean = ::writeBlockMarker,
): PendingExportClear {
    val pointer = File(root, POINTER)
    val temporary = File(root, "$POINTER.tmp")
    val next = "$PREFIX${UUID.randomUUID()}"
    val pointerSaved = runCatching {
        Files.createDirectories(root.toPath())
        check(Files.isDirectory(root.toPath(), NOFOLLOW_LINKS))
        check(deleteOwnedSnapshot(temporary))
        FileOutputStream(temporary).use {
            it.write(next.toByteArray(Charsets.UTF_8))
            it.fd.sync()
        }
        Files.move(temporary.toPath(), pointer.toPath(), ATOMIC_MOVE, REPLACE_EXISTING)
    }.isSuccess
    // Указатель и резервная блокировка лежат в разных каталогах.
    val blocked = !pointerSaved && persistBlock(root)
    val deleted = runCatching {
        check(Files.isDirectory(root.toPath(), NOFOLLOW_LINKS))
        val entries = checkNotNull(root.listFiles())
        val legacy = entries.filter { snapshotName.matches(it.name) }
        val generations = entries.filter { generationName.matches(it.name) && it.name != next }
        val results = generations.map { directory ->
            runCatching {
                check(Files.isDirectory(directory.toPath(), NOFOLLOW_LINKS))
                val children = checkNotNull(directory.listFiles())
                val owned = children.filter { snapshotName.matches(it.name) }
                check(owned.map(deleteSnapshot).all { it })
                // Защищённые посторонние файлы могут сохранять сам каталог.
                if (owned.size == children.size) Files.deleteIfExists(directory.toPath())
            }.isSuccess
        } + legacy.map(deleteSnapshot)
        results.all { it }
    }.getOrDefault(false)
    val ready = pointerSaved && deleteOwnedSnapshot(root.blockMarker())
    val temporaryDeleted = deleteOwnedSnapshot(temporary)
    return PendingExportClear(ready, deleted && temporaryDeleted, pointerSaved || blocked || deleted)
}

private fun writeBlockMarker(root: File): Boolean = runCatching {
    if (!root.hasBlockMarker()) Files.createFile(root.blockMarker().toPath())
    true
}.getOrDefault(false)

private fun deleteOwnedSnapshot(file: File): Boolean = runCatching {
    val path = file.toPath()
    if (Files.exists(path, NOFOLLOW_LINKS)) check(Files.isRegularFile(path, NOFOLLOW_LINKS))
    Files.deleteIfExists(path)
}.isSuccess
