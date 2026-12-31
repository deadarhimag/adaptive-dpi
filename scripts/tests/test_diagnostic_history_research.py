import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from diagnostic_history_research import (
    AppVisibility, Coverage, Diagnostics, Profile, QueueConditions, QueuePriority, Resource, Result,
)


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

    def test_q01_dispatch_waits_for_conditions_and_ages_without_changing_identity(self):
        store = Diagnostics(ttl=10, retention=100, limit=4, active_limit=1, wait_limit=2400)
        store.select([A])
        issued, started = [], []
        visibility = {"unknown": AppVisibility.UNKNOWN, "background": AppVisibility.BACKGROUND,
                      "front": AppVisibility.FOREGROUND}
        unpowered = QueueConditions(False, False, visibility)
        screen = QueueConditions(True, False, visibility)
        charging = QueueConditions(False, True, visibility)

        def admit(app, priority, now=0):
            return store.admit(Resource(f"{app}.test", "tcp", 443), "connect", app, 0,
                               now=now, individual=True, queue_class=priority).interest

        def take(interest, now, conditions):
            self.assertIs(store.dispatch(now=now, conditions=conditions), interest.work)
            issued.append(interest.work)
            self.assertNotIn(interest.work, started)
            self.assertIsNone(store.dispatch(now=now, conditions=conditions))
            self.assertEqual(store.usage()[1], 1)
            print(f"issued t={now} ticket={interest.work.ticket} app={interest.app}", flush=True)

        def run_fixture(interest, now):
            self.assertIs(issued[-1], interest.work)
            started.append(interest.work)
            print(f"fixture-start t={now} ticket={interest.work.ticket} app={interest.app}", flush=True)
            self.assertTrue(store.finish(interest.work, Result.SUCCESS, "fixture", now=now))

        unknown = admit("unknown", QueuePriority.P3)
        background = admit("background", QueuePriority.P3)
        self.assertIsNone(store.dispatch(now=0, conditions=unpowered))
        self.assertEqual(store.usage(), (2, 0, 2))
        front = admit("front", QueuePriority.P2)
        interactive = admit("interactive", QueuePriority.P0)
        for interest in (interactive, front):
            take(interest, 0, unpowered)
            run_fixture(interest, 0)
        self.assertEqual(store.usage(), (2, 0, 2))

        challenger = admit("challenger", QueuePriority.P2, 599)
        take(challenger, 599, screen)
        self.assertEqual(store.priority(unknown.work), 0)
        run_fixture(challenger, 599)

        challenger = admit("challenger", QueuePriority.P2, 600)
        take(unknown, 600, charging)
        self.assertNotIn(unknown.work, started)
        run_fixture(unknown, 600)
        take(challenger, 600, QueueConditions(False, False, {"challenger": AppVisibility.FOREGROUND}))
        run_fixture(challenger, 600)
        self.assertIsNone(store.dispatch(now=1800, conditions=unpowered))
        self.assertEqual(store.usage(), (1, 0, 1))

        interactive = admit("interactive", QueuePriority.P0, 1800)
        challenger = admit("challenger", QueuePriority.P1, 1800)
        for interest in (interactive, background, challenger):
            take(interest, 1800, screen)
            run_fixture(interest, 1800)
        self.assertEqual(started, issued)
        self.assertEqual(store.usage(), (0, 0, 0))
        self.assertIsNone(store.dispatch(now=1800, conditions=screen))

        mixed = QueueConditions(False, False, {"front": AppVisibility.FOREGROUND,
                                              "peer": AppVisibility.FOREGROUND})
        legacy = store.admit(SERVICE, "connect", "legacy", 9, now=1800).interest
        ordinary = store.admit(Resource("ordinary.test", "tcp", 443), "connect", "ordinary", 3,
                               now=1800).interest
        self.assertIsNone(store.dispatch(now=1800, conditions=mixed))
        self.assertEqual(store.usage(), (2, 0, 2))
        foreground = store.admit(SERVICE, "connect", "front", 1, now=1800,
                                 queue_class=QueuePriority.P2).interest
        self.assertIs(foreground.work, legacy.work)
        self.assertIsNone(legacy.work.scope)
        self.assertEqual(store.priority(legacy.work), 9)

        resource = Resource("peer.test", "tcp", 443)
        peer = store.admit(resource, "connect", "peer", 2, now=1800,
                           queue_class=QueuePriority.P2).interest
        take(peer, 1800, mixed)
        run_fixture(peer, 1800)
        peer = store.admit(resource, "connect", "peer", 2, now=1800,
                           queue_class=QueuePriority.P2).interest
        self.assertTrue(store.reprioritize(foreground, 4))
        self.assertEqual(store.priority(legacy.work), 9)
        take(foreground, 1800, mixed)
        run_fixture(foreground, 1800)
        take(peer, 1800, mixed)
        run_fixture(peer, 1800)
        self.assertIsNone(store.dispatch(now=1800, conditions=mixed))
        take(ordinary, 1800, screen)
        run_fixture(ordinary, 1800)
        self.assertEqual(started, issued)
        self.assertEqual(store.usage(), (0, 0, 0))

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


