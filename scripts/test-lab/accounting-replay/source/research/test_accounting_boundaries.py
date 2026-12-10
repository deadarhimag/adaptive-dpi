
"""Independent counterexamples for causal evidence in the accounting collector."""
import argparse
import json
from pathlib import Path
import sys
import unittest

from collect_accounting import summarize, verify_instrumentation
from test_collect_accounting import STOCK_IDENTITY, protocol, scenario


def set_ready_after_exchange(android, fixture):
    fixture[0]["timeNs"] = fixture[-2]["timeNs"] + 1


def reverse_fixture_completion(android, fixture):
    fixture[3], fixture[4] = fixture[4], fixture[3]


def reuse_fixture_connection(android, fixture):
    fixture[3]["connection"] = fixture[4]["connection"] = fixture[1]["connection"]


def use_boolean_attempt(android, fixture):
    fixture[3]["attempt"] = fixture[4]["attempt"] = True


def use_boolean_endpoint_id(android, fixture):
    fixture[2]["connection"] = True


def postpone_direct_control(android, fixture):
    echo, eof = android[1:3]
    del android[1:3]
    echo["ms"], eof["ms"] = 120, 121
    android[7:7] = [echo, eof]


def postpone_route(android, fixture):
    route = android.pop(3)
    route["ms"] = 120
    android.insert(8, route)


def move_eof_past_stop_request(android, fixture):
    eof = android.pop(6)
    eof["ms"] = 8190
    android.insert(8, eof)


def invert_read_intervals(android, fixture):
    android[8].update(rawStartedMs=109, rawEndedMs=109)

def move_detail_past_journal(android, fixture):
    detail = android.pop(11)
    detail["ms"] = android[11]["ms"]
    android.insert(12, detail)


def use_boolean_dropped_count(android, fixture):
    android[12]["dropped"] = False


def reverse_fixture_attempts(android, fixture):
    fixture[1:5] = fixture[3:5] + fixture[1:3]
    for pair in (0, 1):
        for offset in (0, 1):
            fixture[1 + pair * 2 + offset].update(connection=pair + 1, timeNs=2 + pair * 2 + offset)


def use_floating_payload_receipts(android, fixture):
    fixture[4].update(rx=5.0, tx=5.0)
    android[-1].update(sent=5.0, received=5.0)


def use_boolean_released_counters(android, fixture):
    android[10]["raw"]["activeTcp"] = False
    android[10]["published"]["connections"] = False


def put_io_after_live_at_equal_time(android, fixture):
    proof = android.pop(7)
    proof.update(ms=110, observedMs=110)
    android.insert(8, proof)


def put_stop_after_final_at_equal_time(android, fixture):
    stop = android.pop(9)
    stop["ms"] = 8201
    android.insert(10, stop)


def use_boolean_preparations(android, fixture):
    android[13]["prepares"] = True


def use_boolean_endpoint_candidate_count(android, fixture):
    android[5]["candidateCount"] = True


def skip_fixture_connection_id(android, fixture):
    fixture[3]["connection"] = fixture[4]["connection"] = 3


def sample_before_stop(android, fixture):
    android[10].update(publishedStartedMs=80, publishedEndedMs=80, rawStartedMs=89, rawEndedMs=89)


