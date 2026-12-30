package org.adaptivedpi.android.vpn.storage

import java.io.File
import java.io.FileOutputStream
import java.nio.file.Files
import java.nio.file.StandardCopyOption

/** Вызывающая сторона обеспечивает одного писателя на конечный путь. */
internal fun writeAtomicFile(file: File, bytes: ByteArray) {
    val directory = checkNotNull(file.parentFile)
    Files.createDirectories(directory.toPath())
    val temporary = File(directory, "${file.name}.tmp")
    try {
        FileOutputStream(temporary).use {
            it.write(bytes)
            it.fd.sync()
        }
        Files.move(temporary.toPath(), file.toPath(), StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING)
    } finally {
        Files.deleteIfExists(temporary.toPath())
    }
}
