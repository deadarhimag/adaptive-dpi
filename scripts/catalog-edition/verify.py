"""Воспроизводит исходный DTO и один адресный перенос версии в Kotlin."""
import argparse
from base64 import b64encode
import json
import os
from pathlib import Path
import subprocess
import tempfile

from catalog_model import LOCAL_SOURCE_COMMIT, SOURCE_COMMIT, Rejected, git, prepare_git_edition, sha, wire_edition


HERE = Path(__file__).resolve().parent
SNAPSHOT = "engine/src/main/kotlin/org/adaptivedpi/android/engine/domain/DomainFilterSnapshot.kt"
SNAPSHOT_BLOB = "adb41839c9c8ccc1d11582a201b56f1a767665da"
SEAM_SHA = "c132694960ffddbcca2e50331238c9831ecd57406e7f2bd1bff6e681d014de5f"
ACCEPTED_DTO_SHA = "1646ff0de112ee3a1ea4a33e3e55f53bf362a9606e46b52c8d4760bf94e23728"
SOURCE_FIELDS = ("kind", "revision", "tree", "jsonSha256", "rulesSha256")
NOTICE_FIELDS = ("id", "url", "documentationLicense", "scope")
RULE_FIELDS = ("domain", "scope", "action", "category")
EVIDENCE_FIELDS = ("url", "locator", "lastUpdated")


def fields(record, keys):
    return [record[key] for key in keys]


def provenance_fields(edition, include_domains):
    result = [*fields(edition["source"], SOURCE_FIELDS), edition["edition"], edition["checkedOn"]]
    result.append(len(edition["notices"]))
    for notice in edition["notices"]:
        result.extend(fields(notice, NOTICE_FIELDS))
    result.append(len(edition["rowLinks"]))
    for rule, link in zip(edition["filterInput"]["rules"], edition["rowLinks"], strict=True):
        if include_domains:
            result.append(rule["domain"])
        result.extend((link["row"], link["rowSha256"], len(link["sourcePolicyIds"]), *link["sourcePolicyIds"],
                       len(link["evidence"])))
        for evidence in link["evidence"]:
            result.extend(fields(evidence, EVIDENCE_FIELDS))
    return result


def wire(values):
    def encode(value):
        if type(value) is int:
            return str(value).encode("ascii")
        return b"-" if value is None else b64encode(value.encode("utf-8"))
    return b"\n".join(map(encode, values)) + b"\n"


def cached(cache, group, name, version):
    jars = list((cache / group / name / version).glob(f"*/{name}-{version}.jar"))
    if len(jars) != 1:
        raise ValueError(f"unavailable or ambiguous cached dependency: {group}:{name}:{version}")
    return str(jars[0])


def kotlin_probe(dto, repo, cache):
    blob = git(repo, "rev-parse", f":{SNAPSHOT}").decode().strip()
    if blob != SNAPSHOT_BLOB or sha((HERE / "DomainCatalogEdition.kt").read_bytes()) != SEAM_SHA:
        raise ValueError("исходник Kotlin отличается от принятого стыка")
    snapshot = git(repo, "show", f":{SNAPSHOT}")
    kotlin = "2.3.21"
    stdlib = cached(cache, "org.jetbrains.kotlin", "kotlin-stdlib", kotlin)
    annotations = cached(cache, "org.jetbrains", "annotations", "13.0")
    compiler = os.pathsep.join((stdlib, annotations,
        cached(cache, "org.jetbrains.kotlinx", "kotlinx-coroutines-core-jvm", "1.10.2"),
        cached(cache, "org.jetbrains.kotlin", "kotlin-compiler-embeddable", kotlin),
        cached(cache, "org.jetbrains.kotlin", "kotlin-daemon-embeddable", kotlin),
        cached(cache, "org.jetbrains.kotlin", "kotlin-reflect", "1.6.10")))

    edition = json.loads(dto)
    # Меняется одно синтетическое поле. Исходные паспорта и правила остаются из Git.
    version = 2**53 + 1
    edition["filterInput"]["catalogVersion"] = version
    rules = edition["filterInput"]["rules"]
    rule_fields = [value for row in rules for value in fields(row, RULE_FIELDS)]
    payload = wire([version, len(rules), *rule_fields, *provenance_fields(edition, include_domains=False)])
    with tempfile.TemporaryDirectory(prefix="catalog-version-") as directory:
        scratch = Path(directory).resolve()
        if scratch.parent != Path(tempfile.gettempdir()).resolve():
            raise ValueError("временный каталог вне локальной области")
        kotlin_source = scratch / "DomainFilterSnapshot.kt"
        kotlin_source.write_bytes(snapshot)
        subprocess.run(["java", "-cp", compiler, "org.jetbrains.kotlin.cli.jvm.K2JVMCompiler",
                        "-no-stdlib", "-no-reflect", "-jvm-target", "17",
                        "-classpath", os.pathsep.join((stdlib, annotations)), "-d", str(scratch),
                        str(kotlin_source), str(HERE / "DomainCatalogEdition.kt"), str(HERE / "BridgeProbe.kt")],
                       check=True)
        classpath = os.pathsep.join((str(scratch), stdlib))
        result = subprocess.check_output(["java", "-cp", classpath, "BridgeProbeKt"], input=payload)
    expected = wire([version, *provenance_fields(edition, include_domains=True)])
    if result.replace(b"\r\n", b"\n") != expected:
        raise ValueError("Kotlin вернул другую версию, паспорт или привязку строки")
    print(f"PASS Kotlin staged blob {blob} seam SHA-256 {SEAM_SHA}")
    print(f"PASS new Git-derived probe version={version}; all provenance fields round-trip")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-repo", type=Path, required=True)
    parser.add_argument("--source-ref", default=SOURCE_COMMIT, choices=(SOURCE_COMMIT, LOCAL_SOURCE_COMMIT))
    parser.add_argument("--accepted-dto", type=Path)
    parser.add_argument("--kotlin-repo", type=Path)
    parser.add_argument("--gradle-cache", type=Path)
    args = parser.parse_args()
    if (args.kotlin_repo is None) != (args.gradle_cache is None):
        parser.error("укажите вместе --kotlin-repo и --gradle-cache")

    edition = prepare_git_edition(args.source_repo, args.source_ref)
    dto = wire_edition(edition)
    accepted_bytes = dto.replace(b"\n", b"\r\n")
    if sha(accepted_bytes) != ACCEPTED_DTO_SHA:
        raise ValueError("выход Git-пути отличается от принятого Android DTO")
    if args.accepted_dto and args.accepted_dto.read_bytes() != accepted_bytes:
        raise ValueError("расхождение с байтами принятого входа Android")
    try:
        prepare_git_edition(args.source_repo, "HEAD")
    except Rejected as error:
        if "закреплённая исходная ревизия" not in str(error):
            raise
    else:
        raise ValueError("плавающий исходный ref неожиданно принят")
    print(f"PASS exact local Git revision={args.source_ref}; tree={edition.source.tree}")
    print(f"PASS DTO SHA-256 LF={sha(dto)}; accepted CRLF={sha(accepted_bytes)}")
    if args.kotlin_repo is not None:
        kotlin_probe(dto, args.kotlin_repo, args.gradle_cache)


if __name__ == "__main__":
    main()
