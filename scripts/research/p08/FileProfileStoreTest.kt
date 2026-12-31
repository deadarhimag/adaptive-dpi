package org.adaptivedpi.research.p08

import com.sun.nio.file.ExtendedOpenOption.NOSHARE_DELETE
import org.adaptivedpi.research.p07.LoadResult
import java.io.IOException
import java.nio.channels.FileChannel
import java.nio.file.FileSystemException
import java.nio.file.Files
import java.nio.file.Path
import java.nio.file.StandardOpenOption.READ
import kotlin.io.path.ExperimentalPathApi
import kotlin.io.path.deleteRecursively

private data class FixtureProfile(val revision: Int)

private class FixtureCodec : ProfileCodec<FixtureProfile> {
    var decodeCalls = 0
        private set

    override fun encode(snapshot: FixtureProfile) = "fixture:${snapshot.revision}\n".toByteArray()

    override fun decode(bytes: ByteArray): FixtureProfile? {
        decodeCalls++
        return Regex("""fixture:(\d+)\n""").matchEntire(bytes.decodeToString())
            ?.groupValues?.get(1)?.toIntOrNull()?.let(::FixtureProfile)
    }
}

private val initial = FixtureProfile(1)
private val updated = FixtureProfile(2)

@OptIn(ExperimentalPathApi::class)
fun main() {
    val root = Files.createTempDirectory("p08-")
    try {
        println("P08 filesystem=${Files.getFileStore(root).type()}")
        val cases = listOf(
            "P08-01" to ::roundTrip,
            "P08-02" to ::failedReplacement,
            "P08-03" to ::differentLoadOutcomes,
            "P08-04" to ::failedFirstSave,
        )
        for ((id, run) in cases) {
            run(root.resolve(id).resolve("analysis"))
            println("$id PASS")
        }
        println("P08 PASS cases=${cases.size}")
    } finally {
        root.deleteRecursively()
    }
}

private fun owner(directory: Path, limit: Int = 64, codec: FixtureCodec = FixtureCodec()) =
    FileProfileStore(directory, limit, codec)

private fun roundTrip(directory: Path) {
    val writer = owner(directory)
    val prepared = writer.prepare(initial)
    val expected = "fixture:1\n".toByteArray()
    check(prepared.sizeBytes == expected.size)
    writer.save(prepared)
    check(Files.readAllBytes(directory.resolve("profiles.json")).contentEquals(expected))
    check(owner(directory).load() == LoadResult.Loaded(initial))

    writer.save(writer.prepare(updated))
    check(owner(directory).load() == LoadResult.Loaded(updated))
    check(!Files.exists(directory.resolve("profiles.json.tmp")))
}

private fun failedReplacement(directory: Path) {
    val writer = owner(directory)
    writer.save(writer.prepare(initial))
    val target = directory.resolve("profiles.json")
    val temporary = directory.resolve("profiles.json.tmp")
    val before = Files.readAllBytes(target)
    val prepared = writer.prepare(updated)

    // Провайдер Windows запрещает переименование цели, пока открыт этот дескриптор.
    FileChannel.open(target, READ, NOSHARE_DELETE).use {
        val failure = runCatching { writer.save(prepared) }.exceptionOrNull()
        check(failure is FileSystemException &&
            failure.file == temporary.toString() && failure.otherFile == target.toString()
        ) { "Провайдер должен отклонить замену цели уже записанным временным файлом" }
        check(Files.readAllBytes(target).contentEquals(before))
        check(owner(directory).load() == LoadResult.Loaded(initial))
    }
    check(!Files.exists(temporary))
    writer.save(prepared)
    check(owner(directory).load() == LoadResult.Loaded(updated))
}

private fun differentLoadOutcomes(directory: Path) {
    check(owner(directory).load() == LoadResult.Empty)
    check(!Files.exists(directory))

    val codec = FixtureCodec()
    val writer = owner(directory, codec = codec)
    writer.save(writer.prepare(initial))
    check(owner(directory, limit = 4, codec = codec).load() == LoadResult.TooLarge)
    check(codec.decodeCalls == 0)
    val target = directory.resolve("profiles.json")
    Files.write(target, "broken".toByteArray())
    check(owner(directory, codec = codec).load() == LoadResult.Corrupt)
    check(codec.decodeCalls == 1)
    Files.write(target, ByteArray(0))
    check(owner(directory, codec = codec).load() == LoadResult.Corrupt)
    check(codec.decodeCalls == 1)

    Files.delete(target)
    Files.createDirectory(target)
    check(owner(directory).load() == LoadResult.ReadFailed)
}

private fun failedFirstSave(directory: Path) {
    val temporary = Files.createDirectories(directory.resolve("profiles.json.tmp"))
    val writer = owner(directory)
    val failure = runCatching { writer.save(writer.prepare(initial)) }.exceptionOrNull()
    check(failure is IOException)
    check(!Files.exists(directory.resolve("profiles.json")))
    check(!Files.exists(temporary))
    check(owner(directory).load() == LoadResult.Empty)
    // Остаток временной записи также не считается опубликованным снимком.
    Files.write(temporary, "fixture:".toByteArray())
    check(owner(directory).load() == LoadResult.Empty)
    writer.save(writer.prepare(initial))
    check(owner(directory).load() == LoadResult.Loaded(initial))
}