class QueueResourceConditionsTest(unittest.TestCase):
    def setUp(self):
        self.store = Diagnostics(ttl=10, retention=100, limit=8, active_limit=2, wait_limit=2400)
        self.store.select([A])

    def admit(self, label, queue_class, priority=0, *, app="app", now=0):
        resource = Resource(f"{label}.test", "tcp", 443)
        return self.store.admit(resource, "connect", app, priority, now=now,
                                queue_class=queue_class).interest

    def take_and_finish(self, interest, now, conditions):
        self.assertIs(self.store.dispatch(now=now, conditions=conditions), interest.work)
        self.assertTrue(self.store.finish(interest.work, Result.SUCCESS, "fixture", now=now))

    def test_each_condition_holds_only_explicit_low_classes(self):
        for power_saving, metered_network in ((False, False), (True, False), (False, True), (True, True)):
            with self.subTest(power_saving=power_saving, metered_network=metered_network):
                self.store.select([A])
                conditions = QueueConditions(True, True, {"app": AppVisibility.FOREGROUND},
                                             power_saving=power_saving, metered_network=metered_network)
                p3 = self.admit("job-d", QueuePriority.P3)
                p2 = self.admit("job-c", QueuePriority.P2)
                p1 = self.admit("job-b", QueuePriority.P1)
                p0 = self.admit("job-a", QueuePriority.P0)
                self.take_and_finish(p0, 0, conditions)
                self.take_and_finish(p1, 0, conditions)
                if power_saving or metered_network:
                    self.assertEqual(self.store.usage(), (2, 0, 2))
                else:
                    self.take_and_finish(p2, 0, conditions)
                    self.take_and_finish(p3, 0, conditions)
                self.assertIsNone(self.store.dispatch(now=0, conditions=conditions))

    def test_changing_conditions_preserves_ticket_order_and_dispatches_each_work_once(self):
        first = self.admit("job-a", QueuePriority.P2)
        second = self.admit("job-b", QueuePriority.P2)
        saver = QueueConditions(True, False, {}, power_saving=True)
        metered = QueueConditions(True, False, {}, metered_network=True)
        both = QueueConditions(True, False, {}, power_saving=True, metered_network=True)
        clear = QueueConditions(True, False, {})

        for now, conditions in enumerate((saver, both, metered, metered)):
            self.assertIsNone(self.store.dispatch(now=now, conditions=conditions))
            self.assertEqual(self.store.usage(), (2, 0, 2))

        self.assertIs(self.store.dispatch(now=4, conditions=clear), first.work)
        self.assertIsNone(self.store.dispatch(now=5, conditions=saver))
        self.assertIs(self.store.dispatch(now=6, conditions=clear), second.work)
        self.assertIsNone(self.store.dispatch(now=6, conditions=clear))
        self.assertEqual(self.store.usage(), (0, 2, 2))
        for interest in (first, second):
            self.assertTrue(self.store.finish(interest.work, Result.SUCCESS, "fixture", now=6))
        self.assertIsNone(self.store.dispatch(now=7, conditions=clear))

    def test_shared_work_uses_best_eligible_interest_and_holds_all_low_work(self):
        low = self.admit("job-a", QueuePriority.P2, 200, app="first")
        high = self.admit("job-a", QueuePriority.P1, 10, app="second")
        peer = self.admit("job-b", QueuePriority.P1, 20)
        held = self.admit("job-c", QueuePriority.P2, app="first")
        also_held = self.admit("job-c", QueuePriority.P3, app="second")
        restricted = QueueConditions(True, False, {}, metered_network=True)

        self.assertIs(low.work, high.work)
        self.assertIs(held.work, also_held.work)
        self.assertEqual(self.store.priority(high.work), 200)
        self.take_and_finish(peer, 0, restricted)
        self.take_and_finish(high, 0, restricted)
        self.assertIsNone(self.store.dispatch(now=0, conditions=restricted))
        self.assertEqual(self.store.usage(), (1, 0, 2))
        self.take_and_finish(held, 1, QueueConditions(True, False, {}))

    def test_legacy_numbers_keep_numeric_order_without_becoming_queue_classes(self):
        priorities = (0, 1, 2, 3, 9)
        legacy = [self.admit(f"job-{priority}", None, priority) for priority in priorities]
        high = self.admit("job-a", QueuePriority.P1, -1)
        low = self.admit("job-b", QueuePriority.P2, 255)
        restricted = QueueConditions(True, False, {}, power_saving=True, metered_network=True)

        self.take_and_finish(high, 0, restricted)
        for interest in reversed(legacy):
            self.take_and_finish(interest, 0, restricted)
        self.assertIsNone(self.store.dispatch(now=0, conditions=restricted))
        self.assertEqual(self.store.usage(), (1, 0, 1))
        self.take_and_finish(low, 1, QueueConditions(True, False, {}))

    def test_condition_change_preserves_already_dispatched_low_work(self):
        active = self.admit("job-a", QueuePriority.P2)
        clear = QueueConditions(True, False, {})
        self.assertIs(self.store.dispatch(now=0, conditions=clear), active.work)
        pending = self.admit("job-b", QueuePriority.P3)
        high = self.admit("job-c", QueuePriority.P1)
        restricted = QueueConditions(True, False, {}, power_saving=True, metered_network=True)

        self.take_and_finish(high, 1, restricted)
        self.assertEqual(self.store.usage(), (1, 1, 2))
        self.assertIsNone(self.store.dispatch(now=1, conditions=restricted))
        self.assertTrue(self.store.finish(active.work, Result.SUCCESS, "fixture", now=2))
        self.assertEqual(self.store.usage(), (1, 0, 1))
        self.take_and_finish(pending, 3, clear)

    def test_aged_low_classes_remain_held_in_this_model(self):
        p2 = self.admit("job-a", QueuePriority.P2, 1)
        p3 = self.admit("job-b", QueuePriority.P3, 1)
        p1 = self.admit("job-c", QueuePriority.P1, now=1200)
        restricted = QueueConditions(True, False, {}, power_saving=True)

        self.take_and_finish(p1, 1200, restricted)
        self.assertIsNone(self.store.dispatch(now=1200, conditions=restricted))
        self.assertEqual(self.store.usage(), (2, 0, 2))
        clear = QueueConditions(True, False, {})
        self.take_and_finish(p2, 1200, clear)
        self.take_and_finish(p3, 1200, clear)


