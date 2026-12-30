package org.adaptivedpi.research.p07

import java.io.FilterInputStream
import java.io.IOException
import java.io.InputStream
import java.nio.file.Files
import java.nio.file.Path
import java.nio.file.StandardOpenOption.APPEND
import org.adaptivedpi.research.p07.SnapshotFile.KEYS
import org.adaptivedpi.research.p07.SnapshotFile.PROFILES

private class CodecStub(
    private val expected: Map<SnapshotFile, ByteArray>,
) : SnapshotCodec<Int> {
    var calls = 0
        private set

    override fun decode(files: Map<SnapshotFile, ByteArray>): Int? {
        calls++
        if (files.keys != expected.keys) return null
        if (files.any { (file, bytes) -> !bytes.contentEquals(expected.getValue(file)) }) return null
        return files.values.sumOf { it.size }
    }
}

private class ReadCounter {
    var bytes = 0
        private set
    var opened = 0
        private set
    var closed = 0
        private set

    fun open(path: Path, afterRead: () -> Unit = {}): InputStream {
        val file = Files.newInputStream(path)
        opened++
        return object : FilterInputStream(file) {
            override fun read(): Int {
                val value = super.read()
                if (value != -1) bytes++
                return value
            }

            override fun read(buffer: ByteArray, offset: Int, length: Int): Int {
                val count = super.read(buffer, offset, length)
                if (count > 0) {
                    bytes += count
                    afterRead()
                }
                return count
            }

            override fun close() {
                super.close()
                closed++
            }
        }
    }
}

private fun scenario(id: String, test: (Path) -> Unit) {
    val root = Files.createTempDirectory("p07-").toFile()
    try {
        val directory = Files.createDirectories(root.toPath().resolve("noBackup/analysis"))
        test(directory)
        println("$id PASS")
    } finally {
        check(root.deleteRecursively())
    }
}

private fun Path.write(file: SnapshotFile, bytes: ByteArray): Path =
    Files.write(resolve(file.fileName), bytes)

