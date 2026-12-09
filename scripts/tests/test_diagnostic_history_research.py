import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from diagnostic_history_research import Coverage, Diagnostics, Profile, Resource, Result


A = Profile(1, "v4", "mode-a")
B = Profile(1, "v6", "mode-a")
SERVICE = Resource("service.test", "tcp", 443)


class DiagnosticHistoryTest(unittest.TestCase):
    def setUp(self):
        self.store = Diagnostics(ttl=10, retention=100, limit=4)
        self.store.select([A])

    def record(self, result, now, *, app="a", individual=False, resource=SERVICE, question="connect"):
        work = self.store.request(resource, question, app, 2, individual=individual)
        self.assertIs(self.store.dispatch(now=now), work)
        self.assertTrue(self.store.finish(work, result, "fixture", now=now))

    def test_coalescing_priority_and_cancelled_ticket(self):
        old = self.store.request(SERVICE, "connect", "a", 1)
        self.assertIs(old, self.store.request(SERVICE, "connect", "b", 3))
        self.assertEqual(self.store.priority(old), 3)
        self.store.request(SERVICE, "connect", "b", 0)
        self.assertEqual(self.store.priority(old), 1)
        self.assertFalse(self.store.cancel(old, "a"))
        self.assertEqual(self.store.priority(old), 0)
        self.assertTrue(self.store.cancel(old, "b"))
        replacement = self.store.request(SERVICE, "connect", "b", 0)
        self.assertFalse(self.store.finish(old, Result.FAILURE, "fixture", now=1))
        self.assertIs(self.store.dispatch(now=1), replacement)
        self.assertTrue(self.store.finish(replacement, Result.SUCCESS, "fixture", now=1))
        self.assertEqual(len(self.store.history), 1)

    def test_return_to_profile_requires_fresh_result_and_rejects_late_tokens(self):
        self.record(Result.SUCCESS, 1)
        pending = self.store.request(SERVICE, "connect", "a", 2)
        self.store.select([B])
        self.assertEqual(self.store.lookup(SERVICE, "connect", now=2), "unknown")
        self.record(Result.FAILURE, 2)
        self.store.select([A, A])
        self.assertFalse(self.store.finish(pending, Result.SUCCESS, "fixture", now=3))
        self.assertEqual(self.store.lookup(SERVICE, "connect", now=3), "historical-candidate")
        self.record(Result.SUCCESS, 3)
        self.assertEqual(self.store.lookup(SERVICE, "connect", now=3), "success")

    def test_unknown_conflicting_contexts_reject_requests(self):
        for candidates, status in (([], "unknown"), ([A, B], "conflict")):
            self.store.select(candidates)
            self.assertEqual(self.store.context_status, status)
            self.assertIsNone(self.store.request(SERVICE, "connect", "a", 2))

    def test_policy_and_individual_scope_do_not_infer_shared_or_peer_failure(self):
        self.assertIsNone(self.store.request(SERVICE, "connect", "a", 2, allowed=False))
        self.record(Result.LOCAL_POLICY, 1, individual=True)
        pending = self.store.request(SERVICE, "connect", "a", 3)
        self.assertIs(pending, self.store.request(SERVICE, "connect", "b", 2))
        self.assertIs(self.store.dispatch(now=1), pending)
        self.assertFalse(self.store.finish(pending, Result.LOCAL_POLICY, "fixture", now=1))
        self.assertIsNone(self.store.request(SERVICE, "connect", "a", 3, allowed=False))
        self.assertEqual(self.store.priority(pending), 2)
        self.record(Result.FAILURE, 2, individual=True)
        self.record(Result.SUCCESS, 2, app="b", individual=True)
        self.assertEqual(self.store.lookup(SERVICE, "connect", now=2, app="a"), "failure")
        self.assertEqual(self.store.lookup(SERVICE, "connect", now=2, app="b"), "success")
        self.assertEqual(self.store.lookup(SERVICE, "connect", now=2), "unknown")
        self.assertEqual({(row.app, row.result) for row in self.store.history},
                         {("a", Result.FAILURE), ("b", Result.SUCCESS)})

    def test_interest_lifetime_is_independent_of_other_consumers(self):
        first = self.store.subscribe(SERVICE, "connect", "a", 8)
        peer = self.store.subscribe(SERVICE, "connect", "b", 4)
        self.assertIs(first.work, peer.work)
        self.assertFalse(self.store.release(first))
        self.assertEqual(self.store.priority(peer.work), 4)
        replacement = self.store.subscribe(SERVICE, "connect", "a", 7)
        self.assertIs(replacement.work, peer.work)
        self.assertFalse(self.store.reprioritize(first, 100))
        self.assertFalse(self.store.release(first))
        self.assertEqual(self.store.priority(peer.work), 7)
        self.assertTrue(self.store.reprioritize(peer, 9))
        self.assertEqual(self.store.priority(peer.work), 9)
        self.assertTrue(self.store.reprioritize(peer, 1))
        self.assertEqual(self.store.priority(peer.work), 7)
        self.assertFalse(self.store.release(peer))
        self.assertIs(self.store.dispatch(now=1), replacement.work)
        self.assertTrue(self.store.finish(replacement.work, Result.SUCCESS, "fixture", now=1))
        self.assertFalse(self.store.reprioritize(replacement, 100))
        self.assertEqual(self.store.lookup(SERVICE, "connect", now=1), "success")

    def test_app_version_withdraws_only_its_interest_and_stales_individual_work(self):
        self.record(Result.FAILURE, 1, individual=True)
        self.record(Result.SUCCESS, 1, app="b", individual=True)
        shared = self.store.subscribe(SERVICE, "connect", "a", 8)
        peer = self.store.subscribe(SERVICE, "connect", "b", 4)
        previous = self.store.request(SERVICE, "connect", "a", 8, individual=True)
        self.store.set_app_version("a", 2)
        self.assertFalse(self.store.reprioritize(shared, 100))
        self.assertEqual(self.store.priority(peer.work), 4)
        self.assertFalse(self.store.finish(previous, Result.SUCCESS, "fixture", now=2))
        self.assertIs(self.store.dispatch(now=2), peer.work)
        self.assertTrue(self.store.finish(peer.work, Result.SUCCESS, "fixture", now=2))
        self.assertEqual(self.store.lookup(SERVICE, "connect", now=2), "success")
        self.assertEqual(self.store.lookup(SERVICE, "connect", now=2, app="a"), "unknown")
        self.assertEqual(self.store.lookup(SERVICE, "connect", now=2, app="b"), "success")
        self.record(Result.SUCCESS, 3, individual=True)
        self.store.set_app_version("a", 1)
        self.assertEqual(self.store.lookup(SERVICE, "connect", now=3, app="a"), "historical-candidate")
        self.assertEqual(self.store.lookup(SERVICE, "connect", now=3), "success")
        fresh = self.store.request(SERVICE, "connect", "a", 7, individual=True)
        self.assertEqual(fresh.app_version, 1)
        self.assertFalse(self.store.finish(previous, Result.SUCCESS, "fixture", now=4))
        self.assertIs(self.store.dispatch(now=4), fresh)
        self.assertTrue(self.store.finish(fresh, Result.SUCCESS, "fixture", now=4))

    def test_resource_revision_stales_only_that_resource_and_preserves_history(self):
        other = Resource("other.test", "tcp", 443)
        self.record(Result.SUCCESS, 1, resource=other)
        self.record(Result.SUCCESS, 2)
        self.record(Result.FAILURE, 2, individual=True)
        old = self.store.request(SERVICE, "connect", "a", 2)
        self.store.set_resource_revision(SERVICE, 2)
        self.assertFalse(self.store.finish(old, Result.SUCCESS, "fixture", now=3))
        self.assertEqual(self.store.lookup(SERVICE, "connect", now=3), "unknown")
        self.assertEqual(self.store.lookup(SERVICE, "connect", now=3, app="a"), "unknown")
        self.assertEqual(self.store.lookup(other, "connect", now=3), "success")
        self.record(Result.FAILURE, 4)
        self.store.set_resource_revision(SERVICE, 1)
        self.assertEqual(self.store.lookup(SERVICE, "connect", now=4), "historical-candidate")
        self.assertEqual(self.store.lookup(SERVICE, "connect", now=4, app="a"), "historical-candidate")
        self.assertEqual({row.resource_revision for row in self.store.history if row.resource == SERVICE}, {1, 2})

    def test_partial_reuse_respects_property_ttl_and_scope(self):
        self.store = Diagnostics(ttl={"connect": 3, "handshake": 10}, retention=100, limit=8)
        self.store.select([A])
        questions = ("connect", "handshake")
        self.record(Result.SUCCESS, 1)
        self.record(Result.SUCCESS, 1, question="handshake")
        self.record(Result.FAILURE, 1, individual=True)
        self.record(Result.FAILURE, 2, question="handshake")
        self.assertEqual(self.store.reusable(SERVICE, questions, now=2), {"connect": Result.SUCCESS})
        self.assertEqual(self.store.reusable(SERVICE, questions, now=2, app="a"), {"connect": Result.FAILURE})
        self.assertEqual(self.store.reusable(SERVICE, questions, now=2, app="b"), {})
        self.assertEqual(self.store.reusable(SERVICE, questions, now=4), {})
        self.assertEqual(self.store.lookup(SERVICE, "connect", now=4), "historical-candidate")
        self.assertEqual(self.store.reusable(SERVICE, questions, now=11), {"handshake": Result.FAILURE})
        self.store.select([B])
        self.assertEqual(self.store.reusable(SERVICE, questions, now=11), {})

    def test_individual_history_round_trip_and_current_confirmations_are_independent(self):
        self.store.set_app_version("a", 2)
        self.record(Result.FAILURE, 1, individual=True)
        self.record(Result.SUCCESS, 2, individual=True)
        with TemporaryDirectory() as directory:
            path = Path(directory, "history.json")
            self.store.save(path, now=2)
            restored = Diagnostics(ttl=10, retention=100, limit=4)
            restored.select([B])
            restored.set_app_version("a", 2)
            self.assertTrue(restored.restore(path, now=2))
            self.assertEqual(restored.lookup(SERVICE, "connect", now=2, app="a"), "unknown")
            restored.select([A])
            self.assertEqual(restored.lookup(SERVICE, "connect", now=2, app="a"), "historical-candidate")
            self.assertEqual(restored.reusable(SERVICE, ["connect"], now=2, app="a"), {})
            live = restored.request(SERVICE, "connect", "a", 2, individual=True)
            self.assertIs(restored.dispatch(now=3), live)
            self.assertTrue(restored.finish(live, Result.SUCCESS, "fixture", now=3))
            self.assertTrue(restored.restore(path, now=3))
            self.assertEqual(restored.lookup(SERVICE, "connect", now=3, app="a"), "success")
            self.assertEqual({row.result for row in restored.history}, {Result.SUCCESS, Result.FAILURE})
            positive = next(row for row in restored.history if row.result == Result.SUCCESS)
            self.assertEqual((positive.observed_at, positive.count), (3, 2))
            expired = restored.lookup(SERVICE, "connect", now=103, app="a")
            self.assertEqual(expired, "unknown")

    def test_legacy_history_restores_as_unversioned_shared_candidate(self):
        self.record(Result.FAILURE, 1)
        with TemporaryDirectory() as directory:
            path = Path(directory, "history.json")
            self.store.save(path, now=1)
            document = json.loads(path.read_bytes())
            document["schema"] = 1
            for key in ("resource_revision", "app", "app_version"):
                del document["history"][0][key]
            path.write_text(json.dumps(document), encoding="utf8")
            restored = Diagnostics(ttl=10, retention=100, limit=4)
            restored.select([A])
            self.assertTrue(restored.restore(path, now=2))
            self.assertEqual(restored.lookup(SERVICE, "connect", now=2), "historical-candidate")
            self.assertEqual(restored.lookup(SERVICE, "connect", now=2, app="a"), "unknown")
            self.assertEqual(restored.reusable(SERVICE, ["connect"], now=2), {})
            restored.save(path, now=2)
            self.assertTrue(restored.restore(path, now=2))
            self.assertEqual(restored.history[0].resource_revision, 0)

    def test_distinct_authorities_remain_separate_and_evidence_conflicts_expire(self):
        self.record(Result.FAILURE, 2)
        self.record(Result.SUCCESS, 3)
        self.assertEqual(self.store.lookup(SERVICE, "connect", now=3), "conflict")
        with self.assertRaises(ValueError):
            self.store.lookup(SERVICE, "connect", now=2)
        self.assertEqual(len(self.store.history), 2)
        self.assertEqual(self.store.lookup(Resource("other.test", "tcp", 443), "connect", now=3), "unknown")
        self.assertEqual(self.store.lookup(SERVICE, "connect", now=12), "success")
        self.assertEqual(self.store.lookup(SERVICE, "connect", now=13), "historical-candidate")
        self.assertEqual(self.store.lookup(SERVICE, "connect", now=103), "unknown")

    def test_restart_aggregation_eviction_and_corruption(self):
        self.record(Result.FAILURE, 1)
        self.record(Result.FAILURE, 2, app="b")
        self.record(Result.INVALID, 3)
        self.record(Result.INCONCLUSIVE, 4)
        for port in range(4):
            self.record(Result.INCONCLUSIVE, 5, resource=Resource("other.test", "tcp", port + 1))
        self.assertEqual(len(self.store.history), 4)
        retained = next(row for row in self.store.history if row.result == Result.FAILURE)
        self.assertEqual(retained.count, 2)
        with TemporaryDirectory() as directory:
            path = Path(directory, "history.json")
            self.store.save(path, now=6)
            recovered = Diagnostics(ttl=10, retention=100, limit=4)
            self.assertTrue(recovered.restore(path, now=7))
            recovered.select([A])
            self.assertEqual(recovered.lookup(SERVICE, "connect", now=7), "historical-candidate")
            document = json.loads(path.read_bytes())
            document["history"][0]["count"] = True
            path.write_text(json.dumps(document), encoding="utf8")
            self.assertFalse(recovered.restore(path, now=7))
            self.assertEqual(recovered.history, self.store.history)


