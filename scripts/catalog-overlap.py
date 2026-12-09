"""Measure the additional live-index retention when a DNS reader holds old rules."""
import gc
import json
from pathlib import Path
import sys
import tracemalloc
import weakref

sys.path.insert(0, str(Path(sys.argv[1]).resolve() / "scripts"))
from catalog_snapshot_research import CatalogView, prepare_index
from domain_research import Rule


def working_view(version, count):
    rules = (Rule(f"node-{index:05d}.g{version}.example", "exact", category="ads")
             for index in range(count))
    return CatalogView(version, prepare_index(rules), frozenset())


def observed_bytes():
    gc.collect()
    return tracemalloc.get_traced_memory()[0]


for count in (12_000, 24_000):
    tracemalloc.start()
    try:
        base = observed_bytes()
        first = working_view(1, count)
        one = observed_bytes()
        old_ref = weakref.ref(first)
        current = working_view(2, count)
        two = observed_bytes()
        for index in (0, count - 1):
            old_name = f"node-{index:05d}.g1.example"
            new_name = f"node-{index:05d}.g2.example"
            assert first.lookup(old_name).action == current.lookup(new_name).action == "block"
            assert first.lookup(new_name).action == current.lookup(old_name).action == "allow"
        first = None
        after = observed_bytes()
        assert old_ref() is None
        assert two > max(one, after) > base
        _, peak = tracemalloc.get_traced_memory()
        print(json.dumps({"rulesPerGeneration": count, "oneRetainedBytes": one - base,
                          "twoRetainedBytes": two - base, "afterReleaseBytes": after - base,
                          "peakTracedBytes": peak - base, "oldReaderReleased": True}), flush=True)
        del current
    finally:
        tracemalloc.stop()
