package research.importstore

import java.io.DataInputStream
import java.io.IOException
import java.nio.file.Files
import java.nio.file.NoSuchFileException
import java.nio.file.Path
import java.nio.file.Paths
import java.security.MessageDigest
import java.util.UUID
import java.util.concurrent.TimeUnit

private val members = ImportFile.values()

fun main(args: Array<String>) {
    val root = Paths.get(args[0])
    if (args.size == 2) {
        interruptedPublisher(root, args[1])
        error("Дочерний процесс дошёл до конца публикации")
    }
    println("PROVIDER ${root.fileSystem.provider().javaClass.simpleName}; FS ${Files.getFileStore(root).type()}")
    successfulReplacement(Files.createDirectory(root.resolve("success")))
    restartAfterHalt(Files.createDirectory(root.resolve("partial")), "partial", 1)
    restartAfterHalt(Files.createDirectory(root.resolve("pre-move")), "pre-move", members.size)
    failedMove(Files.createDirectory(root.resolve("move-error")))
    rejectIncomplete(Files.createDirectory(root.resolve("incomplete")))
    rejectSameSizeCorruption(Files.createDirectory(root.resolve("same-size")))
    println("B03 PASS 6/6")
}

private fun sample(tag: String): Map<ImportFile, ByteArray> = members.associateWith { file ->
    "{\"fixture\":\"$tag\",\"part\":\"${file.name}\"}\n".toByteArray()
}

private fun visible(at: Path, expected: Map<ImportFile, ByteArray>, message: String): String {
    val snapshot = checkNotNull(ImportGenerationStore(at).readCurrent()) { message }
    val digest = MessageDigest.getInstance("SHA-256")
    for (file in members) {
        val actual = snapshot.bytes(file)
        check(actual.contentEquals(expected.getValue(file))) { "$message, part=${file.name}" }
        digest.update(actual)
    }
    return digest.digest().joinToString("") { "%02x".format(it) }
}

private fun successfulReplacement(root: Path) {
    val old = sample("old")
    val preview = sample("preview")
    val mutableInput = sample("preview").toMutableMap()
    val prepared = PreparedImportSnapshot(mutableInput)
    mutableInput.getValue(ImportFile.KEYS).fill(0)
    mutableInput.clear()
    prepared.bytes(ImportFile.PROFILES).fill(0)

    val store = ImportGenerationStore(root)
    check(store.readCurrent() == null)
    store.publish(PreparedImportSnapshot(old))
    val pinned = publishedDirectory(root)
    val before = visible(root, old, "Отсутствует исходный снимок")
    var beforeReplacement: String? = null
    store.publish(prepared) { stage ->
        if (stage == PublicationStage.POINTER_SYNCED) {
            beforeReplacement = visible(root, old, "Нарушена видимость до замены")
        }
    }
    check(beforeReplacement == before)
    val after = visible(root, preview, "Подготовленный снимок изменился")
    check(publishedDirectory(root) != pinned)
    check(members.all { Files.readAllBytes(pinned.resolve(it.fileName)).contentEquals(old.getValue(it)) })
    println("PASS replace old=$before before_move=$beforeReplacement after_move=$after retained_old_files=${members.size}")
}

private fun interruptedPublisher(root: Path, point: String) {
    var files = 0
    ImportGenerationStore(root).publish(PreparedImportSnapshot(sample("interrupted"))) { stage ->
        if (stage == PublicationStage.FILE_SYNCED) files++
        val halt = when (point) {
            "partial" -> stage == PublicationStage.FILE_SYNCED && files == 1
            "pre-move" -> stage == PublicationStage.POINTER_SYNCED
            else -> error("Неизвестный сценарий")
        }
        if (halt) {
            println("point=$point files=$files stage=${stage.name}")
            System.out.flush()
            Runtime.getRuntime().halt(73)
        }
    }
}

