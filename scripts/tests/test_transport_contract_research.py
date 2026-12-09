from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from threading import Event
from hashlib import sha256
import json
from pathlib import Path
import sys
from time import perf_counter_ns
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from domain_research import ApplicationMode, Policy, Rule, SuffixIndex, application_scope
from observation_async_research import FRAMES, OPERATIONS, exchange, loopback_listener, loopback_pair, trial
from resource_evidence_research import Attribution, ResourceEvidence
from transport_contract_research import Delivery, Phase, TransportContract


ADDRESS = "192.0.2.50"


class TransportModelTest(unittest.TestCase):
    """Candidates supply the same observable commands; no internal maps are accessed."""

    factory = staticmethod(TransportContract)

    def setUp(self):
        self.model = self.factory(flow_limit=2, observer_limit=2, chunk_limit=16)
        self.epoch = self.model.select_network("synthetic-same-handle")

    def open(self, slot=0, epoch=None):
        flow = self.model.prepare(epoch if epoch is not None else self.epoch, slot)
        self.assertIsNotNone(flow)
        self.assertTrue(self.model.finish_open(flow, prepared=True))
        return flow

    def test_flow_decision_is_paid_once_and_ordinary_transfer_survives_saturation(self):
        scope = application_scope({"outside": 10, "filter-only": 11, "combined": 12}, 99,
                                  ApplicationMode("white", whitelist=frozenset({"combined"})),
                                  ApplicationMode("black", blacklist=frozenset({"outside"})))
        self.assertEqual(scope["routes"], "full")
        self.assertEqual(scope["uids"], {11: (False, True), 12: (True, True)})
        catalog = SuffixIndex([Rule("ads.example", "exact", category="ads")], Policy())
        known = {(1, 12, "need.example"): True}

        decisions = Counter()

        def admission(epoch, uid, resource):
            decisions[(epoch, uid, resource)] += 1
            adaptive, filtered = scope["uids"].get(uid, (False, False))
            if not (adaptive or filtered):
                return "system"
            if filtered and resource and catalog.lookup(resource).action == "block":
                return "deny_local"
            if adaptive and known.get((epoch, uid, resource)):
                return "separate"
            return "forward"

        cases = ((1, 10, "ads.example"), (1, 11, "service.example"), (1, 12, "ads.example"),
                 (1, 12, "need.example"), (1, 12, None), (2, 12, "need.example"), (1, 11, "need.example"))
        expected = ("system", "forward", "deny_local", "separate", "forward", "forward", "forward")
        before = perf_counter_ns()
        baseline = ["forward" for _ in cases * 1024]
        baseline_ns = perf_counter_ns() - before
        before = perf_counter_ns()
        routes = [admission(*fact) for fact in cases * 1024]
        policy_ns = perf_counter_ns() - before
        self.assertEqual(routes, list(expected) * 1024)
        self.assertEqual(len(routes), len(baseline))

        decisions.clear()
        resource = "service.example"
        attempts, endpoints = Counter(), []
        normal_open, ordinary_done = [], []
        listeners = self.enterContext(ExitStack())
        ordinary_endpoint = listeners.enter_context(loopback_listener())
        special_endpoint = listeners.enter_context(loopback_listener())
        first_optional, continue_optional, second_optional = Event(), Event(), Event()

        @contextmanager
        def admitted(slot, name, *, shared=False):
            route = admission(self.epoch, 12, name)
            if route == "deny_local":
                yield None, None
                return
            flow = self.model.prepare(self.epoch, slot, route=route)
            self.assertIsNotNone(flow)
            self.assertTrue(self.model.finish_open(flow, prepared=True))
            try:
                listener = special_endpoint if flow.route == "separate" and not shared else ordinary_endpoint
                with loopback_pair(listener) as pair:
                    endpoints.append((flow.incarnation, flow.route, pair[1].getsockname()[1]))
                    yield flow, pair
            finally:
                self.assertTrue(self.model.close(flow))
                self.assertTrue(self.model.finish_close(flow))

        with admitted(0, "ads.example") as (denied, pair):
            self.assertIsNone(denied)
            self.assertIsNone(pair)
            self.assertEqual(self.model.waiting, 0)
            self.assertEqual(self.model.owned, 0)
            self.assertEqual(endpoints, [])

        @contextmanager
        def ordinary_pair():
            with admitted(0, resource) as (flow, pair):
                normal_open.append(flow)
                yield pair

        def optional(pair):
            exchange(*pair, FRAMES[0])
            started = perf_counter_ns()
            first_optional.set()
            if not continue_optional.wait(5):
                raise TimeoutError("ordinary traffic did not reach its middle exchange")
            for frame in FRAMES[1:64]:
                exchange(*pair, frame)
            end = perf_counter_ns()
            second_optional.set()
            return started, end, len(FRAMES[0]) * 128

        def exchange_boundaries(ordinal):
            if ordinal == 1:
                self.assertTrue(first_optional.wait(5))
                known[(1, 12, resource)] = True
                self.assertIsNone(self.model.prepare(self.epoch, 2))
            if ordinal == OPERATIONS // 2:
                attempts["middle"] = perf_counter_ns()
                continue_optional.set()
            if ordinal == OPERATIONS - 1:
                self.assertTrue(second_optional.wait(5))
            attempts["forward"] += 1
            ordinary = normal_open[0]
            self.assertEqual(ordinary.route, "forward")
            self.assertEqual(self.model.deliver(ordinary, b"ordinary").forwarded, b"ordinary")

        comparison = trial("off", 1)
        with admitted(1, "need.example") as (alternate, extra), ThreadPoolExecutor(max_workers=1) as pool:
            self.assertEqual(alternate.route, "separate")
            concurrent = pool.submit(optional, extra)
            try:
                saturated = trial("saturated", 1, before_exchange=exchange_boundaries, open_pair=ordinary_pair,
                                  after_exchange=lambda _, stamp: ordinary_done.append(stamp))
            finally:
                continue_optional.set()
            opt_start, opt_end, opt_bytes = concurrent.result(timeout=5)
        self.assertLess(opt_start, attempts["middle"])
        self.assertLess(attempts["middle"], opt_end)
        self.assertTrue(any(opt_start < mark < opt_end for mark in ordinary_done))
        self.assertLess(ordinary_done[0], opt_end)
        self.assertLess(opt_end, ordinary_done[-1])
        self.assertEqual(attempts["forward"], OPERATIONS)
        self.assertEqual(len({entry[2] for entry in endpoints}), 2)
        with admitted(0, resource, shared=True) as (later, pair):
            self.assertEqual(later.route, "separate")
            self.assertNotEqual(later, normal_open[0])
            exchange(*pair, FRAMES[0])
        self.assertEqual(decisions, {(self.epoch, 12, "ads.example"): 1,
                                     (self.epoch, 12, "need.example"): 1, (self.epoch, 12, resource): 2},
                         "decisions must be taken only at admission")
        self.assertEqual([entry[1] for entry in endpoints], ["separate", "forward", "separate"])
        self.assertEqual([entry[2] for entry in endpoints],
                         [special_endpoint.getsockname()[1], ordinary_endpoint.getsockname()[1],
                          ordinary_endpoint.getsockname()[1]])
        self.assertEqual(comparison["bidirectionalPayloadBytes"], saturated["bidirectionalPayloadBytes"])
        self.assertEqual(saturated["verifiedExchanges"], OPERATIONS)
        self.assertGreater(saturated["dropped"], 0)
        self.assertEqual(saturated["conclusion"], "unknown")
        self.assertEqual((self.model.owned, self.model.waiting), (0, 0))
        print(json.dumps({"admissions": len(routes), "admissionBaselineNs": baseline_ns,
                          "admissionPolicyNs": policy_ns, "actualConnectionDecisions": sum(decisions.values()),
                          "verifiedOrdinaryExchanges": OPERATIONS, "concurrentOptionalBytes": opt_bytes,
                          "ordinaryBetweenOptionalCompletions": True, "droppedObservations": saturated["dropped"],
                          "loopbackVerifiedBytes": saturated["bidirectionalPayloadBytes"],
                          "ordinaryBaselineNs": comparison["pathWallNanos"],
                          "ordinaryWithOptionalNs": saturated["pathWallNanos"]}), flush=True)

    def test_fast_path_shared_and_specialized_receivers_use_equal_workloads(self):
        for order in ((False, True), (True, False)):
            for separate in order:
                with self.subTest(specialized=separate), ExitStack() as lifetime:
                    listeners = [lifetime.enter_context(loopback_listener()) for _ in range(2)]
                    ordinary = lifetime.enter_context(loopback_pair(listeners[0]))
                    extra = lifetime.enter_context(loopback_pair(listeners[int(separate)]))
                    pool = lifetime.enter_context(ThreadPoolExecutor(max_workers=1))
                    ordinary_done, extra_done = [], []
                    release, started, finished = Event(), Event(), Event()

                    def additional():
                        exchange(*extra, FRAMES[0])
                        extra_done.append(perf_counter_ns())
                        started.set()
                        if not release.wait(5):
                            raise TimeoutError("ordinary transfer did not progress")
                        for payload in FRAMES[1:64]:
                            exchange(*extra, payload)
                            extra_done.append(perf_counter_ns())
                        finished.set()

                    def before(ordinal):
                        if ordinal == 1:
                            self.assertTrue(started.wait(5))
                        if ordinal == OPERATIONS // 2:
                            release.set()
                        if ordinal == OPERATIONS:
                            self.assertTrue(finished.wait(5))

                    @contextmanager
                    def existing_connection():
                        yield ordinary

                    future = pool.submit(additional)
                    try:
                        result = trial("saturated", 1, open_pair=existing_connection, before_exchange=before,
                                       after_exchange=lambda _, stamp: ordinary_done.append(stamp))
                    finally:
                        release.set()
                    future.result(timeout=5)
                    self.assertEqual(len(extra_done), 64)
                    self.assertEqual(len(ordinary_done), OPERATIONS)
                    self.assertLess(extra_done[0], ordinary_done[0])
                    self.assertLess(ordinary_done[0], extra_done[-1])
                    self.assertLess(extra_done[-1], ordinary_done[-1])
                    self.assertEqual(ordinary[1].getsockname()[1] != extra[1].getsockname()[1], separate)
                    self.assertEqual(result["dropped"], OPERATIONS - 8)
                    print(json.dumps({"specializedListener": separate, "equalOpenListeners": len(listeners),
                                      "ordinaryBytes": result["bidirectionalPayloadBytes"], "optionalExchanges": len(extra_done),
                                      "ordinaryWallNs": result["pathWallNanos"], "producerCpuNs": result["producerCpuNanos"],
                                      "optionalWallNs": extra_done[-1] - extra_done[0],
                                      "dropped": result["dropped"]}), flush=True)

    def test_preparation_failure_and_cancellation_return_capacity(self):
        flow = self.model.prepare(self.epoch, 0)
        self.assertEqual(self.model.phase(flow), Phase.OPENING)
        self.assertEqual(self.model.deliver(flow, b"message"), Delivery("inactive"))
        self.assertIsNone(self.model.prepare(self.epoch, 0))
        self.assertTrue(self.model.finish_open(flow, prepared=False))
        self.assertEqual(self.model.owned, 0)
        fresh = self.model.prepare(self.epoch, 0)
        self.assertNotEqual(flow, fresh)
        self.assertTrue(self.model.cancelled(fresh))
        self.assertFalse(self.model.finish_open(fresh, prepared=True))
        self.assertEqual(self.model.owned, 0)

    def test_close_ownership_and_delayed_ack_do_not_affect_reused_slot(self):
        first = self.open()
        self.model.deliver(first, b"a")
        self.assertTrue(self.model.close(first))
        self.assertEqual(self.model.phase(first), Phase.CLOSING)
        self.assertEqual(self.model.owned, 1)
        self.assertIsNone(self.model.prepare(self.epoch, 0))
        self.assertTrue(self.model.finish_close(first))
        second = self.open()
        self.assertNotEqual(second, first)
        self.assertFalse(self.model.finish_close(first))
        self.assertFalse(self.model.cancelled(first))
        self.assertEqual(self.model.phase(second), Phase.OPEN)
        self.assertEqual(self.model.waiting, 0)

    def test_partial_progress_and_budget_do_not_silently_consume_bytes(self):
        first = self.open()
        chunk = b"\x00abc\xff"
        self.assertEqual(self.model.deliver(first, chunk, accepted=0), Delivery("partial"))
        left = self.model.deliver(first, chunk, accepted=2)
        right = self.model.deliver(first, chunk[2:])
        self.assertEqual(left.status, "partial")
        self.assertEqual(right.status, "complete")
        self.assertEqual(sha256(left.forwarded + right.forwarded).digest(), sha256(chunk).digest())
        self.assertEqual(self.model.deliver(first, b"x"*17), Delivery("outside_budget"))
        self.assertEqual(self.model.take_observation().byte_count, 2)
        self.assertEqual(self.model.take_observation().byte_count, 3)
        with self.assertRaises(ValueError):
            self.model.deliver(first, chunk, accepted=6)

    def test_observer_stall_disable_and_recovery_leave_payload_untouched(self):
        flow = self.open()
        values = [b"one", b"two", b"three", b"four"]
        accepted = [self.model.deliver(flow, payload).forwarded for payload in values]
        self.assertEqual(accepted, values)
        self.assertEqual(self.model.waiting, 2)
        self.assertEqual(self.model.take_observation().connection, flow)
        self.model.set_observer_available(False)
        self.assertEqual(self.model.waiting, 0)
        self.assertEqual(self.model.deliver(flow, b"x").forwarded, b"x")
        self.assertIsNone(self.model.take_observation())
        self.model.set_observer_available(True)
        self.assertEqual(self.model.deliver(flow, b"y").forwarded, b"y")
        event = self.model.take_observation()
        self.assertEqual(set(vars(event)), {"connection", "byte_count"})
        self.assertEqual(event.byte_count, 1)

    def test_new_epoch_disowns_old_resources_and_discards_observations(self):
        old = self.open()
        self.model.deliver(old, b"before")
        second = self.open(1)
        self.assertIsNone(self.model.prepare(self.epoch, 2))
        self.assertFalse(hasattr(self.model, "network"))
        replacement = self.model.select_network("synthetic-same-handle")
        self.assertEqual(self.model.network_epoch, replacement)
        self.assertEqual(self.model.deliver(old, b"x"), Delivery("inactive"))
        self.assertIsNone(self.model.prepare(self.epoch, 2))
        self.assertFalse(self.model.lose_network(self.epoch))
        self.assertEqual(self.model.owned, 2)
        self.assertEqual(self.model.waiting, 0)
        self.assertIsNone(self.model.prepare(replacement, 0))
        self.assertEqual(self.model.phase(old), Phase.CLOSING)
        self.assertTrue(self.model.finish_close(old))
        self.assertTrue(self.model.finish_close(second))
        new = self.open(epoch=replacement)
        self.assertEqual(self.model.deliver(old, b"x"), Delivery("inactive"))
        self.assertEqual(self.model.deliver(new, b"x").forwarded, b"x")
        self.assertTrue(self.model.lose_network(replacement))
        self.assertIsNone(self.model.network_epoch)
        self.assertIsNone(self.model.prepare(None, 1))
        self.assertEqual(self.model.phase(new), Phase.CLOSING)
        self.assertTrue(self.model.finish_close(new))
        self.assertEqual(self.model.owned, 0)

    def test_connection_token_is_not_shared_between_owners(self):
        original = self.open()
        other = self.factory(flow_limit=2, observer_limit=2, chunk_limit=16)
        epoch = other.select_network("synthetic-same-handle")
        foreign = other.prepare(epoch, 0)
        self.assertTrue(other.finish_open(foreign, prepared=True))
        self.assertFalse(other.cancelled(original))
        self.assertEqual(other.deliver(original, b"x"), Delivery("inactive"))
        self.assertFalse(self.model.cancelled(replace(original)))
        self.assertEqual(self.model.deliver(original, b"x").forwarded, b"x")
        self.assertEqual(other.owned, 1)

    def test_non_integer_resource_budgets_do_not_disable_limits(self):
        with self.assertRaises(ValueError):
            self.factory(flow_limit=1.5, observer_limit=2, chunk_limit=16)
        with self.assertRaises(ValueError):
            self.factory(flow_limit=2, observer_limit=True, chunk_limit=16)
        with self.assertRaises(ValueError):
            ResourceEvidence(self.model, limit=1.5, max_age=5)

    def test_many_reuses_do_not_accumulate_resources(self):
        for _ in range(400):
            flow = self.open()
            self.model.deliver(flow, b"x")
            self.assertTrue(self.model.cancelled(flow))
        self.assertEqual((self.model.owned, self.model.waiting), (0, 0))


class ResourceEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.model = TransportContract(flow_limit=2, observer_limit=0, chunk_limit=16)
        self.epoch = self.model.select_network("synthetic-network")
        self.ref = self.model.prepare(self.epoch, 0)
        self.model.finish_open(self.ref, prepared=True)
        self.evidence = ResourceEvidence(self.model, limit=3, max_age=5)

    def dns(self, name, *, uid=101, at=0, now=0, ttl=8, epoch=None):
        return self.evidence.remember_dns(epoch or self.epoch, uid, ADDRESS, name, now=now, observed_at=at, ttl=ttl)

    def lookup(self, now, uid=101, ref=None):
        return self.evidence.identify(ref or self.ref, uid, ADDRESS, now=now)

    def name(self, name, *, uid=101, now=0):
        return self.evidence.remember_connection_name(self.ref, uid, name, now=now, observed_at=now, ttl=5)

    def test_ip_only_and_unknown_uid_never_confirm_resource(self):
        self.assertTrue(self.dns("one.example"))
        self.assertEqual(self.lookup(0), Attribution("insufficient", candidates=("one.example",)))
        self.assertEqual(self.lookup(0, uid=None), Attribution("unknown_uid"))
        self.assertEqual(self.lookup(0, uid=202), Attribution("insufficient"))
        self.assertFalse(self.dns("two.example", uid=None))

    def test_shared_dns_address_stays_ambiguous_without_flow_evidence(self):
        self.dns("one.example")
        self.dns("two.example")
        self.assertEqual(self.lookup(0), Attribution("ambiguous", candidates=("one.example", "two.example")))
        self.assertTrue(self.name("Two.Example."))
        self.assertEqual(self.lookup(0), Attribution("attributed", "two.example", ("two.example",)))
        self.assertEqual(self.lookup(0, uid=202), Attribution("ambiguous"))

    def test_conflicting_connection_names_are_not_resolved_by_arrival(self):
        self.name("first.example")
        self.name("second.example")
        self.assertEqual(self.lookup(0), Attribution("ambiguous", candidates=("first.example", "second.example")))
        self.name("third.example", uid=202)
        self.assertEqual(self.lookup(0), Attribution("ambiguous"))
        self.assertEqual(self.lookup(0, uid=202), Attribution("ambiguous"))

    def test_expiry_delayed_events_and_backwards_time(self):
        self.assertTrue(self.dns("one.example", ttl=99))
        self.assertEqual(self.lookup(4).candidates, ("one.example",))
        self.assertEqual(self.lookup(5), Attribution("insufficient"))
        self.assertFalse(self.dns("stale.example", now=5, at=0, ttl=4))
        self.assertFalse(self.dns("future.example", now=5, at=6, ttl=2))
        with self.assertRaises(ValueError):
            self.lookup(4)
        self.assertEqual(self.evidence.retained, 0)

    def test_connection_reuse_and_network_generation_reject_old_names(self):
        self.name("one.example")
        self.dns("one.example")
        self.model.cancelled(self.ref)
        next_ref = self.model.prepare(self.epoch, 0)
        self.model.finish_open(next_ref, prepared=True)
        self.assertEqual(self.lookup(0, ref=next_ref).status, "insufficient")
        self.assertEqual(self.lookup(0).status, "inactive")
        epoch = self.model.select_network("synthetic-network")
        self.model.finish_close(next_ref)
        new_ref = self.model.prepare(epoch, 0)
        self.model.finish_open(new_ref, prepared=True)
        self.assertFalse(self.dns("stale.example"))
        self.assertEqual(self.lookup(0, ref=new_ref), Attribution("insufficient"))
        self.assertEqual(self.evidence.retained, 0)
        self.assertTrue(self.dns("fresh.example", epoch=epoch))
        self.assertTrue(self.model.lose_network(epoch))
        self.assertFalse(self.dns("stale.example", epoch=epoch))
        self.assertEqual(self.evidence.retained, 0)

    def test_observation_budget_refuses_growth_then_reuses_expired_capacity(self):
        for label in ("first", "second", "third"):
            self.assertTrue(self.dns(label + ".example", ttl=1))
        self.assertFalse(self.dns("overflow.example"))
        self.assertEqual(self.evidence.retained, 3)
        self.assertTrue(self.dns("fresh.example", at=1, now=1))
        self.assertEqual(self.evidence.retained, 1)

    def test_overflow_cannot_turn_discarded_conflict_into_attribution(self):
        self.assertTrue(self.name("one.example"))
        self.dns("first.example")
        self.dns("second.example")
        self.assertEqual(self.lookup(0).status, "attributed")
        self.assertFalse(self.name("conflict.example"))
        self.assertEqual(self.lookup(0), Attribution("insufficient"))
        self.assertEqual(self.lookup(5), Attribution("insufficient"))
