from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

from diagnostic_history_research import Diagnostics, Profile, Resource, Result
from diagnostic_statistics_research import (Aggregate, Delta, Event, MAX_COUNTER, METRICS,
                                            ObservationWindow, Quality, SealedWindow, Series, Statistics, period_bounds)


A = Profile(1, "v4", "mode-a")
B = Profile(1, "v6", "mode-b")
SERVICE = Resource("stats.test", "tcp", 443)
OTHER = Resource("other.test", "tcp", 443)


def event(generation, sequence, ordinal, delta, *, identity=None, producer=None, **options):
    return Event(generation, sequence, ordinal, delta, (sequence, ordinal if identity is None else identity),
                 producer or METRICS[delta.series.metric].owner, **options)


def window(sequence, hour, deltas, *, generation=1):
    link = ObservationWindow(generation=generation, sequence=sequence, hour=hour, capacity=8)
    for index, delta in enumerate(deltas, 1):
        if not link.offer(event(generation, sequence, index, delta)):
            raise AssertionError("fixture event dropped")
    link.end_input(len(deltas))
    while link.consume():
        pass
    return link.seal()


class CoordinatorBudgetTest(unittest.TestCase):
    def setUp(self):
        self.model = Diagnostics(ttl=10, retention=80, limit=4, pending_limit=2, active_limit=1,
                                 interests_limit=3, interests_per_work=2, wait_limit=5)
        self.model.select([A])

    def admit(self, resource, app, priority=1, now=0):
        return self.model.admit(resource, "connect", app, priority, now=now)

    def test_saturation_join_and_declared_interest_limits(self):
        first = self.admit(SERVICE, "a")
        self.assertEqual(first.status, "new")
        self.assertEqual(self.admit(OTHER, "a").status, "new")
        for port in range(1, 101):
            self.assertEqual(self.admit(Resource("other.test", "tcp", port), "a").status, "pending-budget")
        joined = self.admit(SERVICE, "b", 9)
        self.assertEqual(joined.status, "joined")
        self.assertEqual(self.admit(SERVICE, "a", 3).status, "existing")
        self.assertEqual(self.admit(SERVICE, "c").status, "interest-budget")
        self.assertEqual(self.admit(OTHER, "c").status, "interest-budget")
        self.assertFalse(self.model.release(joined.interest))
        self.assertEqual(self.model.priority(first.interest.work), 3)
        self.assertEqual(self.admit(OTHER, "c").status, "joined")
        self.assertEqual(self.model.usage(), (2, 0, 3))
        self.assertEqual(self.model.admit(SERVICE, "connect", "a", 1, now=0, allowed=False).status, "policy")

    def test_slot_release_timeout_fifo_and_stale_completion(self):
        first = self.admit(SERVICE, "a").interest
        low = self.admit(OTHER, "b").interest
        self.assertIs(self.model.dispatch(now=0), first.work)
        self.assertIsNone(self.model.dispatch(now=1))
        self.assertFalse(self.model.finish(low.work, Result.SUCCESS, "fixture", now=1))
        self.assertTrue(self.model.release(first))
        self.assertFalse(self.model.release(first))
        newer = self.admit(SERVICE, "a", priority=11, now=1).interest
        self.assertIs(self.model.dispatch(now=2), newer.work)
        self.assertEqual(self.model.expire_pending(now=5), (low.work,))
        self.assertEqual(self.model.expire_pending(now=5), ())
        self.assertFalse(self.model.finish(low.work, Result.SUCCESS, "fixture", now=5))
        self.assertEqual(self.model.usage()[0], 0)
        self.assertFalse(self.model.finish(first.work, Result.SUCCESS, "fixture", now=5))
        self.model.set_resource_revision(SERVICE, 2)
        self.assertEqual(self.model.usage()[1], 0)
        self.assertFalse(self.model.finish(newer.work, Result.SUCCESS, "fixture", now=5))

    def test_only_dispatched_work_can_publish_and_finish_once(self):
        work = self.admit(SERVICE, "a").interest.work
        self.assertFalse(self.model.finish(work, Result.SUCCESS, "fixture", now=0))
        self.assertEqual(self.model.lookup(SERVICE, "connect", now=0), "unknown")
        self.assertFalse(hasattr(self.model, "current"))
        self.assertIsInstance(self.model.history, tuple)
        self.assertEqual(self.model.usage(), (1, 0, 1))
        self.assertIs(self.model.dispatch(now=0), work)
        self.assertIsNone(self.model.dispatch(now=0))
        self.assertTrue(self.model.finish(work, Result.SUCCESS, "fixture", now=0))
        self.assertFalse(self.model.finish(work, Result.FAILURE, "fixture", now=0))
        self.assertEqual(self.model.usage(), (0, 0, 0))
        self.assertEqual(self.model.lookup(SERVICE, "connect", now=0), "success")

    def test_generation_and_version_release_individual_budgets(self):
        self.model.admit(SERVICE, "connect", "a", 5, now=0, individual=True)
        self.assertIsNotNone(self.model.dispatch(now=0))
        self.model.set_app_version("a", 2)
        self.assertEqual(self.model.usage(), (0, 0, 0))
        work = self.admit(SERVICE, "a").interest.work
        self.model.select([B])
        self.assertFalse(self.model.finish(work, Result.FAILURE, "fixture", now=0))
        self.assertEqual(self.model.usage(), (0, 0, 0))