private fun restartAfterHalt(root: Path, point: String, written: Int) {
    val old = sample("old")
    ImportGenerationStore(root).publish(PreparedImportSnapshot(old))
    val initialPointer = Files.readAllBytes(root.resolve("current"))
    val pinned = publishedDirectory(root)
    val executable = Paths.get(System.getProperty("java.home"), "bin", "java").toString()
    val child = ProcessBuilder(executable, "-cp", System.getProperty("java.class.path"),
        "research.importstore.ImportGenerationStoreTestKt", root.toString(), point)
        .redirectErrorStream(true)
        .start()
    if (!child.waitFor(15, TimeUnit.SECONDS)) {
        child.destroyForcibly().waitFor(5, TimeUnit.SECONDS)
        error("Тайм-аут дочернего процесса: $point")
    }
    val trace = child.inputStream.bufferedReader().use { it.readText().trim() }
    val stage = if (point == "partial") PublicationStage.FILE_SYNCED else PublicationStage.POINTER_SYNCED
    check(child.exitValue() == 73 && trace == "point=$point files=$written stage=${stage.name}") { trace }
    val orphan = Files.newDirectoryStream(root, "gen-*").use { entries -> entries.single { it != pinned } }
    check(Files.newDirectoryStream(orphan).use { it.count() } == written)
    check(Files.newDirectoryStream(root, ".current-*.tmp").use { it.count() } == if (point == "partial") 0 else 1)
    check(Files.readAllBytes(root.resolve("current")).contentEquals(initialPointer))
    val digest = visible(root, old, "После завершения процесса выбран неверный снимок")
    println("PASS halt exit=73 $trace orphan_files=$written visible=$digest")
}

private fun failedMove(root: Path) {
    val old = sample("old")
    val store = ImportGenerationStore(root)
    store.publish(PreparedImportSnapshot(old))
    val current = root.resolve("current")
    val before = Files.readAllBytes(current)
    val failure = rejected {
        store.publish(PreparedImportSnapshot(sample("discard"))) { stage ->
            if (stage == PublicationStage.POINTER_SYNCED) {
                val pending = Files.newDirectoryStream(root, ".current-*.tmp").use { it.single() }
                Files.delete(pending)
            }
        }
    }
    check(failure is NoSuchFileException)
    check(Files.readAllBytes(current).contentEquals(before))
    val digest = visible(root, old, "Ошибка MOVE изменила опубликованный снимок")
    println("PASS move_error type=${failure.javaClass.simpleName} unchanged=$digest")
}

private fun rejectIncomplete(root: Path) {
    val store = ImportGenerationStore(root)
    store.publish(PreparedImportSnapshot(sample("old")))
    store.publish(PreparedImportSnapshot(sample("preview")))
    val selected = publishedDirectory(root)
    val path = selected.resolve(ImportFile.PROFILES.fileName)
    Files.write(path, byteArrayOf(1))
    val truncated = rejected { store.readCurrent() }
    check(truncated.message == "Неполный файл поколения: profiles.json")
    Files.delete(path)
    check(rejected { store.readCurrent() } is NoSuchFileException)
    Files.write(root.resolve("current"), byteArrayOf(1))
    val brokenPointer = rejected { store.readCurrent() }
    check(brokenPointer is java.io.EOFException)
    println("PASS incomplete truncated=IOException missing=NoSuchFileException pointer=EOFException")
}

private fun publishedDirectory(root: Path): Path =
    DataInputStream(Files.newInputStream(root.resolve("current"))).use { record ->
        root.resolve("gen-${UUID(record.readLong(), record.readLong())}")
    }

private fun rejectSameSizeCorruption(root: Path) {
    val expected = sample("preview")
    val store = ImportGenerationStore(root)
    store.publish(PreparedImportSnapshot(sample("old")))
    store.publish(PreparedImportSnapshot(expected))
    val selected = publishedDirectory(root)
    val current = root.resolve("current")
    val pointer = Files.readAllBytes(current)
    val original = visible(root, expected, "Отсутствует снимок для проверки целостности")
    for (file in members) {
        val correct = expected.getValue(file)
        val corrupted = correct.copyOf()
        corrupted[0] = (corrupted[0].toInt() xor 1).toByte()
        val path = selected.resolve(file.fileName)
        Files.write(path, corrupted)
        check(Files.size(path) == correct.size.toLong())
        val failure = rejected { store.readCurrent() }
        check(failure.message == "Нарушена целостность файла поколения: ${file.fileName}")
        check(Files.readAllBytes(current).contentEquals(pointer))
        Files.write(path, correct)
        check(visible(root, expected, "Исправный снимок не читается") == original)
        println("B03-REV-001 REJECTED component=${file.fileName} length=${correct.size} pointer_unchanged=true")
    }
}

private fun rejected(action: () -> Unit): IOException {
    try {
        action()
    } catch (failure: IOException) {
        return failure
    }
    error("Ожидался отказ чтения или записи")
}
