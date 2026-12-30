"""Сборка и различающий прогон B03 через проверяемые JAR локального компилятора."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


BASE = Path(__file__).resolve().parent
COMPILER = "2.0.21"
ARTIFACTS = (
    ("org.jetbrains.kotlin", "kotlin-compiler-embeddable", COMPILER),
    ("org.jetbrains.kotlin", "kotlin-stdlib", COMPILER),
    ("org.jetbrains.kotlin", "kotlin-script-runtime", COMPILER),
    ("org.jetbrains.kotlin", "kotlin-daemon-embeddable", COMPILER),
    ("org.jetbrains.intellij.deps", "trove4j", "1.0.20200330"),
    ("org.jetbrains.kotlinx", "kotlinx-coroutines-core-jvm", "1.6.4"),
    ("org.jetbrains", "annotations", "13.0"),
)
MAIN = "research.importstore.ImportGenerationStoreTestKt"
COMPILER_MAIN = "org.jetbrains.kotlin.cli.jvm.K2JVMCompiler"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def log_command(out, name, arguments, display):
    process = subprocess.run(arguments, capture_output=True, timeout=60, encoding="utf-8", errors="replace")
    (out / f"{name}.stdout").write_text(process.stdout, encoding="utf-8")
    (out / f"{name}.stderr").write_text(process.stderr, encoding="utf-8")
    with (out / "commands.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps({"step": name, "command": display, "exit": process.returncode}) + "\n")
    return process


def run(cache, out):
    out.mkdir()
    jars = []
    for group, artifact, version in ARTIFACTS:
        matches = list((cache / group / artifact / version).glob(f"*/{artifact}-{version}.jar"))
        if len(matches) != 1:
            raise RuntimeError(f"Ожидался один локальный JAR {artifact}-{version}, найдено {len(matches)}")
        jars.append(matches[0])
    flags = ["java", "-Dfile.encoding=UTF-8", "-Dstdout.encoding=UTF-8", "-Dstderr.encoding=UTF-8"]
    output = log_command(out, "java", [*flags, "-version"], [*flags, "-version"])
    require_exit(output, 0)
    scratch = out / "scratch"
    scratch.mkdir()
    jvm = [*flags, f"-Djava.io.tmpdir={scratch}"]
    kotlin = [*jvm, "-cp", os.pathsep.join(map(str, jars)), COMPILER_MAIN]
    display_kotlin = [*flags, "-Djava.io.tmpdir=<scratch>", "-cp", "<compiler-jars>", COMPILER_MAIN]
    version_flags = ["-no-stdlib", "-no-reflect", "-version"]
    require_exit(log_command(out, "kotlin", [*kotlin, *version_flags], [*display_kotlin, *version_flags]), 0)
    source = BASE / "src" / "ImportGenerationStore.kt"
    test = BASE / "tests" / "ImportGenerationStoreTest.kt"
    dependencies = {jar.name: sha(jar) for jar in jars}
    inputs = {path.relative_to(BASE).as_posix(): sha(path) for path in (source, test, Path(__file__).resolve())}
    (out / "inputs.json").write_text(json.dumps({"inputs": inputs, "compiler_jars": dependencies}, indent=2) + "\n",
                                    encoding="utf-8")

    def exercise(label, target):
        classes = scratch / f"{label}-classes"
        fixture = scratch / f"{label}-fixture"
        fixture.mkdir()
        settings = ["-no-stdlib", "-no-reflect", "-jvm-target", "1.8"]
        result = log_command(out, f"{label}-compile",
                             [*kotlin, *settings, "-classpath", str(jars[1]), "-d", str(classes), str(target), str(test)],
                             [*display_kotlin, *settings, "-classpath", "<stdlib>", "-d", f"<scratch>/{label}-classes",
                              target.name, test.name])
        require_exit(result, 0)
        return log_command(out, f"{label}-test",
                           [*jvm, "-cp", os.pathsep.join((str(classes), str(jars[1]))), MAIN, str(fixture)],
                           [*flags, "-Djava.io.tmpdir=<scratch>", "-cp", "<classes+stdlib>", MAIN,
                            f"<scratch>/{label}-fixture"])

    result = exercise("candidate", source)
    sys.stdout.write(result.stdout)
    require_exit(result, 0)
    if not result.stdout.endswith("B03 PASS 6/6\n"):
        raise RuntimeError("Отсутствует полный итог сценариев кандидата")

    original = source.read_text(encoding="utf-8")
    size_check = "            if (!attributes.isRegularFile || attributes.size() != expectedSize.toLong()) {"
    digest_check = "            if (!digest.digest(bytes).contentEquals(stamp.sha256)) {"
    controls = (
        ("delete-before-move", "        afterStage(PublicationStage.POINTER_SYNCED)",
         "        Files.deleteIfExists(current)\n        afterStage(PublicationStage.POINTER_SYNCED)",
         "Нарушена видимость до замены"),
        ("allow-truncated", size_check,
         "            if (attributes.size() < expectedSize.toLong()) return@associateWith Files.readAllBytes(path)\n"
         + size_check, "Ожидался отказ чтения или записи"),
        ("ignore-digest", digest_check,
         "            if (false && !digest.digest(bytes).contentEquals(stamp.sha256)) {",
         "Ожидался отказ чтения или записи"),
    )
    for label, anchor, mutation, witness in controls:
        target = scratch / f"{label}.kt"
        if original.count(anchor) != 1:
            raise RuntimeError(f"Контроль {label}: место мутации неоднозначно")
        target.write_text(original.replace(anchor, mutation), encoding="utf-8")
        result = exercise(label, target)
        if result.returncode != 1 or witness not in result.stderr or "B03 PASS" in result.stdout:
            sys.stderr.write(result.stdout + result.stderr)
            raise RuntimeError(f"Контроль {label} не отличён по ожидаемому признаку")
        exception = next(line for line in result.stderr.splitlines() if witness in line)
        print(f"CONTROL DETECTED {label} exit=1 {exception}")
    print("CONTROLS PASS 3/3")


def require_exit(result, expected):
    if result.returncode != expected:
        sys.stderr.write(result.stdout + result.stderr)
        raise RuntimeError(f"Код выхода {result.returncode}, ожидается {expected}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    arguments = parser.parse_args()
    run(arguments.cache.resolve(), arguments.out.resolve())
