"""Small, isolated CPython catalog format and retained-object pilot."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import gc
from hashlib import sha256
import json
from pathlib import Path
import platform
import random
from statistics import median
import subprocess
import sys
import tempfile
from threading import Lock
from time import perf_counter_ns
import tracemalloc

from catalog_snapshot_research import CatalogView, prepare_index
from catalog_update_research import RULES_LIMIT, decode_rules


def payload(rows, layout):
    return (json.dumps(rows, separators=(",", ":")).encode("ascii") if layout == "json"
            else "".join("\t".join(row) + "\n" for row in rows).encode("ascii"))


def decode(raw, layout):
    return decode_rules(payload(json.loads(raw), "tsv") if layout == "json" else raw)


def timed(action):
    start = perf_counter_ns()
    result = action()
    return result, perf_counter_ns() - start


def worker(path, layout, seed):
    raw, read_ns = timed(path.read_bytes)
    identity = sha256(raw).hexdigest()
    rules, decode_ns = timed(lambda: decode(raw, layout))
    index, prepare_ns = timed(lambda: prepare_index(rules))
    rng = random.Random(seed)
    queries = [(rules[rng.randrange(len(rules))].domain if offset % 2 else f"miss{offset}.example")
               for offset in range(512)]
    before = CatalogView(1, index, frozenset())
    replacement = CatalogView(2, index, frozenset())
    lock = Lock()
    current = before

    def publish():
        nonlocal current
        with lock:
            current = replacement

    _, publication_ns = timed(publish)

    def lookup(query):
        result, elapsed = timed(lambda: current.lookup(query))
        return result.action, elapsed

    serial, serial_ns = timed(lambda: list(map(lookup, queries)))
    with ThreadPoolExecutor(max_workers=4) as pool:
        parallel, parallel_ns = timed(lambda: list(pool.map(lookup, queries)))
    answers = [action for action, _ in serial]
    if answers != [action for action, _ in parallel]:
        raise ValueError("concurrent and serial decisions differ")

    # Retained Python allocations are measured on a second, separate build path.
    # Inputs, native memory and the finished timed index predate tracing.
    tracemalloc.start()
    sample = prepare_index(decode(raw, layout))
    gc.collect()
    retained, peak = tracemalloc.get_traced_memory()
    del sample
    gc.collect()
    released, _ = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return {"layout": layout, "seed": seed, "rules": len(rules), "queries": len(queries),
            "bytes": len(raw), "sha256": identity, "decisionsSha256": sha256("\n".join(answers).encode()).hexdigest(),
            "python": sys.version.split()[0], "system": platform.system(),
            "readNs": read_ns, "parseAndValidateNs": decode_ns, "prepareIndexNs": prepare_ns,
            "publicationOnlyNs": publication_ns, "serialWallNs": serial_ns,
            "fourReaderWallNs": parallel_ns, "serialQueryNs": [ns for _, ns in serial],
            "fourReaderQueryNs": [ns for _, ns in parallel], "medianQueryNs": median(ns for _, ns in serial),
            "pythonTrackedRetainedBytes": retained, "pythonTrackedPeakBytes": peak,
            "pythonTrackedAfterReleaseBytes": released}


def compare(size, seed, repeats):
    rng = random.Random(seed)
    rows = [[f"ad{i}.group{rng.randrange(250)}.example", "branch", "block", "ads"] for i in range(size)]
    records = []
    with tempfile.TemporaryDirectory(prefix="catalog-format-research-") as temporary:
        root = Path(temporary)
        for layout in ("tsv", "json"):
            raw = payload(rows, layout)
            if len(raw) > RULES_LIMIT:
                raise ValueError("representation exceeds the catalog experiment limit")
            (root / layout).write_bytes(raw)
        for repeat in range(repeats):
            for layout in (("tsv", "json") if repeat % 2 == 0 else ("json", "tsv")):
                process = subprocess.run([sys.executable, "-B", __file__, "--worker", str(root / layout),
                                          "--layout", layout, "--seed", str(seed)], check=True,
                                         stdout=subprocess.PIPE, timeout=120)
                records.append(json.loads(process.stdout))
    if len({item["decisionsSha256"] for item in records}) != 1:
        raise ValueError("format decision digests differ")
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rules", type=int, default=12000)
    parser.add_argument("--seed", type=int, default=173)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--worker", type=Path)
    parser.add_argument("--layout", choices=("tsv", "json"), default="tsv")
    args = parser.parse_args()
    if not 1 <= args.rules <= 50_000 or not 1 <= args.repeats <= 5:
        parser.error("bounded pilot requires 1..50000 rules and 1..5 repetitions")
    data = worker(args.worker, args.layout, args.seed) if args.worker else compare(args.rules, args.seed, args.repeats)
    print(json.dumps(data, indent=2))


if __name__ == "__main__":
    main()
