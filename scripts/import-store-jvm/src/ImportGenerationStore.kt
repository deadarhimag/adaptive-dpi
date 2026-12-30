package research.importstore

import java.io.DataInputStream
import java.io.DataOutputStream
import java.io.FileOutputStream
import java.io.IOException
import java.nio.file.Files
import java.nio.file.LinkOption.NOFOLLOW_LINKS
import java.nio.file.NoSuchFileException
import java.nio.file.Path
import java.nio.file.StandardCopyOption.ATOMIC_MOVE
import java.nio.file.StandardCopyOption.REPLACE_EXISTING
import java.nio.file.attribute.BasicFileAttributes
import java.security.MessageDigest
import java.util.UUID

// Порядок файлов задаёт порядок записей размера и SHA-256 в указателе.
internal enum class ImportFile(val fileName: String) {
    PROFILES("profiles.json"),
    KEYS("keys.json"),
    OVERRIDES("overrides.json"),
    BUDGETS("budgets.json"),
    CAPABILITIES("capabilities.json"),
}

internal class PreparedImportSnapshot(parts: Map<ImportFile, ByteArray>) {
    private val files = ImportFile.values().associateWith { requireNotNull(parts[it]).copyOf() }

    fun bytes(file: ImportFile): ByteArray = files.getValue(file).copyOf()
}

internal enum class PublicationStage { FILE_SYNCED, POINTER_SYNCED }

/** Изолированное ядро для уже подготовленного снимка и частного каталога analysis. */
internal class ImportGenerationStore(private val analysis: Path) {
    private val current = analysis.resolve("current")

    private class FileStamp(val size: Int, val sha256: ByteArray)

    fun publish(
        snapshot: PreparedImportSnapshot,
        afterStage: (PublicationStage) -> Unit = {},
    ) {
        Files.createDirectories(analysis)
        val id = UUID.randomUUID()
        val generation = Files.createDirectory(analysis.resolve("gen-$id"))
        val digest = MessageDigest.getInstance("SHA-256")
        val stamps = ImportFile.values().map { file ->
            val bytes = snapshot.bytes(file)
            val stamp = FileStamp(bytes.size, digest.digest(bytes))
            FileOutputStream(generation.resolve(file.fileName).toFile()).use { output ->
                output.write(bytes)
                output.fd.sync()
            }
            afterStage(PublicationStage.FILE_SYNCED)
            stamp
        }

        val pending = Files.createTempFile(analysis, ".current-", ".tmp")
        FileOutputStream(pending.toFile()).use { output ->
            val record = DataOutputStream(output)
            record.writeLong(id.mostSignificantBits)
            record.writeLong(id.leastSignificantBits)
            for (stamp in stamps) {
                record.writeInt(stamp.size)
                record.write(stamp.sha256)
            }
            output.fd.sync()
        }
        afterStage(PublicationStage.POINTER_SYNCED)
        // Единственная точка публикации. При отказе провайдера запасного способа замены нет.
        Files.move(pending, current, ATOMIC_MOVE, REPLACE_EXISTING)
    }

    fun readCurrent(): PreparedImportSnapshot? {
        val input = try {
            Files.newInputStream(current, NOFOLLOW_LINKS)
        } catch (_: NoSuchFileException) {
            return null
        }
        val files = ImportFile.values()
        val digest = MessageDigest.getInstance("SHA-256")
        val (id, stamps) = DataInputStream(input).use { record ->
            val id = UUID(record.readLong(), record.readLong())
            val stamps = files.associateWith {
                FileStamp(record.readInt(), ByteArray(digest.digestLength).also(record::readFully))
            }
            if (stamps.values.any { it.size < 0 } || record.read() != -1) {
                throw IOException("Некорректный указатель поколения импорта")
            }
            id to stamps
        }
        val generation = analysis.resolve("gen-$id")
        if (!Files.isDirectory(generation, NOFOLLOW_LINKS)) {
            throw IOException("Каталог опубликованного поколения недоступен")
        }
        return PreparedImportSnapshot(files.associateWith { file ->
            val path = generation.resolve(file.fileName)
            val stamp = stamps.getValue(file)
            val expectedSize = stamp.size
            val attributes = Files.readAttributes(path, BasicFileAttributes::class.java, NOFOLLOW_LINKS)
            if (!attributes.isRegularFile || attributes.size() != expectedSize.toLong()) {
                throw IOException("Неполный файл поколения: ${file.fileName}")
            }
            val bytes = ByteArray(expectedSize)
            DataInputStream(Files.newInputStream(path, NOFOLLOW_LINKS)).use { data ->
                data.readFully(bytes)
                if (data.read() != -1) throw IOException("Изменился размер файла: ${file.fileName}")
            }
            if (!digest.digest(bytes).contentEquals(stamp.sha256)) {
                throw IOException("Нарушена целостность файла поколения: ${file.fileName}")
            }
            bytes
        })
    }
}
