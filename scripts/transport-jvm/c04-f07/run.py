"""Адресный JVM-прогон C04 без Android и Gradle, только с локальными JAR."""

import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile


BASE = "0f6ce91ca9e2d9a060b64a66c9f1b29f82a9c5a7"
TREE = "0ddf188ce8523586cf451077dfcecfff25f49b7f"
HERE = Path(__file__).resolve().parent
VPN = "vpn/src/main/kotlin/org/adaptivedpi/android/vpn/"
DIAGNOSTICS = VPN + "diagnostics/"
OWNER = "TransportDiagnostics.kt"
SOURCE_BLOBS = {
    DIAGNOSTICS + OWNER: "9ca04c60693a41c7f361abf665e0b02890ad7b81",
    DIAGNOSTICS + "DiagnosticJournal.kt": "223cccd49ad2f4dad8a0c8d2eeb8037658889d07",
    DIAGNOSTICS + "TransportLogStore.kt": "b6d06617bef2c2e9db73d3ef95bf03f72e1b00e8",
    DIAGNOSTICS + "TransportJournalModels.kt": "b33b1011fd0db2f44e23e97bcff36fa74fffb823",
    VPN + "VpnState.kt": "3d4b22c5dc422c8014649ca48846be445c522a90",
    "engine/src/main/kotlin/org/adaptivedpi/android/engine/TransportFailure.kt":
        "10c8d9434717f48e63b584c97016a7f7294a82df",
}
MAIN_SOURCE_BLOBS = {
    **SOURCE_BLOBS,
    DIAGNOSTICS + OWNER: "cd320004c4a4727bd0de04528fecd673b40c1cbd",
    DIAGNOSTICS + "DiagnosticJournal.kt": "cbc608735af6ee22612519e39330474b09b328b2",
    DIAGNOSTICS + "TransportLogStore.kt": "e39d2599e7bf9176b037d0ee7edb5f5444eb32ea",
    DIAGNOSTICS + "TransportJournalModels.kt": "fdad5ac472ee633d488fab98b0d5573734eac212",
    DIAGNOSTICS + "CombinedDiagnosticReport.kt": "d8a26c4d2fe1353d2c32b941b92f63c78629c2f9",
}
CASES = ("automatic", "blocked-writer", "cancel-pending")
OFFER_WAKE = "        requestFlush()\n    }\n\n    suspend fun flush()"

