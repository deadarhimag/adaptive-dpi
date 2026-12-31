"""Compare a versioned synthetic suffix policy and immutable index footprints on the host."""
import argparse
from encodings import idna
from hashlib import sha256
import json
from pathlib import Path
import platform
import tracemalloc
import unicodedata
import weakref

from catalog_snapshot_research import prepare_index
from domain_research import Rule, normalize


SUFFIX_RULES = ("example", "shared.example", "*.wild.example", "!permit.wild.example")
SUFFIX_REVISION = "synthetic-suffix-1"


def registrable(name):
    labels = normalize(name)
    if not labels or labels[-1] != "example":
        return None
    lengths = []
    for rule in SUFFIX_RULES:
        suffix = rule.lstrip("!*").lstrip(".").split(".")
        size = len(suffix)
        if list(labels[-size:]) != suffix:
            continue
        if rule.startswith("!"):
            lengths = [size - 1]
            break
        if not rule.startswith("*") or len(labels) > size:
            lengths.append(size + int(rule.startswith("*")))
    width = max(lengths)
    return ".".join(labels[-width - 1:]) if len(labels) > width else None


def footprint():
    generations = []
    tracemalloc.start()
    records = []
    try:
        for generation in range(3):
            # Private only to the synthetic fixture. One candidate stays visible while
            # references held by two prior readers keep the older indices alive.
            rules = [Rule(f"entry-{n}.gen-{generation}.example", "branch") for n in range(2048)]
            raw = "".join(f"{rule.domain}\t{rule.scope}\t{rule.action}\n" for rule in rules).encode()
            snapshot = prepare_index(rules)
            del rules
            generations.append(snapshot)
            assert snapshot.lookup(f"child.entry-0.gen-{generation}.example").action == "block"
            assert snapshot.lookup(f"child.entry-2048.gen-{generation}.example").action == "allow"
            serialized_size = len(raw)
            del raw
            records.append({"generations": generation + 1, "serializedRuleBytes": serialized_size,
                            "hostTracedBytes": tracemalloc.get_traced_memory()[0]})
        refs = [weakref.ref(item) for item in generations]
        del generations[:2]
        assert all(ref() is None for ref in refs[:2]) and refs[2]() is not None
        retained = tracemalloc.get_traced_memory()[0]
    finally:
        tracemalloc.stop()
    return {"records": records, "afterTwoReadersReleaseBytes": retained, "rulesPerGeneration": 2048}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", type=Path, required=True)
    options = cli.parse_args()
    cases = (
        ("BÜCHER.example.", "xn--bcher-kva.example"),
        ("bu\u0308cher.example", "xn--bcher-kva.example"),
        ("faß.example", None),
        ("xn--fa-hia.example", None),
        ("shared.example", None),
        ("a.shared.example", "a.shared.example"),
        ("x.wild.example", None),
        ("y.x.wild.example", "y.x.wild.example"),
        ("permit.wild.example", "permit.wild.example"),
        ("www.permit.wild.example", "permit.wild.example"),
        ("example", None),
        ("a..example", None),
        ("elsewhere.invalid", None),
    )
    for name, expected in cases:
        assert registrable(name) == expected, name
    report = {"suffixRevision": SUFFIX_REVISION, "suffixRuleSha256": sha256("\n".join(SUFFIX_RULES).encode()).hexdigest(),
              "profile": {"runtime": platform.python_version(), "codec": "stdlib-idna",
                          "nfcUnicode": unicodedata.unidata_version, "nameprepUnicode": idna.unicodedata.unidata_version,
                          "normalization": "domain_research.normalize"},
              "cases": cases, "budgetEvidence": footprint()}
    options.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