class QueueWaitDeadlineTest(unittest.TestCase):
    WAIT_LIMIT = 30
    PEER = Resource("peer.test", "tcp", 443)

    def setUp(self):
        self.store = Diagnostics(ttl=10, retention=100, limit=8, pending_limit=1,
                                 active_limit=1, interests_limit=3, wait_limit=self.WAIT_LIMIT)
        self.store.select([A])
        self.clear = QueueConditions(True, False, {})
        self.restricted = QueueConditions(True, False, {}, metered_network=True)

    def admit(self, resource, app, now, queue_class=None, priority=0):
        return self.store.admit(resource, "connect", app, priority, now=now,
                                queue_class=queue_class)

    def test_q04_01_held_background_work_expires_at_its_deadline(self):
        for queue_class in (QueuePriority.P2, QueuePriority.P3):
            for flag in ("power_saving", "metered_network"):
                with self.subTest(queue_class=queue_class, flag=flag):
                    self.setUp()
                    conditions = QueueConditions(True, False, {"app": AppVisibility.BACKGROUND},
                                                 **{flag: True})
                    enqueued = 7
                    deadline = enqueued + self.WAIT_LIMIT
                    held = self.admit(SERVICE, "app", enqueued, queue_class).interest
                    before = deadline - 1
                    self.assertEqual(self.store.expire_pending(now=before), ())
                    self.assertIsNone(self.store.dispatch(now=before, conditions=conditions))
                    self.assertEqual(self.store.usage(), (1, 0, 1))
                    self.assertEqual(self.admit(self.PEER, "app", before).status, "pending-budget")

                    self.assertEqual(self.store.expire_pending(now=deadline), (held.work,))
                    self.assertEqual(self.store.usage(), (0, 0, 0))
                    self.assertFalse(self.store.finish(held.work, Result.SUCCESS, "fixture", now=deadline))
                    self.assertEqual(self.store.history, ())

                    after = deadline + 1
                    self.assertEqual(self.store.expire_pending(now=after), ())
                    self.assertIsNone(self.store.dispatch(now=after, conditions=self.clear))
                    fresh = self.admit(SERVICE, "app", after, queue_class)
                    self.assertEqual(fresh.status, "new")
                    self.assertNotEqual(fresh.interest.work.ticket, held.work.ticket)
                    self.assertFalse(self.store.reprioritize(held, 99))
                    self.assertFalse(self.store.release(held))
                    self.assertIs(self.store.dispatch(now=after, conditions=self.clear), fresh.interest.work)

    def test_q04_02_pending_expiry_preserves_live_shared_work_and_its_slot(self):
        owner = self.admit(SERVICE, "owner", 0, QueuePriority.P1).interest
        self.assertIs(self.store.dispatch(now=1, conditions=self.clear), owner.work)
        live = self.admit(SERVICE, "peer", 2, QueuePriority.P2, priority=7).interest
        self.assertIs(live.work, owner.work)
        held = self.admit(self.PEER, "peer", 3, QueuePriority.P3).interest
        deadline = 3 + self.WAIT_LIMIT

        self.assertEqual(self.store.expire_pending(now=deadline - 1), ())
        self.assertEqual(self.store.usage(), (1, 1, 3))
        self.assertEqual(self.store.expire_pending(now=deadline), (held.work,))
        self.assertEqual(self.store.usage(), (0, 1, 2))
        self.assertTrue(self.store.reprioritize(live, 11))
        self.assertFalse(self.store.reprioritize(held, 99))

        after = deadline + 1
        self.assertEqual(self.store.expire_pending(now=after), ())
        self.assertIsNone(self.store.dispatch(now=after, conditions=self.clear))
        next_work = self.admit(self.PEER, "peer", after, QueuePriority.P1)
        self.assertEqual(next_work.status, "new")
        self.assertIsNone(self.store.dispatch(now=after, conditions=self.clear))
        self.assertEqual(self.store.priority(owner.work), 11)
        self.assertTrue(self.store.finish(owner.work, Result.SUCCESS, "fixture", now=after))
        self.assertEqual(self.store.usage(), (1, 0, 1))
        self.assertIs(self.store.dispatch(now=after, conditions=self.clear), next_work.interest.work)

    def test_q04_03_numeric_priority_can_take_last_slot_before_deadline(self):
        for priority in (QueuePriority.P3.value, QueuePriority.P2.value, 9):
            with self.subTest(priority=priority):
                self.setUp()
                enqueued = 4
                deadline = enqueued + self.WAIT_LIMIT
                legacy = self.admit(SERVICE, "app", enqueued, priority=priority).interest
                self.assertEqual(self.store.expire_pending(now=deadline - 1), ())
                self.assertIs(self.store.dispatch(now=deadline - 1, conditions=self.restricted), legacy.work)

                self.assertEqual(self.store.expire_pending(now=deadline), ())
                self.assertEqual(self.store.usage(), (0, 1, 1))
                self.assertTrue(self.store.finish(legacy.work, Result.SUCCESS, "fixture", now=deadline + 1))
                self.assertEqual(self.store.usage(), (0, 0, 0))

    def test_q04_04_numeric_priority_expires_if_still_waiting_at_deadline(self):
        owner = self.admit(SERVICE, "owner", 0, QueuePriority.P1).interest
        self.assertIs(self.store.dispatch(now=0, conditions=self.clear), owner.work)
        legacy = self.admit(self.PEER, "app", 1, priority=9).interest
        deadline = 1 + self.WAIT_LIMIT

        self.assertEqual(self.store.expire_pending(now=deadline - 1), ())
        self.assertIsNone(self.store.dispatch(now=deadline - 1, conditions=self.restricted))
        self.assertEqual(self.store.expire_pending(now=deadline), (legacy.work,))
        self.assertTrue(self.store.finish(owner.work, Result.SUCCESS, "fixture", now=deadline))
        self.assertIsNone(self.store.dispatch(now=deadline + 1, conditions=self.clear))
        self.assertEqual(self.store.usage(), (0, 0, 0))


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