CONTROLS = {
    "drop-offer-wake": (
        "automatic", "SECOND_BATCH_MISSING", OFFER_WAKE,
        "    }\n\n    suspend fun flush()",
    ),
    "skip-batch-delay": (
        "automatic", "FIRST_BATCH_EARLY", "                delay(batchMillis)\n", "",
    ),
    "use-completed-as-selected": (
        "automatic", "FIRST_SELECTED_REPLACED", "selected.get()?.summary() ?: lastSummary", "lastSummary",
    ),
    "block-producer-on-io": (
        "blocked-writer", "PRODUCER_WAITED_FOR_WRITER", OFFER_WAKE,
        "        kotlinx.coroutines.runBlocking { flush() }\n" + OFFER_WAKE,
    ),
    "flush-on-cancel": (
        "cancel-pending", "CANCEL_WROTE_FINAL_BATCH",
        "            for (signal in wake) {\n                delay(batchMillis)\n                flush()\n            }",
        "            try {\n"
        "                for (signal in wake) {\n                    delay(batchMillis)\n                    flush()\n                }\n"
        "            } finally {\n                withContext(kotlinx.coroutines.NonCancellable) { flush() }\n            }",
    ),
}


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def extract_sources(repository, source_revision):
    def git(*args):
        command = [
            "git", "--no-replace-objects", "-c", f"safe.directory={repository.as_posix()}",
            "-C", repository, *args,
        ]
        return subprocess.check_output(command, timeout=15, env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})

    revision = git("rev-parse", "--verify", "--end-of-options", source_revision + "^{commit}").decode().strip()
    tree = git("rev-parse", revision + "^{tree}").decode().strip()
    if revision == BASE and tree != TREE:
        raise RuntimeError("Дерево исследовательской редакции не совпало")
    print(f"base={revision} tree={tree}", flush=True)

    # Сохраняем точные исторические запуски исходной приёмки.
    historical = revision in {BASE, "f6be81a5fabfea60e9a154ecd715ef920b23c7fa"}
    source_blobs = SOURCE_BLOBS if historical else MAIN_SOURCE_BLOBS

    def source(path):
        data = git("cat-file", "blob", revision + ":" + path)
        expected = source_blobs[path]
        actual = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        if actual != expected:
            raise RuntimeError(f"Git-блоб не совпал: {path}: ожидался {expected}, получен {actual}")
        print(f"blob={actual} sha256={sha256(data)} {path}", flush=True)
        return data.decode("utf-8")

    owner = source(DIAGNOSTICS + OWNER)
    imports, separator, _ = owner.partition("object TransportDiagnostics {")
    session = "internal class TransportSessionDiagnostics"
    if not separator or imports.count("import android.content.Context\n") != 1 or owner.count(session) != 1:
        raise RuntimeError("Изменилась граница Android-обёртки")
    # Тела TransportSessionDiagnostics и TransportJournal остаются побайтно штатными.
    journal = imports.replace("import android.content.Context\n", "") + owner[owner.index(session):]
    file_io = source(DIAGNOSTICS + "DiagnosticJournal.kt")
    writer = "internal fun writeDiagnosticFile("
    if file_io.count(writer) != 1:
        raise RuntimeError("Изменилась граница файлового примитива")
    sources = {
        OWNER: journal,
        "TransportLogStore.kt": source(DIAGNOSTICS + "TransportLogStore.kt"),
        "TransportJournalModels.kt": source(DIAGNOSTICS + "TransportJournalModels.kt"),
        "VpnState.kt": source(VPN + "VpnState.kt"),
        "TransportFailure.kt": source("engine/src/main/kotlin/org/adaptivedpi/android/engine/TransportFailure.kt"),
        "DiagnosticFileWrite.kt": (
            "package org.adaptivedpi.android.vpn.diagnostics\n"
            "import java.io.File\nimport java.io.FileOutputStream\nimport java.nio.file.Files\n"
            "import java.nio.file.StandardCopyOption\n" + file_io[file_io.index(writer):]
        ),
        "JournalAutomaticDrain.kt": (HERE / "JournalAutomaticDrain.kt").read_bytes().decode("utf-8"),
    }


    if not historical:
        combined = source(DIAGNOSTICS + "CombinedDiagnosticReport.kt")
        start = "internal fun TransportJournalView.storageText("
        end = "\nfun combinedDiagnosticReport("
        if combined.count(start) != 1 or combined.count(end) != 1 or combined.index(start) >= combined.index(end):
            raise RuntimeError("Изменилась граница форматирования снимка журнала")
        sources["TransportJournalStorageText.kt"] = (
            "package org.adaptivedpi.android.vpn.diagnostics\n\n"
            + combined[combined.index(start):combined.index(end)]
        )
    return sources


