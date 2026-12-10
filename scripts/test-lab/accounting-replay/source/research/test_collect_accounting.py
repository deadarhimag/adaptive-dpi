import json
import unittest

from collect_accounting import APP, CLASS, METHOD, STOCK_CERT, STOCK_FALLBACK, summarize, verify_instrumentation


EXPECTED_TEST = "1246" * 16
OTHER_TEST = "6431" * 16
STOCK_IDENTITY = {"profile": "STOCK_115", "appSha256": APP, "testSha256": EXPECTED_TEST,
                  "certificateSha256": STOCK_CERT, "sourceTestSha256": STOCK_FALLBACK}


def event(name, ms, **kwargs):
    return {"event": name, "ms": ms, **kwargs}


def sample(phase, ms, sent=5, received=5, after=False, before=False):
    raw = {"sent": sent, "received": received, "openedTcp": int(not before), "openedUdp": 0,
           "activeTcp": 0, "activeUdp": 0, "pending": 0}
    published = {"sent": sent, "received": received, "generation": "same", "finalized": after,
                 "running": not after, "tunSent": 3 if before else 7, "tunReceived": 0 if before else 1,
                 "openedTcp": int(not before), "openedUdp": 0, "connections": 0, "errors": 2 if after else 0}
    return event("sample", ms, phase=phase, controllerState="Idle" if after else "EngineRunning",
                 ownerActive=None if after else True, sameOwnerGeneration=True, sameRelayOwner=True,
                 physicalNetworkStillPresent=True, publisher="GUARDED_SOURCE", raw=raw, published=published,
                 finalRaw=raw.copy() if after else None,
                 publishedStartedMs=ms, publishedEndedMs=ms, rawStartedMs=ms, rawEndedMs=ms)


def fixture_records():
    rows = [{"kind": "fixture", "event": "ready", "ports": [39060, 39061], "timeNs": 1}]
    for attempt, endpoint in enumerate(("a" * 64, "c" * 64)):
        base = {"kind": "fixture", "attempt": attempt, "fingerprint": endpoint, "connection": 1 + attempt}
        rows.append(dict(base, event="start", timeNs=2 + attempt * 2))
        rows.append(dict(base, event="end", timeNs=3 + attempt * 2, exact=True, nonceMatched=True, rx=5, tx=5, eof=True))
    return rows + [{"kind": "fixture", "event": "stopped"}]


def scenario():
    android = [
        event("admission", 0, profile=True, packageProfile="STOCK_115", uidMatches=True, vpnAbsent=True, consent=True),
        event("echo", 10, attempt=0, matched=True, client="a" * 64),
        event("client_eof", 11, attempt=0, observed=True),
        event("route", 50, result="PASS"),
        sample("baseline", 80, 0, 0, before=True),
        event("echo", 100, attempt=1, matched=True, client="b" * 64, relay="c" * 64, candidateCount=1,
              echoObservedMs=100, deadlineMs=8100),
        event("client_eof", 102, attempt=1, observed=True),
        event("io_complete", 104, attempt=1, observedMs=104, withinDeadline=True),
        sample("live_match", 110),
        event("stop", 8200, requestedMs=8150, requestIssued=True, restored=True, idle=True, vpnAbsent=True),
        sample("after_stop", 8201, after=True),
        event("journal_entry", 8300, counts=2, phase="Stopping",
              failure={"category": "CANCELLED", "code": "SESSION_CANCELLED", "subsystem": "TUN",
                       "operation": "READ", "direction": "OUTBOUND", "protocol": "NONE"}),
        event("journal", 8301, finished=True, storageError=False, dropped=0, total=2, details=1,
              completeRecords=True, byCategory={"CANCELLED": 2}),
        event("relay_capture", 8302, complete=True, prepares=1, foreignRows=0, rows=2),
        event("relay", 8303, attempt=1, captureIndex=0, phase="first-read", sameGeneration=True, bytes=2),
        event("relay", 8304, attempt=1, captureIndex=1, phase="outcome", sameGeneration=True, sent=5, received=5),
    ]
    receipt = {"appSha256Before": APP, "appSha256After": APP, "testIdentityVerified": True,
               "testSha256Before": EXPECTED_TEST, "testSha256After": EXPECTED_TEST,
               "preflightConfirmed": True, "restorationConfirmed": True}
    return android, fixture_records(), receipt


