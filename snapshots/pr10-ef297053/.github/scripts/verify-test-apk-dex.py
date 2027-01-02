"""Проверка границы DEX самостоятельно загружаемых компонентов AndroidTest APK."""

import argparse
from collections import defaultdict
import re
import subprocess
import tempfile
from pathlib import Path
from zipfile import BadZipFile, ZipFile


PACKAGE = "Lorg/adaptivedpi/android/"
STANDALONE = ("SafTestProvider", "AppTransportProbe", "HostedDiagnosticShareActivity")
SELF_TARGET = ("HostedSafObserverRunner", "HostedSafProcessInstrumentedTest", "SafTask",
               "HostedDocumentsUi", "HostedSystemUi")
SAF_TEST = "HostedSafProcessInstrumentedTest"
SAF_METHOD = "returnsFromOpenTransportPickerAfterProcessDeath"
TEST_ONLY = (*STANDALONE, *SELF_TARGET, "SafFixture", "SafFixtureInstrumentedTest",
             "DiagnosticDocumentRecoveryChecks", "HostedSafTaskKt")
PLATFORM = ("Landroid/", "Ljava/", "Ljavax/", "Ldalvik/annotation/")
INTRINSICS = "Lkotlin/jvm/internal/Intrinsics;"
MONITORING_INSTRUMENTATION = "Landroidx/test/runner/MonitoringInstrumentation;"
ANDROID_JUNIT_RUNNER = "Landroidx/test/runner/AndroidJUnitRunner;"
OBSERVER_RUNTIME_PREFIXES = ("Landroidx/test/", "Landroidx/tracing/", "Lkotlin/", "Lorg/junit/", "Lorg/hamcrest/")
CLASS = re.compile(r"^\s*Class descriptor\s*:\s*'([^']+)'")
REFERENCE = re.compile(r"L[\w/$]+;")


def family(descriptor, name):
    return descriptor == f"{PACKAGE}{name};" or descriptor.startswith(f"{PACKAGE}{name}$")


SOURCE_TEST = re.compile(r"^\s*@Test(?:\([^\n]*\))?\s*\n\s*fun (\w+)\(", re.MULTILINE)
METHOD_FIELD = re.compile(r"^\s*(name|type|access)\s*:\s*(.*?)\s*$")


def expected_test_methods(root):
    expected = {}
    for path in sorted(root.rglob("*.kt")):
        source = path.read_text(encoding="utf-8")
        count = len(re.findall(r"^\s*@Test\b", source, re.MULTILINE))
        if not count:
            continue
        methods = SOURCE_TEST.findall(source)
        package = re.search(r"^package ([\w.]+)$", source, re.MULTILINE)
        if (len(methods) != count or len(set(methods)) != count or not package
                or not re.search(rf"^class {re.escape(path.stem)}\b", source, re.MULTILINE)):
            raise ValueError(f"{path.name}: неизвестная форма методов Android JUnit")
        descriptor = "L" + package[1].replace(".", "/") + "/" + path.stem + ";"
        if descriptor in expected:
            raise ValueError("Повтор исходного класса Android JUnit")
        expected[descriptor] = set(methods)
    if not expected:
        raise ValueError("Каталог Android JUnit пуст")
    descriptor = f"{PACKAGE}{SAF_TEST};"
    if descriptor in expected:
        raise ValueError("Наблюдатель SAF должен иметь единственное объявление Java")
    java_saf_test = False
    for path in root.rglob("*.java"):
        source = path.read_text(encoding="utf-8")
        count = len(re.findall(r"@Test\b", source))
        if not count:
            continue
        if (path.relative_to(root).as_posix() != f"java/org/adaptivedpi/android/{SAF_TEST}.java"
                or count != 1
                or not re.search(r"^package org\.adaptivedpi\.android;$", source, re.MULTILINE)
                or not re.search(rf"^public final class {SAF_TEST}\s*\{{", source, re.MULTILINE)
                or not re.search(rf"(?m)^\s*@Test\s*\n\s*public void {SAF_METHOD}\(\) throws Throwable \{{", source)):
            raise ValueError(f"{path.name}: неизвестная форма Android JUnit Java")
        java_saf_test = True
    if not java_saf_test:
        raise ValueError("Нет адресного Java-теста наблюдателя SAF")
    expected[descriptor] = {SAF_METHOD}
    return expected