class ObservationHandoffTest(unittest.TestCase):
    def setUp(self):
        self.delta = Delta(Series("transport-success", SERVICE, A, property="connect"), 1, 1)
        self.link = ObservationWindow(generation=2, sequence=1, hour=10, capacity=2, extent_limit=3)

    def event(self, ordinal, **options):
        return event(2, 1, ordinal, self.delta, **options)

    def test_drain_requires_independent_boundary_and_rejects_old_generation(self):
        self.assertFalse(self.link.offer(event(1, 1, 1, self.delta)))
        self.assertTrue(self.link.offer(self.event(2)))
        self.assertTrue(self.link.offer(self.event(1)))
        with self.assertRaises(ValueError):
            self.link.seal()
        self.link.end_input(2)
        with self.assertRaises(ValueError):
            self.link.seal()
        self.assertFalse(self.link.offer(self.event(3)))
        self.assertTrue(self.link.consume())
        self.assertTrue(self.link.consume())
        sealed = self.link.seal()
        self.assertTrue(sealed.complete)
        self.assertEqual((sealed.conclusion, len(sealed.deltas)), ("no-fault-in-window", 2))

    def test_duplicate_and_gap_cannot_fill_the_expected_extent(self):
        self.assertTrue(self.link.offer(self.event(2)))
        self.assertTrue(self.link.offer(self.event(2)))
        self.link.end_input(2)
        while self.link.consume():
            pass
        result = self.link.seal()
        self.assertEqual((result.complete, result.conclusion, len(result.deltas)), (False, "unknown", 1))

    def test_fault_survives_loss_and_consumer_failure(self):
        self.link.offer(self.event(1, fault=True))
        self.link.offer(self.event(2))
        self.assertFalse(self.link.offer(self.event(3)))
        self.link.consume()
        self.link.stop()
        self.link.end_input(3)
        result = self.link.seal()
        self.assertEqual((result.complete, result.conclusion, len(result.deltas)), (False, "observed-fault", 1))

    def test_conflicting_replay_and_saturation_yield_no_credible_absence(self):
        for fault in (True, False, True, False):
            self.link.offer(self.event(1, fault=fault))
            self.link.consume()
        self.link.end_input(1)
        sealed = self.link.seal()
        self.assertEqual((sealed.complete, sealed.conclusion, sealed.deltas), (False, "unknown", ()))