fun main() {
    val profiles = setOf(PROFILES)
    val pair = linkedSetOf(PROFILES, KEYS)
    val valid = byteArrayOf(10, 20, 30, 40)

    scenario("P07-01 absent and empty") { directory ->
        val codec = CodecStub(mapOf(PROFILES to valid))
        val ingress = ProfileSnapshotIngress(8, codec)
        check(ingress.load(directory.resolve("absent"), profiles) == LoadResult.Empty)
        check(ingress.load(directory, profiles) == LoadResult.Empty)
        directory.write(PROFILES, byteArrayOf())
        check(ingress.load(directory, profiles) == LoadResult.Empty)
        directory.write(KEYS, byteArrayOf())
        check(ingress.load(directory, pair) == LoadResult.Empty)
        check(codec.calls == 0)
    }

    scenario("P07-02 exact and adjacent limits, fresh ingress") { directory ->
        val contents = ByteArray(16_387) { (it % 251).toByte() }
        directory.write(PROFILES, contents)
        Files.write(directory.resolve("profiles.json.tmp"), ByteArray(contents.size))
        for (limit in (contents.size - 1)..(contents.size + 1)) {
            val codec = CodecStub(mapOf(PROFILES to contents))
            val counter = ReadCounter()
            val result = ProfileSnapshotIngress(limit, codec, { counter.open(it) }).load(directory, profiles)
            if (limit < contents.size) {
                check(result == LoadResult.TooLarge && codec.calls == 0)
            } else {
                check(result == LoadResult.Loaded(contents.size) && codec.calls == 1)
            }
            check(counter.bytes == contents.size && counter.opened == 1 && counter.closed == 1)
        }
    }

    scenario("P07-03 cumulative budget and no partial decode") { directory ->
        directory.write(PROFILES, valid)
        directory.write(KEYS, valid)
        for (limit in listOf(4, 7, 8)) {
            val codec = CodecStub(mapOf(PROFILES to valid, KEYS to valid))
            val counter = ReadCounter()
            val result = ProfileSnapshotIngress(limit, codec, { counter.open(it) }).load(directory, pair)
            if (limit < 8) {
                check(result == LoadResult.TooLarge && codec.calls == 0)
                check(counter.bytes == limit + 1)
            } else {
                check(result == LoadResult.Loaded(8) && codec.calls == 1)
                check(counter.bytes == 8)
            }
            check(counter.opened == 2 && counter.closed == 2)
        }
    }

    scenario("P07-04 short-circuit a large tail") { directory ->
        directory.write(PROFILES, ByteArray(100_000))
        directory.write(KEYS, valid)
        val codec = CodecStub(mapOf(PROFILES to valid, KEYS to valid))
        val counter = ReadCounter()
        val result = ProfileSnapshotIngress(17, codec, { counter.open(it) }).load(directory, pair)
        check(result == LoadResult.TooLarge && codec.calls == 0)
        check(counter.bytes == 18 && counter.opened == 1 && counter.closed == 1)
    }

    scenario("P07-05 growth after size observation and after reaching limit") { directory ->
        val path = directory.write(PROFILES, valid)
        val observedSize = Files.size(path).toInt()
        val codec = CodecStub(mapOf(PROFILES to valid))
        val counter = ReadCounter()
        var appended = false
        val ingress = ProfileSnapshotIngress(observedSize, codec) { file ->
            counter.open(file) {
                if (!appended) {
                    check(counter.bytes == observedSize)
                    Files.write(path, ByteArray(64), APPEND)
                    appended = true
                }
            }
        }
        check(ingress.load(directory, profiles) == LoadResult.TooLarge)
        check(appended && Files.size(path) == observedSize + 64L)
        check(counter.bytes == observedSize + 1 && counter.opened == 1 && counter.closed == 1)
        check(codec.calls == 0)
    }

    scenario("P07-06 corrupt contents, missing member and zero member") { directory ->
        directory.write(PROFILES, valid)
        val codec = CodecStub(mapOf(PROFILES to valid, KEYS to valid))
        val ingress = ProfileSnapshotIngress(8, codec)
        check(ingress.load(directory, pair) == LoadResult.Corrupt)
        directory.write(KEYS, byteArrayOf())
        check(ingress.load(directory, pair) == LoadResult.Corrupt)
        check(codec.calls == 0)
        val path = directory.write(KEYS, byteArrayOf(99))
        check(ingress.load(directory, pair) == LoadResult.Corrupt)
        check(codec.calls == 1)
        check(Files.readAllBytes(path).contentEquals(byteArrayOf(99)))
        check(Files.list(directory).use { it.count() } == 2L)
    }

    scenario("P07-07 filesystem and mid-read failures") { directory ->
        directory.write(PROFILES, valid)
        Files.createDirectory(directory.resolve(KEYS.fileName))
        val codec = CodecStub(mapOf(PROFILES to valid, KEYS to valid))
        check(ProfileSnapshotIngress(8, codec).load(directory, pair) == LoadResult.ReadFailed)
        val counter = ReadCounter()
        val ingress = ProfileSnapshotIngress(8, codec) { file ->
            counter.open(file) { throw IOException("synthetic read failure") }
        }
        check(ingress.load(directory, profiles) == LoadResult.ReadFailed)
        check(codec.calls == 0 && counter.opened == 1 && counter.closed == 1)
    }

    scenario("P07-08 byte thresholds without a default unit") { directory ->
        for (limit in listOf(2_000_000, 2_097_152)) {
            val contents = ByteArray(limit)
            directory.write(PROFILES, contents)
            val codec = CodecStub(mapOf(PROFILES to contents))
            val ingress = ProfileSnapshotIngress(limit, codec)
            check(ingress.load(directory, profiles) == LoadResult.Loaded(limit))
            Files.write(directory.resolve(PROFILES.fileName), byteArrayOf(1), APPEND)
            check(ingress.load(directory, profiles) == LoadResult.TooLarge)
            check(codec.calls == 1)
        }
    }

    println("P07 PASS cases=8")
}