def verify_test_signatures(expected, signatures):
    for descriptor, methods in sorted(expected.items()):
        for method in sorted(methods):
            actual = signatures.get((descriptor, method), [])
            if len(actual) != 1 or actual[0][0] != "()V":
                raise ValueError(f"{descriptor}#{method}: требуется одна DEX-сигнатура ()V, получено {actual}")
            access = actual[0][1].partition("(")[2].rstrip(")").split()
            if "PUBLIC" not in access or "STATIC" in access:
                raise ValueError(f"{descriptor}#{method}: JUnit требует публичный метод экземпляра")
            print(f"{descriptor}#{method} ()V PUBLIC")
    print(f"Android JUnit: проверено сигнатур {sum(map(len, expected.values()))}")


def inspect(apk, dexdump, disassemble, test_methods=None):
    classes = {}
    signatures = defaultdict(list)
    with ZipFile(apk) as archive, tempfile.TemporaryDirectory() as temp:
        entries = [name for name in archive.namelist() if re.fullmatch(r"classes(?:[0-9]+)?\.dex", name)]
        if not entries:
            raise ValueError(f"{apk.name}: отсутствует DEX")
        for entry in entries:
            path = Path(temp) / entry
            path.write_bytes(archive.read(entry))
            options = ["-a", "-d"] if disassemble else []
            with subprocess.Popen([dexdump, *options, path], stdout=subprocess.PIPE,
                                  encoding="utf-8", errors="replace") as dump:
                dependencies = None
                annotations = set()
                reading_annotations = False
                descriptor = None
                method_fields = {}
                for line in dump.stdout:
                    if line.startswith("Class #"):
                        # dexdump выводит аннотации перед дескриптором следующего класса.
                        dependencies = None
                        descriptor = None
                        method_fields.clear()
                        reading_annotations = line.rstrip().endswith("annotations:")
                        continue
                    match = CLASS.match(line)
                    if match:
                        descriptor = match[1]
                        if descriptor in classes:
                            raise ValueError(f"{apk.name}: повтор класса {descriptor}")
                        original_check = any(family(descriptor, name) for name in (*STANDALONE, *SELF_TARGET))
                        dependencies = None
                        if disassemble and original_check:
                            dependencies = annotations.copy()
                        elif disassemble and descriptor.startswith(OBSERVER_RUNTIME_PREFIXES):
                            # Kotlin metadata includes source-level aliases without JVM class definitions.
                            dependencies = set()
                        classes[descriptor] = dependencies
                        annotations.clear()
                    elif test_methods and descriptor in test_methods and (field := METHOD_FIELD.match(line)):
                        field_name, value = field.groups()
                        if field_name == "name":
                            method_fields = {}
                        method_fields[field_name] = value.strip("'")
                        if field_name == "access":
                            method = method_fields.get("name")
                            proto = method_fields.get("type", "")
                            if method in test_methods[descriptor] and proto.startswith("("):
                                signatures[descriptor, method].append((proto, value))
                    elif reading_annotations:
                        annotations.update(REFERENCE.findall(line))
                    elif dependencies is not None:
                        dependencies.update(REFERENCE.findall(line))
                if dump.wait() != 0:
                    raise ValueError(f"dexdump завершился с ошибкой для {apk.name}/{entry}")
            path.unlink()
    print(f"{apk.name}: DEX {len(entries)}, Intrinsics определён: {INTRINSICS in classes}")
    if test_methods is not None:
        verify_test_signatures(test_methods, signatures)
    return classes


