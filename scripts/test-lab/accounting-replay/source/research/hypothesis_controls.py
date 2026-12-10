
"""Autonomous evidence controls. Inputs are in-memory model observations, not device data."""
import json
from pathlib import Path
import sys

from test_accounting_boundaries import evaluate


def direct_witness(android, fixture):
    android[5].update(client="c" * 64, relay=None, candidateCount=0)
    android[13].update(prepares=0, rows=0)
    del android[-2:]


def missing_path(android, fixture):
    android[5].update(relay=None, candidateCount=0)


def stale_generation(android, fixture):
    android[8]["sameOwnerGeneration"] = False


def wrong_owner(android, fixture):
    for index in (4, 8):
        android[index]["sameRelayOwner"] = False
        android[index]["relayRaw"] = android[index]["raw"].copy()


def window_end(android):
    android[8].update(phase="window_end", ms=8101, rawStartedMs=8100, rawEndedMs=8100,
                      publishedStartedMs=8100, publishedEndedMs=8100)


def raw_mismatch(android, fixture):
    window_end(android)
    android[8]["raw"].update(sent=0, received=0)


def publication_mismatch(android, fixture):
    window_end(android)
    android[8]["published"].update(sent=0, received=0)


def incomplete_io(android, fixture):
    del android[7]


def excessive_useful_bytes(android, fixture):
    window_end(android)
    android[8]["raw"].update(sent=10, received=10)


def concurrent_exchange(android, fixture):
    android[8]["raw"]["openedTcp"] = 2


def raw_final_mismatch(android, fixture):
    android[10]["finalRaw"].update(sent=0, received=0)


def published_final_mismatch(android, fixture):
    android[10]["published"].update(sent=0, received=0)


def missing_final(android, fixture):
    android[10]["finalRaw"] = None


def unknown_final_owner(android, fixture):
    android[10]["sameRelayOwner"] = None


def incomplete_journal(android, fixture):
    android[12].update(dropped=1, completeRecords=False)


def unknown_detail(android, fixture):
    android[11]["failure"].update(operation=None)


CASES = (
    ("coherent-owner-two-snapshots", None, "accounting", "EVIDENCE_MATCH"),
    ("confirmed-direct-path", direct_witness, "accounting", "A_DIRECT"),
    ("same-echo-unattributed", missing_path, "accounting", "UNRESOLVED"),
    ("stale-generation", stale_generation, "accounting", "UNRESOLVED_COUNTER_OWNERSHIP"),
    ("counter-owner-differs", wrong_owner, "accounting", "B_OWNER_MISMATCH"),
    ("raw-bytes-mismatch-after-deadline", raw_mismatch, "accounting", "C_RAW_ACCOUNTING"),
    ("published-bytes-mismatch-after-deadline", publication_mismatch, "accounting", "C_LIVE_PUBLICATION"),
    ("incomplete-operation", incomplete_io, "accounting", "UNRESOLVED_IO_COMPLETION"),
    ("larger-counter-delta-is-rejected", excessive_useful_bytes, "accounting", "C_RAW_ACCOUNTING"),
    ("nonisolated-aggregate", concurrent_exchange, "accounting", "UNRESOLVED_WINDOW_ISOLATION"),
    ("raw-finalization", raw_final_mismatch, "finalAccounting", "C_RAW_FINALIZATION"),
    ("final-publication", published_final_mismatch, "finalAccounting", "C_FINAL_PUBLICATION"),
    ("missing-final-sample", missing_final, "finalAccounting", "UNRESOLVED_FINAL_SAMPLE"),
    ("unknown-final-generation-owner", unknown_final_owner, "finalAccounting", "UNRESOLVED_FINAL_SCOPE"),
    ("lost-late-records", incomplete_journal, "journal", "INCOMPLETE"),
    ("known-total-unknown-detail", unknown_detail, "journalDetails", "INCOMPLETE"),
)

if __name__ == "__main__":
    report = []
    for case, change, key, expected in CASES:
        result = evaluate(change)
        assert result[key] == expected, (case, expected, result[key])
        report.append({"case": case, "field": key, "expected": expected, "observed": result[key],
                       "journalCounts": result["journalCounts"], "observedCategories": result["categoryCountsObserved"]})
    Path(sys.argv[1]).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"{len(report)} counter- and publication-controls passed")