class ObservationCoverageTest(unittest.TestCase):
    def test_only_clean_credible_sealed_coverage_supports_absence(self):
        coverage = Coverage(10)
        coverage.offered(True)
        coverage.consumed_event(credible=True, fault=False)
        self.assertEqual(coverage.seal(1), (True, "no-fault-in-window"))

    def test_drop_missing_stop_untrusted_and_saturation_never_support_absence(self):
        for scenario in ("drop", "missing", "stop", "failure", "untrusted", "saturated", "undrained"):
            with self.subTest(scenario=scenario):
                coverage = Coverage(1)
                coverage.offered(True)
                if scenario not in {"undrained", "failure"}:
                    coverage.consumed_event(credible=scenario != "untrusted", fault=False)
                if scenario == "drop":
                    coverage.offered(False)
                if scenario in {"stop", "failure"}:
                    coverage.stopped()
                    self.assertEqual(coverage.discarded, int(scenario == "failure"))
                    coverage.offered(True)
                    self.assertEqual(coverage.dropped, 1)
                if scenario == "saturated":
                    coverage.offered(True)
                self.assertEqual(coverage.seal(2 if scenario == "missing" else 1), (False, "unknown"))

    def test_incomplete_coverage_can_contain_a_credible_fault(self):
        coverage = Coverage(10)
        coverage.offered(True)
        coverage.consumed_event(credible=True, fault=True)
        coverage.offered(False)
        self.assertEqual(coverage.seal(2), (False, "observed-fault"))