def verify(dexdump, debug, android_test, release):
    for apk in (debug, release):
        classes = inspect(apk, dexdump, disassemble=False)
        unexpected = sorted(clazz for clazz in classes if any(family(clazz, name) for name in TEST_ONLY))
        if unexpected:
            raise ValueError(f"{apk.name}: в приложении обнаружены классы AndroidTest: {unexpected}")
        print(f"{apk.name}: классы SAF-фикстуры и тестового приёмника отсутствуют")

    sources = Path(__file__).resolve().parents[2] / "app/src/androidTest"
    classes = inspect(android_test, dexdump, disassemble=True, test_methods=expected_test_methods(sources))
    for name in STANDALONE:
        if f"{PACKAGE}{name};" not in classes:
            raise ValueError(f"{android_test.name}: нет класса {name}")
        own = {descriptor for descriptor in classes if family(descriptor, name)}
        unexpected = {}
        for descriptor in sorted(own):
            references = classes[descriptor]
            if not references:
                raise ValueError(f"Не удалось прочитать ссылки DEX класса {descriptor}")
            foreign = sorted(ref for ref in references if ref not in own and not ref.startswith(PLATFORM))
            if foreign:
                unexpected[descriptor] = foreign
        if unexpected:
            raise ValueError(f"{name}: зависимости вне Android/Java и собственной группы DEX: {unexpected}")
        print(f"{name}: проверено классов {len(own)}, зависимости ограничены Android/Java и своей группой")
    verify_self_target(android_test, classes)


def verify_observer_runtime(apk, classes):
    # Limit the static closure to the bundled runner families. This does not
    # execute ART or prove runtime-only reflection or framework calls.
    pending = [ANDROID_JUNIT_RUNNER, MONITORING_INSTRUMENTATION, INTRINSICS]
    seen = set()
    while pending:
        descriptor = pending.pop()
        if descriptor in seen:
            continue
        if descriptor not in classes:
            raise ValueError(f"{apk.name}: в DEX self-target SAF нет {descriptor}")
        references = classes[descriptor]
        if references is None:
            raise ValueError(f"{apk.name}: не прочитаны ссылки DEX self-target SAF {descriptor}")
        seen.add(descriptor)
        pending.extend(sorted(ref for ref in references if ref.startswith(OBSERVER_RUNTIME_PREFIXES)))
    print(f"{apk.name}: замыкание runtime self-target SAF {len(seen)} классов")


def verify_self_target(apk, classes):
    verify_observer_runtime(apk, classes)
    for name in SELF_TARGET:
        if f"{PACKAGE}{name};" not in classes:
            raise ValueError(f"{apk.name}: нет самостоятельного класса {name}")
    own = {descriptor for descriptor in classes if any(family(descriptor, name) for name in SELF_TARGET)}
    for descriptor in sorted(own):
        references = classes[descriptor]
        if not references:
            raise ValueError(f"Не удалось прочитать ссылки DEX класса {descriptor}")
        foreign = sorted(ref for ref in references
                         if ref not in own and not ref.startswith(PLATFORM)
                         and not (ref.startswith(("Landroidx/test/", "Lorg/junit/")) and ref in classes))
        if foreign:
            raise ValueError(f"{descriptor}: зависимости недоступны на самостоятельном пути SAF: {foreign}")
    print(f"{apk.name}: проверено самостоятельных классов SAF {len(own)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dexdump", type=Path)
    parser.add_argument("debug", type=Path)
    parser.add_argument("android_test", type=Path)
    parser.add_argument("release", type=Path)
    args = parser.parse_args()
    try:
        verify(args.dexdump, args.debug, args.android_test, args.release)
    except (OSError, BadZipFile, ValueError, KeyError) as error:
        parser.exit(1, f"Состав DEX не подтверждён: {error}\n")


if __name__ == "__main__":
    main()