class StatisticsTest(unittest.TestCase):
    def test_shared_once_individual_scoped_and_local_policy_separate(self):
        stats = Statistics(limit=24)
        rows = [Delta(Series("shared-completion", SERVICE, A), 1),
                Delta(Series("app-compatibility", SERVICE, A, "a", "connect"), 1, 1),
                Delta(Series("app-compatibility", SERVICE, A, "b", "connect"), 0, 1),
                Delta(Series("local-block", SERVICE, B, "b"), 1)]
        self.assertTrue(stats.ingest(window(1, 23, rows)))
        self.assertFalse(stats.ingest(window(1, 23, rows)))
        self.assertEqual(stats.query("shared-completion", 23, 24), Aggregate(1, None, "complete"))
        self.assertEqual(stats.query("shared-completion", 23, 24, app="a"), Aggregate(None, None, "unknown"))
        self.assertEqual(stats.query("app-compatibility", 23, 24), Aggregate(1, 2, "complete"))
        self.assertEqual(stats.query("app-compatibility", 23, 24, app="b", profile=A, resource=SERVICE),
                         Aggregate(0, 1, "complete"))
        self.assertEqual(stats.query("local-block", 23, 24, profile=B), Aggregate(1, None, "complete"))
        self.assertEqual(stats.query("network-failure", 23, 24), Aggregate(None, None, "unknown"))
        with self.assertRaises(ValueError):
            Series("resource-access", SERVICE, A, "a")
        self.assertEqual(stats.query("local-block", 24, 25), Aggregate(None, None, "unknown"))

    def test_partial_reuse_records_actual_eligible_properties(self):
        model = Diagnostics(ttl={"connect": 4, "handshake": 2}, retention=10, limit=8)
        model.select([A])
        questions = ["connect", "handshake"]
        for name in questions:
            work = model.request(SERVICE, name, "a", 1)
            self.assertIs(model.dispatch(now=1), work)
            self.assertTrue(model.finish(work, Result.SUCCESS, "fixture", now=1))
        stats = Statistics(limit=10)
        for index, now in enumerate((2, 3), 1):
            subset = model.reusable(SERVICE, questions, now=now)
            metric = Series("reuse-properties", SERVICE, A, "a")
            stats.ingest(window(index, index, [Delta(metric, len(subset), 2)]))
        self.assertEqual(stats.query("reuse-properties", 1, 3), Aggregate(3, 4, "complete"))
        self.assertEqual(stats.query("reuse-properties", 2, 3), Aggregate(1, 2, "complete"))

    def test_saturation_and_window_loss_do_not_certify_a_zero(self):
        stats = Statistics(limit=10, counter_limit=3)
        delta = Delta(Series("local-block"), 3)
        stats.ingest(window(1, 1, [delta, delta]))
        self.assertEqual(stats.query("local-block", 1, 2), Aggregate(3, None, "partial"))
        link = ObservationWindow(generation=1, sequence=2, hour=2, capacity=1)
        link.offer(event(1, 2, 1, Delta(Series("network-failure"), 0)))
        self.assertFalse(link.offer(event(1, 2, 2, delta)))
        link.end_input(2)
        link.consume()
        stats.ingest(link.seal())
        self.assertEqual(stats.query("network-failure", 2, 3), Aggregate(0, None, "partial"))
        self.assertEqual(stats.query("local-block", 2, 3), Aggregate(None, None, "partial"))

    def test_coarsening_intervals_eviction_and_clock_regression(self):
        stats = Statistics(limit=6)
        delta = Delta(Series("local-block"), 1)
        for seq, hour in enumerate((0, 1, 73, 150, 240), 1):
            stats.ingest(window(seq, hour, [delta]))
        self.assertEqual(stats.query("local-block", 0, 264), Aggregate(3, None, "partial"))
        self.assertEqual(stats.query("local-block", 72, 96), Aggregate(1, None, "complete"))
        self.assertEqual(stats.query("local-block", 73, 74), Aggregate(None, None, "partial"))
        self.assertFalse(stats.ingest(window(6, 100, [delta])))
        self.assertFalse(stats.ingest(window(6, 250, [delta])))
        self.assertTrue(stats.ingest(window(7, 250, [delta])))
        self.assertEqual(stats.query("local-block", 250, 251), Aggregate(1, None, "complete"))

    def test_calendar_periods_use_same_disjoint_buckets(self):
        stats = Statistics(limit=12)
        delta = Delta(Series("local-block"), 1)
        for seq, hour in enumerate((96, 97, 216), 1):
            stats.ingest(window(seq, hour, [delta]))
        self.assertEqual(period_bounds("hour", 216), (216, 217))
        self.assertEqual(period_bounds("day", 216), (216, 240))
        self.assertEqual(period_bounds("week", 216), (96, 264))
        self.assertEqual(period_bounds("month", 216), (0, 744))
        self.assertEqual(period_bounds("all", 216), (0, 217))
        for period in ("week", "month", "all"):
            self.assertEqual(stats.query("local-block", *period_bounds(period, 216)), Aggregate(3, None, "complete"))

    def test_stale_window_is_fenced_before_next_generation_has_completed(self):
        stats = Statistics(limit=8)
        old = window(1, 1, [Delta(Series("local-block", SERVICE, A), 1)])
        new = window(2, 2, [Delta(Series("local-block", SERVICE, B), 2)], generation=2)
        stats.advance_generation(2)
        self.assertFalse(stats.ingest(old))
        self.assertTrue(stats.ingest(new))
        self.assertEqual(stats.query("local-block", 2, 3, profile=A), Aggregate(None, None, "partial"))
        self.assertEqual(stats.query("local-block", 2, 3, profile=B), Aggregate(2, None, "partial"))
        with TemporaryDirectory() as directory:
            path = Path(directory, "statistics.json")
            stats.save(path)
            restored = Statistics(limit=8)
            self.assertTrue(restored.restore(path))
            self.assertFalse(restored.ingest(window(3, 3, [Delta(Series("local-block"), 1)])))

    def test_restore_refuses_a_day_bucket_that_overlaps_current_resolution(self):
        stats = Statistics(limit=10)
        delta = Delta(Series("local-block"), 1)
        stats.ingest(window(1, 0, [delta]))
        stats.ingest(window(2, 90, [delta]))
        with TemporaryDirectory() as directory:
            path = Path(directory, "statistics.json")
            stats.save(path)
            restored = Statistics(limit=10)
            self.assertTrue(restored.restore(path))
            self.assertTrue(restored.ingest(window(3, 90, [delta])))
            self.assertEqual(restored.query("local-block", 0, 91), Aggregate(3, None, "complete"))
            document = json.loads(path.read_bytes())
            document["hour"] = 23
            document["buckets"].pop()
            path.write_text(json.dumps(document), encoding="utf8")
            self.assertFalse(Statistics(limit=10).restore(path))

    def test_clear_fences_pending_windows_and_marks_calendar_boundaries_after_restore(self):
        stats = Statistics(limit=20)
        local = Series("local-block")
        self.assertTrue(stats.ingest(window(1, 10, [Delta(local, 3)])))
        pending = window(2, 10, [Delta(local, 9)])
        stats.clear(hour=10, through_sequence=2)
        self.assertFalse(stats.ingest(pending))
        self.assertTrue(stats.ingest(window(3, 10, [Delta(local, 1)])))
        for period in ("hour", "day", "week", "month", "all"):
            aggregate = stats.query("local-block", *period_bounds(period, 10))
            self.assertEqual(aggregate, Aggregate(1, None, "partial"))
            self.assertEqual(aggregate.to_wire()["calendarCoverage"], "partial")
            self.assertEqual(aggregate.to_wire()["availableFromUtcHour"], 11)
            self.assertIn("history-boundary", aggregate.coverage.reasons)
        self.assertTrue(stats.ingest(window(4, 11, [Delta(local, 0)])))
        known = stats.query("local-block", 11, 12)
        self.assertEqual(known, Aggregate(0, None, "complete"))
        self.assertEqual(known.to_wire()["calendarCoverage"], "unproven")
        self.assertEqual(stats.query("local-block", 12, 13).to_wire()["calendarCoverage"], "unknown")
        with TemporaryDirectory() as directory:
            path = Path(directory, "stats.json")
            stats.save(path)
            recovered = Statistics(limit=20)
            self.assertTrue(recovered.restore(path))
            self.assertFalse(recovered.ingest(pending))
            self.assertEqual(recovered.query("local-block", 10, 11).to_wire(),
                             stats.query("local-block", 10, 11).to_wire())

    def test_same_transport_operation_has_one_authority_and_identity(self):
        direct = Delta(Series("transport-success", SERVICE, A, property="connect"), 1, 1)
        attributed = Delta(Series("transport-success", SERVICE, A, "a", "connect"), 1, 1)
        link = ObservationWindow(generation=1, sequence=1, hour=10, capacity=4)
        link.offer(event(1, 1, 1, attributed, identity=42))
        self.assertFalse(link.offer(event(1, 1, 2, direct, identity=42, producer="mirror")))
        link.offer(event(1, 1, 3, attributed, identity=42))
        link.end_input(3)
        while link.consume():
            pass
        stats = Statistics(limit=20)
        sealed = link.seal()
        self.assertTrue(stats.ingest(sealed))
        for filters in ({}, {"app": "a"}):
            result = stats.query("transport-success", 10, 11, **filters)
            self.assertEqual(result, Aggregate(1, 1, "partial"))
            self.assertEqual((result.coverage.expected, result.coverage.observed), (3, 1))
        self.assertIn("duplicate", sealed.quality.reasons)
        self.assertIn("invalid-evidence", sealed.quality.reasons)
        with TemporaryDirectory() as directory:
            path = Path(directory, "stats.json")
            stats.save(path)
            recovered = Statistics(limit=20)
            self.assertTrue(recovered.restore(path))
            self.assertFalse(recovered.ingest(sealed))
        conflicting = ObservationWindow(generation=1, sequence=2, hour=11, capacity=2)
        self.assertFalse(conflicting.offer(Event(1, 2, 1, direct, (1, 42), "transport")))
        conflicting.offer(event(1, 2, 1, direct, identity=42))
        conflicting.offer(event(1, 2, 2, attributed, identity=42))
        conflicting.end_input(2)
        while conflicting.consume():
            pass
        self.assertTrue(stats.ingest(conflicting.seal()))
        self.assertEqual(stats.query("transport-success", 11, 12), Aggregate(None, None, "partial"))
        self.assertFalse(conflicting.offer(event(1, 2, 3, direct)))

    def test_distinct_compatible_denominators_are_not_merged(self):
        stats = Statistics(limit=12)
        connect = Series("transport-success", SERVICE, A, property="connect")
        handshake = Series("transport-success", SERVICE, A, property="handshake")
        stats.ingest(window(1, 10, [Delta(connect, 1, 2), Delta(handshake, 2, 2)]))
        mixed = stats.query("transport-success", 10, 11)
        self.assertEqual(mixed, Aggregate(None, None, "partial"))
        self.assertIn("mixed-properties", mixed.coverage.reasons)
        self.assertEqual(stats.query("transport-success", 10, 11, property="connect").fraction.numerator, 1)
        self.assertEqual(stats.query("transport-success", 10, 11, property="connect").fraction.denominator, 2)
        link = ObservationWindow(generation=1, sequence=2, hour=11, capacity=1)
        with self.assertRaisesRegex(ValueError, "diagnostic property"):
            link.offer(event(1, 2, 1, Delta(Series("transport-success"), 1, 1)))

    def test_query_is_exact_beyond_primary_counter_and_carries_quality_through_restore(self):
        stats = Statistics(limit=12)
        delta = Delta(Series("local-block"), MAX_COUNTER)
        for seq, hour in enumerate((10, 11), 1):
            stats.ingest(window(seq, hour, [delta]))
        exact = stats.query("local-block", 10, 12)
        self.assertEqual(exact.value, 18014398509481982)
        self.assertEqual(exact.to_wire()["value"], "18014398509481982")
        self.assertEqual(exact.to_wire()["expected"], "2")
        link = ObservationWindow(generation=1, sequence=3, hour=12, capacity=1)
        fault = Delta(Series("network-failure"), 1)
        link.offer(event(1, 3, 1, fault, fault=True))
        self.assertFalse(link.offer(event(1, 3, 2, fault)))
        link.end_input(2)
        link.consume()
        self.assertTrue(stats.ingest(link.seal()))
        with TemporaryDirectory() as directory:
            path = Path(directory, "stats.json")
            stats.save(path)
            recovered = Statistics(limit=12)
            self.assertTrue(recovered.restore(path))
            failure = recovered.query("network-failure", 12, 13)
            self.assertEqual(failure, Aggregate(1, None, "partial"))
            self.assertEqual(failure.to_wire()["faultObserved"], True)
            self.assertEqual(failure.to_wire()["coverageScope"], "window")
            self.assertEqual((failure.coverage.expected, failure.coverage.observed), (2, 1))
            self.assertIn("queue-loss", failure.coverage.reasons)

    def test_schema_two_rejects_propertyless_known_ratio(self):
        stats = Statistics(limit=10)
        metric = Series("transport-success", SERVICE, A, property="connect")
        stats.ingest(window(1, 0, [Delta(metric, 1, 1)]))
        with TemporaryDirectory() as directory:
            path = Path(directory, "stats.json")
            stats.save(path)
            source = json.loads(path.read_bytes())
            key = source["buckets"][0][3][0][0]
            del key["property"]
            path.write_text(json.dumps(source), encoding="utf8")
            recovered = Statistics(limit=10)
            self.assertFalse(recovered.restore(path))
            self.assertIsNone(recovered.query("transport-success", 0, 1).fraction)

    def test_direct_window_incomplete_quality_survives_merging_and_restore(self):
        stats = Statistics(limit=10)
        metric = Series("local-block")
        stats.ingest(window(1, 10, [Delta(metric, 1)]))
        direct = SealedWindow(1, 2, 10, Quality(2, 0, False), ())
        self.assertFalse(direct.complete)
        stats.ingest(direct)
        result = stats.query("local-block", 10, 11).to_wire()
        self.assertEqual((result["value"], result["expected"], result["observed"], result["quality"]),
                         ("1", "3", "1", "partial"))
        self.assertIn("ordinal-gap", result["reasons"])
        with TemporaryDirectory() as directory:
            path = Path(directory, "stats.json")
            stats.save(path)
            restored = Statistics(limit=10)
            self.assertTrue(restored.restore(path))
            self.assertEqual(restored.query("local-block", 10, 11).to_wire(), result)
            stored = json.loads(path.read_bytes())
            stored["buckets"][0][2][3] = []
            path.write_text(json.dumps(stored), encoding="utf8")
            self.assertFalse(Statistics(limit=10).restore(path))

    def test_invalid_direct_and_tampered_windows_cannot_advance_checkpoint(self):
        stats = Statistics(limit=10)
        basis = Series("transport-success", property="connect")
        delta = Delta(basis, 1, 1)
        with self.assertRaisesRegex(ValueError, "invalid sealed window"):
            SealedWindow(1, 1, 10, Quality(2, 1, False), ())
        with self.assertRaisesRegex(ValueError, "invalid observation quality"):
            SealedWindow(1, 1, 10, Quality(1, 0, True), ())
        with self.assertRaisesRegex(ValueError, "sealed observation window"):
            stats.ingest(object())
        supplied = SealedWindow(1, 1, 10, Quality(1, 1, False), (delta,))
        object.__setattr__(delta, "series", Series("transport-success"))
        with self.assertRaisesRegex(ValueError, "diagnostic property"):
            stats.ingest(supplied)
        self.assertTrue(stats.ingest(window(1, 10, [Delta(basis, 0, 1)])))
        self.assertEqual(stats.query("transport-success", 10, 11, property="connect").value, 0)

    def test_legacy_snapshot_marks_unknown_coverage(self):
        stats = Statistics(limit=6)
        with TemporaryDirectory() as directory:
            path = Path(directory, "stats.json")
            source = {"schema": 1, "generation": 1, "sequence": 1, "hour": 2, "discardBefore": 0,
                      "buckets": [[2, 1, False, [[{"metric": "transport-success", "app": "a",
                                                   "profile": None, "resource": None}, 1, 1]]]]}
            path.write_text(json.dumps(source), encoding="utf8")
            self.assertTrue(stats.restore(path))
            aggregate = stats.query("transport-success", 2, 3)
            self.assertEqual(aggregate, Aggregate(1, 1, "partial"))
            self.assertIsNone(aggregate.coverage.expected)
            self.assertIsNone(aggregate.fraction)

    def test_restart_validation_and_separate_clear(self):
        stats = Statistics(limit=10)
        delta = Delta(Series("local-block", SERVICE), 1)
        original = window(1, 1, [delta])
        self.assertTrue(stats.ingest(original))
        history = Diagnostics(ttl=10, retention=20, limit=4)
        history.select([A])
        work = history.request(SERVICE, "connect", "a", 1)
        self.assertIs(history.dispatch(now=1), work)
        self.assertTrue(history.finish(work, Result.SUCCESS, "fixture", now=1))
        incident_journal = ["test-incident"]
        with TemporaryDirectory() as directory:
            path = Path(directory, "statistics.json")
            stats.save(path)
            restored = Statistics(limit=10)
            self.assertTrue(restored.restore(path))
            self.assertFalse(restored.ingest(original))
            self.assertEqual(restored.query("local-block", 1, 2), Aggregate(1, None, "complete"))
            restored.clear(hour=1, through_sequence=1)
            self.assertFalse(restored.restore(path))
            self.assertFalse(restored.ingest(original))
            self.assertEqual(restored.query("local-block", 1, 2), Aggregate(None, None, "partial"))
            self.assertEqual(history.lookup(SERVICE, "connect", now=1), "success")
            self.assertEqual(incident_journal, ["test-incident"])
            restored.save(path)
            data = json.loads(path.read_bytes())
            data["schema"] = 99
            path.write_text(json.dumps(data), encoding="utf8")
            self.assertFalse(Statistics(limit=10).restore(path))
            self.assertFalse(restored.ingest(original))
