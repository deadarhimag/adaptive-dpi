"""Автономная проверка P12 на локальном комплекте B01-RUNTIME."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RUNTIME = {
    "kotlinx-serialization-core-jvm-1.11.0.jar": "f4a801c647d4351327cd9e1ac4113e2be9ea37a64ab0abae269c25a52e28f35d",
    "kotlinx-serialization-json-jvm-1.11.0.jar": "563a25b4eb5c9128ae9c2479f3d1a5c44dcd176112b91cf03682e906eba5c935",
}
COMPILER = {
    "kotlin-compiler-embeddable-2.3.21.jar": "d3e70fb011675e77ef00f1a68918d3cd91eed26058977d1e3ea2a37a293233af",
    "kotlin-stdlib-2.3.21.jar": "6f64eac736db9434dd6925b4a518b9d1d17177652320c37916cf9ba3ce7d7d7a",
    "kotlin-script-runtime-2.3.21.jar": "ec61bf1229c837fa9f4255f34ca69816138b73158e7ae9b8d964cf92ca6dfd2e",
    "kotlin-reflect-1.6.10.jar": "3277ac102ae17aad10a55abec75ff5696c8d109790396434b496e75087854203",
    "kotlin-daemon-embeddable-2.3.21.jar": "222fc10a3c22e74d30369bf8a0ca6c4f9372eac7d4a0081e290c256fa4d30fb2",
    "kotlinx-coroutines-core-jvm-1.8.0.jar": "9860906a1937490bf5f3b06d2f0e10ef451e65b95b269f22daf68a3d1f5065c5",
    "annotations-13.0.jar": "ace2a10dc8e2d5fd34925ecac03e4988b2c0f851650c94b8cef49ba1bd111478",
}
INPUTS = {
    "java.exe": "5fb34863f076d9478f4b0e0c0501296323d07dca7f3181c579a95fea1f8408e6",
    "ProfileSnapshotIngress.kt": "11c5835cb5bcbe94c91b49f15cd474d0d40e686e6a419bbef06c149c152b238b",
    "BudgetWindow.kt": "d3a4d3ab6011980064244af4aa337fd2bd8c78e3961ae03162a7e7ca896cf0b0",
    "AtomicFileWriter.kt": "482030e366ff4cfd33757d253b322ed307f75587f551aac12f1f422a8ee79576",
}


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def run(label, command, output):
    result = subprocess.run(command, capture_output=True, check=False, timeout=60)
    (output / f"{label}.stdout").write_bytes(result.stdout)
    (output / f"{label}.stderr").write_bytes(result.stderr)
    for data in (result.stdout, result.stderr):
        if data:
            print(data.decode("utf-8", errors="replace"), end="")
    print(f"{label} exit={result.returncode} stderrBytes={len(result.stderr)}")
    if result.returncode:
        raise SystemExit(result.returncode)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("java", "kotlin-lib", "json-lib", "ingress", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args()
    compiler_jars = [args.kotlin_lib / name for name in COMPILER]
    serialization_jars = [args.json_lib / name for name in RUNTIME]
    window = HERE / "BudgetWindow.kt"
    writer = ROOT / "vpn/src/main/kotlin/org/adaptivedpi/android/vpn/storage/AtomicFileWriter.kt"
    paths = [args.java, args.ingress, window, writer, *compiler_jars, *serialization_jars]
    pinned = INPUTS | COMPILER | RUNTIME
    for path in paths:
        if sha(path) != pinned[path.name]:
            raise SystemExit(f"Отличается закреплённый вход: {path.name}")

    sources = [args.ingress, window, writer, HERE / "FileBudgetStore.kt", HERE / "FileBudgetStoreControl.kt"]
    output = args.output.resolve()
    output.mkdir()
    for name in ("tmp", "snapshot", "invalid"):
        (output / name).mkdir()
    (output / "inputs.json").write_text(json.dumps({
        "pinnedSha256": pinned,
        "testedSha256": {path.name: sha(path) for path in [*sources, Path(__file__)]},
    }, indent=2) + "\n", encoding="utf-8")
    java = [
        str(args.java.resolve()), "-XX:-UsePerfData", "-XX:ActiveProcessorCount=1", "-Xmx192m",
        "-Dfile.encoding=UTF-8", f"-Djava.io.tmpdir={output / 'tmp'}",
    ]
    runtime = [args.kotlin_lib / "kotlin-stdlib-2.3.21.jar", *serialization_jars]
    kotlinc = [
        *java, "-cp", os.pathsep.join(str(path.resolve()) for path in compiler_jars),
        "org.jetbrains.kotlin.cli.jvm.K2JVMCompiler", "-no-stdlib", "-no-reflect",
    ]
    classes = output / "classes"
    run("jdk", [*java, "-version"], output)
    run("kotlin", [*kotlinc, "-version"], output)
    run("compile", [
        *kotlinc, "-Werror", "-jvm-target", "17",
        "-classpath", os.pathsep.join(str(path.resolve()) for path in runtime),
        "-d", str(classes), *(str(path.resolve()) for path in sources),
    ], output)
    selector = [
        *java, "-cp", os.pathsep.join(str(path.resolve()) for path in [classes, *runtime]),
        "research.budget.FileBudgetStoreControlKt",
    ]
    for label, phase, fixture in (
        ("write", "write", "snapshot"),
        ("restart", "restart", "snapshot"),
        ("failed-save", "failed-save", "snapshot"),
        ("restart-after-failure", "restart", "snapshot"),
        ("reject", "reject", "invalid"),
    ):
        run(label, [*selector, phase, str(output / fixture)], output)


if __name__ == "__main__":
    main()