def protocol(rows, code="0"):
    identifiers = {"test": METHOD, "class": CLASS, "numtests": "1", "current": "1", "id": "AndroidJUnitRunner"}
    header = "".join(f"INSTRUMENTATION_STATUS: {key}={value}\n" for key, value in identifiers.items())
    return (header + "INSTRUMENTATION_STATUS_CODE: 1\n" +
            "".join(f"INSTRUMENTATION_STATUS: physicalAccounting={json.dumps(row)}\nINSTRUMENTATION_STATUS_CODE: 2\n"
                    for row in rows) + header + f"INSTRUMENTATION_STATUS_CODE: {code}\n" +
            "INSTRUMENTATION_RESULT: stream=\nINSTRUMENTATION_CODE: -1\n")


class CollectorTest(unittest.TestCase):
    def setUp(self):
        self.android, self.fixture, self.receipt = scenario()
        self.identity = STOCK_IDENTITY.copy()

    def run_model(self):
        observed, method = verify_instrumentation(protocol(self.android))
        self.assertEqual(method, "PASS")
        return summarize(method, observed, self.fixture, self.receipt, self.identity)

    def test_complete_relay_pass_and_expected_stop_cancellations(self):
        result = self.run_model()
        self.assertEqual(result["directControl"], "A_DIRECT")
        self.assertEqual(result["vpnAttribution"], "RELAY_CONFIRMED")
        self.assertEqual(result["accounting"], "EVIDENCE_MATCH")
        self.assertEqual(result["stop"], "PASS")
        self.assertEqual(result["journal"], "COMPLETE")
        self.assertNotIn("c" * 64, json.dumps(result))

    def test_published_sample_before_deadline_never_proves_failure(self):
        with self.subTest("published at 8099, event emitted at 8101"):
            live = self.android[8]
            live.update(phase="window_end", ms=8101, rawStartedMs=8100, rawEndedMs=8100,
                        publishedStartedMs=8099, publishedEndedMs=8100)
            live["published"].update(sent=0, received=0)
            self.assertEqual(self.run_model()["accounting"], "UNRESOLVED_PUBLICATION_INTERMEDIATE")
        live.update(publishedStartedMs=8100)
        self.assertEqual(self.run_model()["accounting"], "C_LIVE_PUBLICATION")

    def test_raw_mismatch_boundary_is_measured_independently(self):
        live = self.android[8]
        live.update(phase="window_end", ms=8101, rawStartedMs=8099, rawEndedMs=8100,
                    publishedStartedMs=8099, publishedEndedMs=8099)
        live["raw"].update(sent=0, received=0)
        self.assertEqual(self.run_model()["accounting"], "UNRESOLVED_RAW_INTERMEDIATE")
        live.update(rawStartedMs=8100)
        self.assertEqual(self.run_model()["accounting"], "C_RAW_ACCOUNTING")

    def test_same_generation_does_not_replace_publisher_witness(self):
        self.android[8]["publisher"] = "UNKNOWN"
        self.assertEqual(self.run_model()["accounting"], "UNRESOLVED_COUNTER_OWNERSHIP")

    def test_no_stop_request_does_not_prove_stop_or_finalization(self):
        self.android[9].update(requestIssued=False, requestedMs=None)
        result = self.run_model()
        self.assertEqual(result["stop"], "INCOMPLETE")
        self.assertNotEqual(result["accounting"], "EVIDENCE_MATCH")

    def test_higher_udp_count_and_fixture_retry_are_detected(self):
        self.android[10]["raw"]["openedUdp"] = 1
        self.assertEqual(self.run_model()["finalAccounting"], "UNRESOLVED_FINAL_SCOPE")
        self.android[8]["raw"]["openedUdp"] = 1
        self.assertEqual(self.run_model()["liveAccounting"], "UNRESOLVED_WINDOW_ISOLATION")
        self.fixture.insert(-1, dict(self.fixture[-3], connection=3))
        self.assertEqual(self.run_model()["vpnAttribution"], "UNRESOLVED")

    def test_bad_final_order_or_state_does_not_confirm_stop(self):
        self.android[10]["controllerState"] = "EngineRunning"
        self.assertEqual(self.run_model()["stop"], "INCOMPLETE")
        self.android[10].update(ms=8000, controllerState="Idle")
        records, method = verify_instrumentation(protocol(sorted(self.android, key=lambda row: row["ms"])))
        result = summarize(method, records, self.fixture, self.receipt, self.identity)
        self.assertEqual(result["stop"], "INCOMPLETE")
        self.assertEqual(result["journal"], "INCOMPLETE")

    def test_live_failure_survives_unknown_final_owner(self):
        live = self.android[8]
        live.update(phase="window_end", ms=8101, rawStartedMs=8100, rawEndedMs=8100,
                    publishedStartedMs=8100, publishedEndedMs=8100)
        live["published"].update(sent=0, received=0)
        self.android[10]["publisher"] = "UNKNOWN"
        result = self.run_model()
        self.assertEqual(result["liveAccounting"], "C_LIVE_PUBLICATION")
        self.assertEqual(result["finalAccounting"], "UNRESOLVED_FINAL_SCOPE")

    def test_io_receipt_before_client_eof_cannot_establish_live(self):
        self.android[7]["observedMs"] = 101
        self.assertEqual(self.run_model()["liveAccounting"], "UNRESOLVED_LIVE_SAMPLE_AFTER_IO")

    def test_absent_io_timestamp_never_becomes_a_counter_failure(self):
        self.android.pop(7)
        self.assertEqual(self.run_model()["accounting"], "UNRESOLVED_IO_COMPLETION")

    def test_snapshot_without_same_owner_generation_is_unresolved(self):
        self.android[8]["sameOwnerGeneration"] = False
        self.assertEqual(self.run_model()["accounting"], "UNRESOLVED_COUNTER_OWNERSHIP")

    def test_blocked_terminal_preserves_rows_and_failing_method_is_parsed(self):
        records, method = verify_instrumentation(protocol(self.android, "-2"))
        self.assertEqual(method, "FAIL")
        self.assertEqual(records, self.android)
        records, method = verify_instrumentation(protocol(self.android).replace("INSTRUMENTATION_CODE: -1", ""))
        self.assertEqual(method, "INCOMPLETE")
        self.assertEqual(records, self.android)

    def test_probe_coverage_cannot_come_from_open_or_truncated_fixture(self):
        self.fixture.pop()
        self.assertEqual(self.run_model()["vpnAttribution"], "UNRESOLVED")

    def direct_during_vpn(self):
        self.android[5].update(client="c" * 64, relay=None, candidateCount=0)
        self.android[13].update(prepares=0, rows=0)
        del self.android[-2:]

    def test_incomplete_exchange_cannot_be_attributed_as_direct(self):
        self.direct_during_vpn()
        self.android[6]["observed"] = False
        self.fixture[-2].update(exact=False, eof=False)
        observed, method = verify_instrumentation(protocol(self.android, "-2"))
        result = summarize(method, observed, self.fixture, self.receipt, self.identity)
        self.assertEqual(result["vpnAttribution"], "UNRESOLVED")
        self.assertNotEqual(result["accounting"], "A_DIRECT")
        self.assertTrue(result["observations"]["1"]["clientEndpointMatch"])
        self.assertTrue(result["observations"]["1"]["clientEcho"])

    def test_completed_direct_exchange_requires_verified_pair(self):
        self.direct_during_vpn()
        self.assertEqual(self.run_model()["vpnAttribution"], "A_DIRECT")
        self.receipt["testIdentityVerified"] = False
        result = self.run_model()
        self.assertEqual(result["vpnAttribution"], "UNRESOLVED")
        self.assertNotEqual(result["accounting"], "A_DIRECT")
        self.assertTrue(result["observations"]["1"]["completeExchange"])

    def test_current_research_package_requires_its_own_exact_identity(self):
        self.android[0]["packageProfile"] = "ISOLATED_ACCOUNTING"
        identity = {"profile": "ISOLATED_ACCOUNTING", "appSha256": "a" * 64, "testSha256": "b" * 64}
        self.receipt.update(appSha256Before="a" * 64, appSha256After="a" * 64,
                            testSha256Before="b" * 64, testSha256After="b" * 64)
        observed, method = verify_instrumentation(protocol(self.android))
        self.assertEqual(summarize(method, observed, self.fixture, self.receipt)["vpnAttribution"], "UNRESOLVED")
        self.assertEqual(summarize(method, observed, self.fixture, self.receipt, identity)["vpnAttribution"], "RELAY_CONFIRMED")
        self.receipt["testSha256Before"] = "c" * 64
        self.assertEqual(summarize(method, observed, self.fixture, self.receipt, identity)["vpnAttribution"], "UNRESOLVED")

    def assert_stock_identity_unresolved(self):
        result = self.run_model()
        self.assertFalse(result["pairIdentityVerified"])
        self.assertEqual(result["vpnAttribution"], "UNRESOLVED")
        self.assertEqual(result["stop"], "INCOMPLETE")
        self.assertTrue(result["observations"]["1"]["clientEcho"])

    def test_stock_test_apk_swap_after_experiment_is_rejected(self):
        self.receipt["testSha256After"] = OTHER_TEST
        self.assert_stock_identity_unresolved()

    def test_stock_matching_unexpected_test_apk_is_rejected(self):
        self.receipt.update(testSha256Before=OTHER_TEST, testSha256After=OTHER_TEST)
        self.assert_stock_identity_unresolved()

    def test_stock_missing_expected_identity_is_rejected(self):
        self.identity = None
        self.assert_stock_identity_unresolved()

    def test_stock_missing_post_experiment_test_hash_is_rejected(self):
        self.receipt.pop("testSha256After")
        self.assert_stock_identity_unresolved()

    def test_stock_wrong_cert_and_local_fallback_are_rejected(self):
        with self.subTest("different signer"):
            self.identity["certificateSha256"] = OTHER_TEST
            self.assert_stock_identity_unresolved()
        with self.subTest("local input APK treated as signed output"):
            self.identity.update(certificateSha256=STOCK_CERT, testSha256=STOCK_FALLBACK)
            self.receipt.update(testSha256Before=STOCK_FALLBACK, testSha256After=STOCK_FALLBACK)
            self.assert_stock_identity_unresolved()

    def test_stock_expected_identity_cannot_use_unaccepted_source(self):
        self.identity["sourceTestSha256"] = OTHER_TEST
        self.assert_stock_identity_unresolved()

    def test_stock_changed_application_after_experiment_is_rejected(self):
        self.receipt["appSha256After"] = OTHER_TEST
        self.assert_stock_identity_unresolved()

    def test_journal_quantities_are_independent_from_diagnostic_metadata(self):
        entry = self.android[11]
        del entry["failure"]["operation"]
        del entry["phase"]
        result = self.run_model()
        self.assertEqual(result["journalCounts"], "COMPLETE")
        self.assertEqual(result["journalDetails"], "INCOMPLETE")
        self.assertEqual(result["journal"], "INCOMPLETE")

    def test_unknown_diagnostic_values_do_not_hide_quantitative_receipt(self):
        entry = self.android[11]
        entry["failure"].update(operation="NOT_AN_OPERATION", protocol="NONE", code="UNKNOWN")
        self.assertEqual(self.run_model()["journalDetails"], "INCOMPLETE")
        entry["failure"]["operation"] = "READ"
        result = self.run_model()
        self.assertEqual(result["journalDetails"], "COMPLETE")
        self.assertNotIn("errno", entry["failure"])

    def test_reversed_relay_pair_with_monotonic_export_is_rejected(self):
        first, outcome = self.android[-2:]
        first.update(ms=8304, captureIndex=1)
        outcome.update(ms=8303, captureIndex=0)
        self.android[-2:] = [outcome, first]
        result = self.run_model()
        self.assertEqual(result["vpnAttribution"], "UNRESOLVED")
        self.assertNotEqual(result["accounting"], "EVIDENCE_MATCH")

    def test_equal_export_time_preserves_queue_order_and_missing_index_is_incomplete(self):
        self.android[-2]["ms"] = self.android[-1]["ms"]
        self.assertEqual(self.run_model()["vpnAttribution"], "RELAY_CONFIRMED")
        del self.android[-2]["captureIndex"]
        self.assertEqual(self.run_model()["vpnAttribution"], "UNRESOLVED")

    def test_journal_does_not_ignore_an_extra_uncountable_row(self):
        extra = event("journal_entry", 8300, counts=1, phase="Stopping", failure={"category": "NOT_A_CATEGORY"})
        self.android[12]["details"] += 1
        self.android.insert(12, extra)
        self.assertEqual(self.run_model()["journalCounts"], "INCOMPLETE")

    def test_relay_header_has_to_precede_rows_even_at_equal_time(self):
        header = self.android.pop(13)
        header["ms"] = self.android[-1]["ms"]
        for row in self.android[-2:]:
            row["ms"] = header["ms"]
        self.android.append(header)
        self.assertEqual(self.run_model()["vpnAttribution"], "UNRESOLVED")


if __name__ == "__main__":
    unittest.main()
