"""Compile and run the isolated Kotlin/JVM benchmark from an existing local compiler cache."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile


KOTLIN_VERSION = "2.3.21"
COMPILER_JARS = (
    ("org.jetbrains.kotlin", "kotlin-compiler-embeddable", KOTLIN_VERSION),
    ("org.jetbrains.kotlin", "kotlin-stdlib", KOTLIN_VERSION),
    ("org.jetbrains.kotlin", "kotlin-script-runtime", KOTLIN_VERSION),
    ("org.jetbrains.kotlin", "kotlin-reflect", "1.6.10"),
    ("org.jetbrains.kotlin", "kotlin-daemon-embeddable", KOTLIN_VERSION),
    ("org.jetbrains.kotlinx", "kotlinx-coroutines-core-jvm", "1.8.0"),
    ("org.jetbrains", "annotations", "13.0"),
)
SOURCE = Path(__file__).resolve().parent / "src/main/kotlin/Catalog.kt"
MANUAL_GENERATOR = Path(__file__).resolve().parents[1] / "domain_jvm_fixture.py"


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def class_inventory(classes):
    paths = sorted(classes.rglob("*.class"))
    if not paths or any(path.is_symlink() for path in paths):
        raise ValueError("missing or unsafe compiler output")
    return {path.relative_to(classes).as_posix(): digest(path) for path in paths}


def compiler_cache(gradle_user_home=None, *, frozen=False, environment=None):
    if environment is None:
        environment = os.environ
    readonly = environment.get("GRADLE_RO_DEP_CACHE")
    if frozen or (readonly and gradle_user_home is None):
        if not readonly or not Path(readonly).is_absolute():
            raise ValueError("the Kotlin check requires an absolute GRADLE_RO_DEP_CACHE")
        return Path(readonly) / "modules-2/files-2.1"
    home = gradle_user_home or Path(environment.get("GRADLE_USER_HOME", Path.home() / ".gradle"))
    return home / "caches/modules-2/files-2.1"


def cached_jar(cache, entry):
    group, artifact, version = entry
    jars = sorted((cache / group / artifact / version).glob(f"*/{artifact}-{version}.jar"))
    if len(jars) != 1:
        raise ValueError(f"expected one existing cached JAR for {group}:{artifact}:{version}; found {len(jars)}")
    jar = jars[0]
    info = jar.lstat()
    if (jar.resolve() != jar.absolute() or not stat.S_ISREG(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f"unsafe cached JAR for {group}:{artifact}:{version}")
    if not re.fullmatch(r"[a-f0-9]{40}", jar.parent.name):
        raise ValueError(f"invalid cache identity for {group}:{artifact}:{version}")
    with jar.open("rb") as stream:
        if hashlib.file_digest(stream, "sha1").hexdigest() != jar.parent.name:
            raise ValueError(f"cached JAR bytes differ from cache identity for {group}:{artifact}:{version}")
    return jar


def java_binary():
    install = os.environ.get("JAVA_HOME")
    if install:
        path = Path(install) / "bin" / ("java.exe" if os.name == "nt" else "java")
        if not path.is_file():
            raise ValueError("JAVA_HOME does not contain java")
        return str(path)
    java = shutil.which("java")
    if not java:
        raise ValueError("set JAVA_HOME or provide Java on PATH")
    return java


def compile_stand(cache, classes):
    jars = [cached_jar(cache, entry) for entry in COMPILER_JARS]
    command = [java_binary(), "-Xmx512m", "-cp", os.pathsep.join(map(str, jars)),
               "org.jetbrains.kotlin.cli.jvm.K2JVMCompiler"]
    subprocess.run([*command, "-version", "-no-stdlib", "-no-reflect"], check=True)
    classes.mkdir(parents=True, exist_ok=False)
    source_hash = digest(SOURCE)
    subprocess.run([
        *command, "-no-stdlib", "-no-reflect", "-jvm-target", "17",
        "-classpath", os.pathsep.join(map(str, (jars[1], jars[-1]))),
        "-d", str(classes), str(SOURCE),
    ], check=True)
    if digest(SOURCE) != source_hash:
        raise ValueError("benchmark source changed during compilation")
    metadata = {"schemaVersion": 2, "sourceSha256": source_hash, "classes": class_inventory(classes),
                "compilerVersion": KOTLIN_VERSION, "stdlibSha256": digest(jars[1])}
    (classes / "compilation.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(metadata), flush=True)


def verified_runtime(cache, classes, heap):
    metadata = json.loads((classes / "compilation.json").read_text(encoding="utf-8"))
    stdlib = cached_jar(cache, COMPILER_JARS[1])
    if (metadata["schemaVersion"] != 2 or metadata["sourceSha256"] != digest(SOURCE)
            or metadata["compilerVersion"] != KOTLIN_VERSION or metadata["classes"] != class_inventory(classes)
            or metadata["stdlibSha256"] != digest(stdlib)):
        raise ValueError("classes or runtime do not match the compiled benchmark")
    return [java_binary(), "-Xms64m", f"-Xmx{heap}m", "-cp", os.pathsep.join(map(str, (classes, stdlib))), "CatalogKt"]


def fixture_args(fixture, rounds, warmups, readers, first):
    return [str(fixture / "input.tsv"), str(fixture / "expected.tsv"), str(rounds), str(warmups), str(readers), first]


def verify_manual(runtime, fixture, output, timeout):
    with tempfile.TemporaryDirectory() as temporary:
        canonical = Path(temporary) / "manual"
        subprocess.run([sys.executable, "-B", str(MANUAL_GENERATOR), "--manual", "--output", str(canonical)],
                       check=True, timeout=timeout)
        verify_manual_cases(runtime, fixture, canonical, output, timeout)


def verify_manual_cases(runtime, fixture, canonical, output, timeout):
    plan = json.loads((canonical / "cases.json").read_text(encoding="utf-8"))
    if json.loads((fixture / "cases.json").read_text(encoding="utf-8")) != plan:
        raise ValueError("manual review fixture does not cover the expected cases")
    identities = {}
    for case in plan["cases"]:
        if case["state"] == "unsupported":
            continue
        identifier = case["id"]
        hashes = {}
        for filename, key in (("input.tsv", "inputSha256"), ("expected.tsv", "decisionSha256")):
            reference = canonical / identifier / filename
            supplied = fixture / identifier / filename
            expected_hash = digest(reference)
            if supplied.stat().st_size != reference.stat().st_size or digest(supplied) != expected_hash:
                raise ValueError(f"manual TSV does not match source case: {identifier}/{filename}")
            hashes[key] = expected_hash
        identities[identifier] = hashes
    output.mkdir(parents=True, exist_ok=False)
    actual = []
    for case in plan["cases"]:
        identifier, state = case["id"], case["state"]
        if state == "unsupported":
            actual.append(case)
            continue
        # Execute the regenerated case so concurrent changes to the supplied TSV cannot change what was tested.
        process = subprocess.run(
            runtime + fixture_args(canonical / identifier, 1, 0, 1, "suffixIndex"),
            capture_output=True, check=False, timeout=timeout,
        )
        (output / f"{identifier}.stdout").write_bytes(process.stdout)
        (output / f"{identifier}.stderr").write_bytes(process.stderr)
        passed = (
            process.returncode == 0 if state == "must-match" else
            state == "must-reject" and process.returncode != 0 and b"Protected synthetic zone" in process.stderr
        )
        actual.append({**case, **identities[identifier], "exitCode": process.returncode, "passed": passed})
    (output / "results.json").write_text(json.dumps(actual, indent=2) + "\n", encoding="utf-8")
    if any(not row["passed"] for row in actual if row["state"] != "unsupported"):
        raise ValueError("manual policy controls did not pass")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("compile", "benchmark", "manual"))
    parser.add_argument("--gradle-user-home", type=Path)
    parser.add_argument("--classes", required=True, type=Path)
    parser.add_argument("--fixture", type=Path)
    parser.add_argument("--rounds", type=int, default=4)
    parser.add_argument("--warmups", type=int, default=3)
    parser.add_argument("--heap-mib", type=int, default=512)
    parser.add_argument("--readers", type=int, default=1)
    parser.add_argument("--first-index", choices=("suffixIndex", "reverseTrie"), default="suffixIndex")
    parser.add_argument("--timeout-seconds", type=int, default=90)
    parser.add_argument("--results", type=Path)
    args = parser.parse_args()
    try:
        cache = compiler_cache(args.gradle_user_home)
        if args.command == "compile":
            compile_stand(cache, args.classes)
        else:
            if args.fixture is None or not 128 <= args.heap_mib <= 4096:
                parser.error("run requires --fixture and a heap budget of 128..4096 MiB")
            if not 1 <= args.timeout_seconds <= 600:
                parser.error("run requires a time budget of 1..600 seconds")
            runtime = verified_runtime(cache, args.classes, args.heap_mib)
            if args.command == "manual":
                if args.results is None:
                    parser.error("manual verification requires --results")
                verify_manual(runtime, args.fixture, args.results, args.timeout_seconds)
            else:
                subprocess.run(runtime + fixture_args(
                    args.fixture, args.rounds, args.warmups, args.readers, args.first_index,
                ), check=True, timeout=args.timeout_seconds)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
