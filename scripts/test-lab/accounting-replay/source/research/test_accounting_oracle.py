from dataclasses import replace
import unittest

from accounting_oracle import classify, EXACT, Exchange, ZERO


GOOD = Exchange(
    client_echo_exact=True, fixture_attempts=1, fixture_echo_exact=True, evidence_complete=True,
    direct_endpoint_match=False, relay_endpoint_match=True, relay_first_reads=1, relay_outcomes=1,
    relay_payload=EXACT, same_generation=True, raw_owner_match=True, publish_owner_match=True,
    raw_live=EXACT, raw_final=EXACT, published_live=EXACT, published_final=EXACT,
    window_isolated=True, io_completed=True, raw_sample_after_io=True, published_sample_after_io=True,
    raw_deadline_elapsed=False, publication_deadline_elapsed=False,
    live_sample_by_deadline=True, live_tun_pairs_advanced=True, raw_after_drain=EXACT, drain_verified=True,
    final_ownership_proven=True, final_window_isolated=True, io_completed_by_final=True,
)


class AccountingOracleTest(unittest.TestCase):
    def test_exact_published_deltas_for_the_proven_relay(self):
        self.assertEqual(classify(GOOD), "EVIDENCE_MATCH")

    def test_direct_echo_control_is_not_a_relay_pass(self):
        direct = replace(GOOD, direct_endpoint_match=True, relay_endpoint_match=False,
                         relay_first_reads=0, relay_outcomes=0, relay_payload=ZERO)
        self.assertEqual(classify(direct), "A_DIRECT")

    def test_echo_without_route_receipts_is_unresolved(self):
        self.assertEqual(classify(replace(GOOD, relay_endpoint_match=False)), "UNRESOLVED")

    def test_ambiguous_endpoint_or_duplicate_attempt_is_unresolved(self):
        for case in (replace(GOOD, direct_endpoint_match=True), replace(GOOD, fixture_attempts=2),
                     replace(GOOD, relay_outcomes=2)):
            self.assertEqual(classify(case), "UNRESOLVED")

    def test_wrong_bytes_do_not_count_even_with_the_expected_length(self):
        for case in (replace(GOOD, client_echo_exact=False), replace(GOOD, fixture_echo_exact=False)):
            self.assertEqual(classify(case), "UNRESOLVED")

    def test_stale_and_truncated_witnesses_are_unresolved(self):
        for case in (replace(GOOD, same_generation=False), replace(GOOD, evidence_complete=False)):
            self.assertEqual(classify(case), "UNRESOLVED")

    def test_wrong_owner_is_separate_from_accounting(self):
        self.assertEqual(classify(replace(GOOD, raw_owner_match=False, raw_live=ZERO)), "B_OWNER_MISMATCH")

    def test_raw_before_io_is_not_accounting_failure(self):
        case = replace(GOOD, raw_live=ZERO, raw_final=EXACT, raw_sample_after_io=False,
                       raw_deadline_elapsed=True)
        self.assertEqual(classify(case), "UNRESOLVED_LIVE_SAMPLE_AFTER_IO")

    def test_raw_intermediate_is_not_accounting_failure(self):
        self.assertEqual(classify(replace(GOOD, raw_live=ZERO, raw_final=EXACT)), "UNRESOLVED_RAW_INTERMEDIATE")

    def test_nonconforming_raw_after_io_and_deadline(self):
        case = replace(GOOD, raw_live=ZERO, raw_final=EXACT, raw_deadline_elapsed=True)
        self.assertEqual(classify(case), "C_RAW_ACCOUNTING")

    def test_published_intermediate_within_deadline_is_not_failure(self):
        case = replace(GOOD, published_live=ZERO, published_final=EXACT)
        self.assertEqual(classify(case), "UNRESOLVED_PUBLICATION_INTERMEDIATE")

    def test_publication_mismatch_after_proven_io_and_deadline(self):
        case = replace(GOOD, published_live=ZERO, published_final=EXACT, publication_deadline_elapsed=True)
        self.assertEqual(classify(case), "C_LIVE_PUBLICATION")

    def test_unproven_completion_is_unresolved(self):
        case = replace(GOOD, io_completed=False, raw_live=ZERO, raw_deadline_elapsed=True)
        self.assertEqual(classify(case), "UNRESOLVED_IO_COMPLETION")

    def test_unknown_publisher_is_unresolved(self):
        self.assertEqual(classify(replace(GOOD, publish_owner_match=None, published_live=ZERO)),
                         "UNRESOLVED_COUNTER_OWNERSHIP")

    def test_extra_traffic_invalidates_the_window(self):
        self.assertEqual(classify(replace(GOOD, window_isolated=False, raw_live=(5, 6))),
                         "UNRESOLVED_WINDOW_ISOLATION")

    def test_finalization_requires_drain_then_distinguishes_raw_and_published(self):
        self.assertEqual(classify(replace(GOOD, drain_verified=False, raw_final=ZERO)), "UNRESOLVED_FINAL_SAMPLE")
        self.assertEqual(classify(replace(GOOD, raw_final=ZERO)), "C_RAW_FINALIZATION")
        self.assertEqual(classify(replace(GOOD, published_final=ZERO)), "C_FINAL_PUBLICATION")

    def test_missing_publication_stays_unresolved_even_after_the_deadline(self):
        live = replace(GOOD, published_live=None, publication_deadline_elapsed=True)
        self.assertEqual(classify(live), "UNRESOLVED_LIVE_PUBLICATION_SAMPLE")
        self.assertEqual(classify(replace(GOOD, published_final=None)), "UNRESOLVED_FINAL_SAMPLE")

    def test_exact_bytes_without_tun_or_after_deadline_do_not_pass(self):
        for case in (replace(GOOD, live_tun_pairs_advanced=False), replace(GOOD, live_sample_by_deadline=False)):
            self.assertEqual(classify(case), "UNRESOLVED_LIVE_ACCEPTANCE")


if __name__ == "__main__":
    unittest.main()