CONTROLS = {
    "fixture-ready-after-exchange": (set_ready_after_exchange, "vpnAttribution", "UNRESOLVED"),
    "fixture-end-before-start": (reverse_fixture_completion, "vpnAttribution", "UNRESOLVED"),
    "fixture-connection-reused": (reuse_fixture_connection, "vpnAttribution", "UNRESOLVED"),
    "boolean-fixture-attempt": (use_boolean_attempt, "vpnAttribution", "UNRESOLVED"),
    "boolean-fixture-connection": (use_boolean_endpoint_id, "vpnAttribution", "UNRESOLVED"),
    "direct-control-after-vpn": (postpone_direct_control, "vpnAttribution", "UNRESOLVED"),
    "route-after-live-sample": (postpone_route, "vpnAttribution", "UNRESOLVED"),
    "client-eof-after-stop-request": (move_eof_past_stop_request, "finalAccounting", "UNRESOLVED_FINAL_IO"),
    "raw-read-before-published-read": (invert_read_intervals, "liveAccounting", "UNRESOLVED_LIVE_SAMPLE_AFTER_IO"),
    "journal-detail-after-closure": (move_detail_past_journal, "journal", "INCOMPLETE"),
    "boolean-journal-drop-count": (use_boolean_dropped_count, "journal", "INCOMPLETE"),
    "fixture-vpn-before-direct": (reverse_fixture_attempts, "vpnAttribution", "UNRESOLVED"),
    "floating-payload-counts": (use_floating_payload_receipts, "vpnAttribution", "UNRESOLVED"),
    "boolean-release-counts": (use_boolean_released_counters, "stop", "INCOMPLETE"),
    "io-after-live-at-same-time": (put_io_after_live_at_equal_time, "liveAccounting", "UNRESOLVED_LIVE_SAMPLE_AFTER_IO"),
    "stop-after-final-at-same-time": (put_stop_after_final_at_equal_time, "stop", "INCOMPLETE"),
    "boolean-preparation-count": (use_boolean_preparations, "liveAccounting", "UNRESOLVED_WINDOW_ISOLATION"),
    "boolean-relay-candidate-count": (use_boolean_endpoint_candidate_count, "vpnAttribution", "UNRESOLVED"),
    "fixture-connection-gap": (skip_fixture_connection_id, "vpnAttribution", "UNRESOLVED"),
    "final-sample-intervals-before-stop": (sample_before_stop, "stop", "INCOMPLETE"),
}


def evaluate(change=None, *, duplicate=False):
    android, fixture, receipt = scenario()
    if change is not None:
        change(android, fixture)
    wire = protocol(android)
    if duplicate:
        repeated = '"profile": false, "profile": true'
        wire = wire.replace('"profile": true', repeated, 1)
    records, method = verify_instrumentation(wire)
    return summarize(method, records, fixture, receipt, STOCK_IDENTITY)


def observations():
    result = []
    for name, (change, field, expected) in CONTROLS.items():
        outcome = evaluate(change)
        result.append({"control": name, "field": field, "expected": expected, "observed": outcome[field]})
    outcome = evaluate(duplicate=True)
    result.append({"control": "duplicate-android-json-field", "field": "method", "expected": "INCOMPLETE",
                   "observed": outcome["method"]})
    return result


class AccountingBoundariesTest(unittest.TestCase):
    def test_valid_control_retains_positive_accounting(self):
        outcome = evaluate()
        self.assertEqual(outcome["directControl"], "A_DIRECT")
        self.assertEqual(outcome["accounting"], "EVIDENCE_MATCH")
        self.assertEqual(outcome["stop"], "PASS")

    def test_invalid_claims_are_rejected(self):
        for row in observations():
            with self.subTest(control=row["control"]):
                self.assertEqual(row["observed"], row["expected"])

    def test_incomplete_vpn_exchange_does_not_remove_verified_direct_control(self):
        def remove_vpn_receipt(android, fixture):
            del fixture[3:5]
        outcome = evaluate(remove_vpn_receipt)
        self.assertEqual(outcome["directControl"], "A_DIRECT")
        self.assertEqual(outcome["vpnAttribution"], "UNRESOLVED")

    def test_socket_age_and_clock_domains_are_separate(self):
        def move_host_clock(android, fixture):
            for row in fixture[:-1]:
                row["timeNs"] += 12_345_678
        outcome = evaluate(move_host_clock)
        self.assertEqual(outcome["accounting"], "EVIDENCE_MATCH")


if __name__ == "__main__":
    if "--json" not in sys.argv:
        unittest.main()
    else:
        parser = argparse.ArgumentParser()
        parser.add_argument("--json", type=Path, required=True)
        args = parser.parse_args()
        args.json.write_text(json.dumps(observations(), indent=2) + "\n", encoding="utf-8")
