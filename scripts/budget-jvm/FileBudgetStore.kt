package research.budget

import java.nio.charset.CharacterCodingException
import java.nio.file.Files
import java.nio.file.Path
import java.time.OffsetDateTime
import java.time.format.DateTimeParseException
import kotlinx.serialization.KSerializer
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.descriptors.SerialDescriptor
import kotlinx.serialization.descriptors.buildClassSerialDescriptor
import kotlinx.serialization.descriptors.element
import kotlinx.serialization.encoding.CompositeDecoder
import kotlinx.serialization.encoding.Decoder
import kotlinx.serialization.encoding.Encoder
import kotlinx.serialization.encoding.decodeStructure
import kotlinx.serialization.encoding.encodeStructure
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonPrimitive
import org.adaptivedpi.android.vpn.storage.writeAtomicFile
import org.adaptivedpi.research.p07.LoadResult
import org.adaptivedpi.research.p07.ProfileSnapshotIngress
import org.adaptivedpi.research.p07.SnapshotCodec
import org.adaptivedpi.research.p07.SnapshotFile

/** Владелец передаёт каталог analysis и последовательно записывает снимки. */
internal class FileBudgetStore(
    private val directory: Path,
    private val limitBytes: Int,
) {
    private val file = SnapshotFile.BUDGETS

    init {
        require(limitBytes > 0)
    }

    fun save(window: BudgetWindow, elapsedMs: Long, savedAt: OffsetDateTime) {
        val snapshot = BudgetSnapshot(savedAt, window.activeAt(elapsedMs))
        val bytes = Json.encodeToString(BudgetSnapshotSerializer, snapshot)
            .encodeToByteArray(throwOnInvalidSequence = true)
        require(bytes.size <= limitBytes) { "Снимок бюджетов превышает предел чтения" }
        writeAtomicFile(directory.resolve(file.fileName).toFile(), bytes)
    }

    fun restore(nowEpochMs: Long, elapsedMs: Long): LoadResult<BudgetWindow> {
        require(elapsedMs >= 0)
        var opened = false
        val ingress = ProfileSnapshotIngress(limitBytes, SnapshotCodec { files ->
            decode(files.getValue(file))?.let { BudgetWindow.restore(it.entries, nowEpochMs, elapsedMs) }
        }) { path ->
            Files.newInputStream(path).also { opened = true }
        }
        val result = ingress.load(directory, setOf(file))
        // Пустой опубликованный файл повреждён. Отсутствие файла имеет отдельный исход.
        return if (opened && result == LoadResult.Empty) LoadResult.Corrupt else result
    }

    private fun decode(bytes: ByteArray): BudgetSnapshot? = try {
        val text = bytes.decodeToString(throwOnInvalidSequence = true)
        Json.decodeFromString(BudgetSnapshotSerializer, text)
    } catch (_: CharacterCodingException) {
        null
    } catch (_: DateTimeParseException) {
        null
    } catch (_: IllegalArgumentException) {
        null
    }
}

private data class BudgetSnapshot(val savedAt: OffsetDateTime, val entries: List<SavedCharge>)

private object BudgetSnapshotSerializer : KSerializer<BudgetSnapshot> {
    private const val SCHEMA = 1L
    private val entriesSerializer = ListSerializer(SavedChargeSerializer)

    override val descriptor = buildClassSerialDescriptor("BudgetSnapshot") {
        element<Long>("schema")
        element<String>("savedAt")
        element("entries", entriesSerializer.descriptor)
    }

    override fun serialize(encoder: Encoder, value: BudgetSnapshot) = encoder.encodeStructure(descriptor) {
        encodeLongElement(descriptor, 0, SCHEMA)
        encodeStringElement(descriptor, 1, value.savedAt.toString())
        encodeSerializableElement(descriptor, 2, entriesSerializer, value.entries)
    }

    override fun deserialize(decoder: Decoder): BudgetSnapshot = decoder.decodeStructure(descriptor) {
        var savedAt: OffsetDateTime? = null
        var entries: List<SavedCharge>? = null
        readRequiredFields(descriptor) { index ->
            when (index) {
                0 -> require(readInteger(descriptor, index) == SCHEMA)
                1 -> savedAt = OffsetDateTime.parse(decodeStringElement(descriptor, index))
                2 -> entries = decodeSerializableElement(descriptor, index, entriesSerializer)
            }
        }
        BudgetSnapshot(requireNotNull(savedAt), requireNotNull(entries))
    }
}

private object SavedChargeSerializer : KSerializer<SavedCharge> {
    private val scopeKinds = setOf("key", "network")

    override val descriptor = buildClassSerialDescriptor("SavedCharge") {
        element<String>("scope")
        // Кандидатский wire P12: исходная календарная метка в миллисекундах Unix.
        element<Long>("at")
        element<Long>("bytes")
    }

    override fun serialize(encoder: Encoder, value: SavedCharge) = encoder.encodeStructure(descriptor) {
        validateCharge(value)
        encodeStringElement(descriptor, 0, value.scope)
        encodeLongElement(descriptor, 1, value.atEpochMs)
        encodeLongElement(descriptor, 2, value.bytes)
    }

    override fun deserialize(decoder: Decoder): SavedCharge = decoder.decodeStructure(descriptor) {
        var scope: String? = null
        var at: Long? = null
        var bytes: Long? = null
        readRequiredFields(descriptor) { index ->
            when (index) {
                0 -> scope = decodeStringElement(descriptor, index)
                1 -> at = readInteger(descriptor, index)
                2 -> bytes = readInteger(descriptor, index)
            }
        }
        SavedCharge(requireNotNull(scope), requireNotNull(at), requireNotNull(bytes)).also(::validateCharge)
    }

    private fun validateCharge(charge: SavedCharge) {
        require(charge.scope.substringBefore(':') in scopeKinds)
        require(charge.scope.substringAfter(':', "").isNotBlank())
        charge.scope.encodeToByteArray(throwOnInvalidSequence = true)
        require(charge.bytes >= 0)
    }
}

private val integerToken = Regex("-?(0|[1-9][0-9]*)")

private fun CompositeDecoder.readInteger(descriptor: SerialDescriptor, index: Int): Long {
    val token = decodeSerializableElement(descriptor, index, JsonPrimitive.serializer())
    require(!token.isString && integerToken.matches(token.content))
    return requireNotNull(token.content.toLongOrNull())
}

/** Потоковый декодер видит каждое имя, в том числе повтор с JSON-экранированием. */
private inline fun CompositeDecoder.readRequiredFields(descriptor: SerialDescriptor, read: (Int) -> Unit) {
    val seen = BooleanArray(descriptor.elementsCount)
    while (true) {
        val index = decodeElementIndex(descriptor)
        if (index == CompositeDecoder.DECODE_DONE) break
        require(index in seen.indices && !seen[index])
        seen[index] = true
        read(index)
    }
    require(seen.all { it })
}
