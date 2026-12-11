"""Negative controls for contradictory live terminals and equal-time VPN completion records."""

import unittest

from collect_accounting import summarize, verify_instrumentation
from test_collect_accounting import STOCK_IDENTITY, protocol, sample, scenario


class BoundaryOrderTest(unittest.TestCase):
    def collect(self, android, fixture, receipt):
        rows, method = verify_instrumentation(protocol(android))
        self.assertEqual(method, "PASS")
        return summarize(method, rows, fixture, receipt, STOCK_IDENTITY)

    def test_conflicting_live_terminals_cannot_confirm_live(self):
        for insert_at in (8, 9):
            with self.subTest(insert_at=insert_at):
                android, fixture, receipt = scenario()
                android.insert(insert_at, sample("window_end", 110, sent=0, received=0))
                result = self.collect(android, fixture, receipt)
                self.assertEqual(result["directControl"], "A_DIRECT")
                self.assertEqual(result["vpnAttribution"], "RELAY_CONFIRMED")
                self.assertEqual(result["liveAccounting"], "UNRESOLVED_WINDOW_ISOLATION")
                self.assertEqual(result["accounting"], "UNRESOLVED_WINDOW_ISOLATION")
                self.assertEqual(result["finalAccounting"], "EVIDENCE_MATCH")
                self.assertEqual(result["stop"], "PASS")

    def test_duplicate_of_one_terminal_cannot_select_the_other(self):
        android, fixture, receipt = scenario()
        android.insert(8, sample("window_end", 110, sent=0, received=0))
        android.insert(9, sample("window_end", 110, sent=0, received=0))
        result = self.collect(android, fixture, receipt)
        self.assertEqual(result["liveAccounting"], "UNRESOLVED_WINDOW_ISOLATION")
        self.assertEqual(result["finalAccounting"], "EVIDENCE_MATCH")
        self.assertEqual(result["stop"], "PASS")

    def test_equal_timestamp_uses_echo_then_eof_record_order(self):
        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                android, fixture, receipt = scenario()
                echo, eof = android[5:7]
                eof["ms"] = echo["ms"]
                if reverse:
                    android[5:7] = eof, echo
                result = self.collect(android, fixture, receipt)
                self.assertEqual(result["directControl"], "A_DIRECT")
                self.assertEqual(result["vpnAttribution"], "UNRESOLVED" if reverse else "RELAY_CONFIRMED")
                self.assertEqual(result["accounting"], "UNRESOLVED" if reverse else "EVIDENCE_MATCH")
                self.assertEqual(result["stop"], "PASS")

    def test_equal_timestamp_uses_eof_then_capture_record_order(self):
        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                android, fixture, receipt = scenario()
                eof = android[6]
                capture = next(row for row in android if row["event"] == "relay_capture")
                capture["ms"] = eof["ms"]
                android.remove(capture)
                android.insert(6 if reverse else 7, capture)
                result = self.collect(android, fixture, receipt)
                self.assertEqual(result["directControl"], "A_DIRECT")
                self.assertEqual(result["vpnAttribution"], "UNRESOLVED" if reverse else "RELAY_CONFIRMED")
                self.assertEqual(result["accounting"], "UNRESOLVED" if reverse else "EVIDENCE_MATCH")
                self.assertEqual(result["stop"], "PASS")

    def test_single_window_end_can_prove_publication_failure(self):
        android, fixture, receipt = scenario()
        live = sample("window_end", 8101)
        live["published"].update(sent=0, received=0)
        android[8] = live
        result = self.collect(android, fixture, receipt)
        self.assertEqual(result["vpnAttribution"], "RELAY_CONFIRMED")
        self.assertEqual(result["liveAccounting"], "C_LIVE_PUBLICATION")
        self.assertEqual(result["finalAccounting"], "EVIDENCE_MATCH")
        self.assertEqual(result["stop"], "PASS")