def classpaths(cache):
    def jar(group, artifact, version):
        name = f"{artifact}-{version}.jar"
        paths = sorted((cache / group / artifact / version).glob(f"*/{name}"))
        if len(paths) != 1:
            raise RuntimeError(f"Ожидался один локальный {name}, найдено {len(paths)}")
        print(f"jar sha256={sha256(paths[0].read_bytes())} {name}", flush=True)
        return str(paths[0])

    kotlin = "org.jetbrains.kotlin"
    kotlinx = "org.jetbrains.kotlinx"
    stdlib = jar(kotlin, "kotlin-stdlib", "2.3.21")
    annotations = jar("org.jetbrains", "annotations", "13.0")
    compiler = os.pathsep.join([
        jar(kotlin, "kotlin-compiler-embeddable", "2.3.21"), stdlib,
        jar(kotlin, "kotlin-script-runtime", "2.3.21"),
        jar(kotlin, "kotlin-reflect", "1.6.10"), annotations,
        jar(kotlinx, "kotlinx-coroutines-core-jvm", "1.8.0"),
    ])
    runtime = os.pathsep.join([
        stdlib, jar(kotlinx, "kotlinx-coroutines-core-jvm", "1.10.2"),
        jar(kotlinx, "kotlinx-coroutines-test-jvm", "1.10.2"),
    ])
    return compiler, runtime, annotations


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path, help="Git-копия с проверяемой редакцией")
    parser.add_argument(
        "--source-revision", default="HEAD",
        help=f"Git-редакция (по умолчанию HEAD, для точной исследовательской выборки {BASE})",
    )
    parser.add_argument("--jars", required=True, type=Path, help="локальный каталог modules-2/files-2.1")
    parser.add_argument("--java", default="java")
    parser.add_argument("--case", action="append", choices=CASES)
    parser.add_argument("--controls", action="store_true", help="проверить чувствительность выбранных сценариев")
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat должен быть положительным")
    cases = args.case or CASES
    print(f"runner sha256={sha256(Path(__file__).read_bytes())}", flush=True)
    sources = extract_sources(args.source.resolve(), args.source_revision)
    compiler, runtime, annotations = classpaths(args.jars.resolve())

    with tempfile.TemporaryDirectory(prefix="c04-f07-", dir=HERE) as temporary:
        work = Path(temporary)
        java = [args.java, "-XX:-UsePerfData", f"-Djava.io.tmpdir={work}", "-Dfile.encoding=UTF-8"]

        def execute(arguments, timeout=60):
            result = subprocess.run(java + arguments, cwd=work, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, encoding="utf-8", timeout=timeout)
            print(result.stdout, end="", flush=True)
            return result

        execute(["-version"]).check_returncode()

        def compile_variant(name, owner):
            directory = work / name
            directory.mkdir()
            inputs = []
            for filename, text in (sources | {OWNER: owner}).items():
                path = directory / filename
                data = text.encode("utf-8")
                path.write_bytes(data)
                inputs.append(str(path))
                print(f"compile {name} sha256={sha256(data)} {filename}", flush=True)
            classes = directory / "classes"
            execute([
                "-cp", compiler, "org.jetbrains.kotlin.cli.jvm.K2JVMCompiler", "-no-stdlib", "-no-reflect",
                "-jvm-target", "17", "-classpath", os.pathsep.join([runtime, annotations]),
                "-d", str(classes), *inputs,
            ]).check_returncode()
            print(f"compile {name}: exit=0", flush=True)
            return classes

        def run_case(classes, case, run_id):
            return execute([
                "-cp", os.pathsep.join([str(classes), runtime]),
                "org.adaptivedpi.android.vpn.diagnostics.JournalAutomaticDrainKt",
                case, str(work / run_id),
            ], timeout=25)

        owner = sources[OWNER]
        classes = compile_variant("baseline", owner)
        passed = 0
        for repeat in range(1, args.repeat + 1):
            for case in cases:
                print(f"baseline {case} run={repeat}", flush=True)
                result = run_case(classes, case, f"baseline-{repeat}-{passed}")
                result.check_returncode()
                if f"PASS {case}" not in result.stdout.splitlines():
                    raise RuntimeError(f"Нет квитанции PASS: {case}")
                passed += 1

        rejected = 0
        if args.controls:
            for variant, (case, expected, before, after) in CONTROLS.items():
                if case not in cases:
                    continue
                if owner.count(before) != 1:
                    raise RuntimeError(f"Граница отрицательного контроля изменилась: {variant}")
                classes = compile_variant(variant, owner.replace(before, after, 1))
                result = run_case(classes, case, f"control-{variant}")
                failure_line = f'Exception in thread "main" java.lang.IllegalStateException: {expected}'
                if result.returncode != 1 or failure_line not in result.stdout.splitlines():
                    raise RuntimeError(f"Отрицательный контроль не различён: {variant}")
                print(f"REJECTED {variant} exit={result.returncode} assertion={expected}", flush=True)
                rejected += 1
    print(f"F07 PASS baseline={passed}/{len(cases) * args.repeat} negative_controls={rejected}", flush=True)


if __name__ == "__main__":
    main()
