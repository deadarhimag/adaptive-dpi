from dataclasses import replace
import unittest

from diagnostic_history_research import Diagnostics, Profile, Resource, Result
from diagnostic_outcome_projection import ConsumerOutcome, project_outcome


RESOURCE = Resource("service.test", "tls", 443)
PROFILE = Profile(1, "dual", "mode-a")


class ConsumerOutcomeTest(unittest.TestCase):
    def setUp(self):
        self.owner = Diagnostics(ttl=60, retention=120, limit=8)
        self.owner.select([PROFILE])

    def subscribe(self, app, *, individual=False):
        return self.owner.subscribe(RESOURCE, "handshake", app, 0, individual=individual)

    def test_release_addresses_only_exact_interest_and_active_peer_can_complete(self):
        first = self.subscribe("app-a")
        peer = self.subscribe("app-b")
        work = self.owner.dispatch(now=0)

        release = self.owner.release_event(first)
        self.assertFalse(release.retired_work)
        self.assertIs(project_outcome(first, release), ConsumerOutcome.RELEASED)
        self.assertIs(project_outcome(peer, release), peer)
        self.assertIsNone(self.owner.release_event(first))

        completed = self.owner.finish_event(work, Result.SUCCESS, "fixture", now=1)
        self.assertIs(project_outcome(first, completed), first)
        peer_outcome = project_outcome(peer, completed)
        self.assertIs(peer_outcome, ConsumerOutcome.COMPLETED_WITH_SUCCESS)
        self.assertIs(peer_outcome.knowledge, Result.SUCCESS)

    def test_individual_exhaustion_is_atomic_and_has_no_knowledge(self):
        interest = self.subscribe("app-a")
        event = self.owner.release_event(interest, wait_exhausted=True)
        self.assertTrue(event.retired_work)
        outcome = project_outcome(interest, event)
        self.assertIs(outcome, ConsumerOutcome.INTEREST_WAIT_EXHAUSTED)
        self.assertIsNone(outcome.knowledge)
        self.assertIs(project_outcome(outcome, event), outcome)
        self.assertEqual(self.owner.history, ())

    def test_shared_exhaustion_addresses_interests_present_at_owner_event(self):
        released = self.subscribe("app-a")
        peer = self.subscribe("app-b")
        self.owner.release_event(released)
        replacement = self.subscribe("app-a")

        expiry, = self.owner.expire_pending_events(now=self.owner.wait_limit)
        for interest in (peer, replacement):
            with self.subTest(interest=interest.app):
                outcome = project_outcome(interest, expiry)
                self.assertIs(outcome, ConsumerOutcome.WORK_WAIT_EXHAUSTED)
                self.assertIsNone(outcome.knowledge)
        self.assertEqual(released, replacement)
        self.assertIsNot(released, replacement)
        self.assertIs(project_outcome(released, expiry), released)
        self.assertEqual(self.owner.history, ())

    def test_cancel_projects_cancellation_even_when_last_interest_retires_work(self):
        interest = self.subscribe("app-a")
        work = self.owner.dispatch(now=0)
        event = self.owner.cancel_event(work, "app-a")
        self.assertTrue(event.retired_work)
        outcome = project_outcome(interest, event)
        self.assertIs(outcome, ConsumerOutcome.CANCELLED)
        self.assertIsNone(outcome.knowledge)
        self.assertIsNone(self.owner.cancel_event(work, "app-a"))
        self.assertIsNone(self.owner.finish_event(work, Result.SUCCESS, "fixture", now=1))
        self.assertEqual(self.owner.history, ())

    def test_only_accepted_completion_projects_knowledge(self):
        for result in Result:
            with self.subTest(result=result):
                interest = self.subscribe("app-a", individual=True)
                work = interest.work
                self.assertIsNone(self.owner.finish_event(work, result, "fixture", now=0))
                self.assertIs(self.owner.dispatch(now=0), work)
                event = self.owner.finish_event(work, result, "fixture", now=0)
                outcome = project_outcome(interest, event)
                expected = {
                    Result.SUCCESS: ConsumerOutcome.COMPLETED_WITH_SUCCESS,
                    Result.FAILURE: ConsumerOutcome.COMPLETED_WITH_FAILURE,
                }.get(result, ConsumerOutcome.COMPLETED_WITHOUT_KNOWLEDGE)
                self.assertIs(outcome, expected)
                knowledge = result if result in (Result.SUCCESS, Result.FAILURE) else None
                self.assertIs(outcome.knowledge, knowledge)
                self.assertIsNone(self.owner.finish_event(work, result, "fixture", now=0))
                self.assertIs(project_outcome(outcome, event), outcome)

    def test_late_event_and_value_equal_forgery_cannot_complete_current_wait(self):
        old = self.subscribe("app-a")
        self.assertIs(self.owner.dispatch(now=0), old.work)
        self.owner.release_event(old)
        peer = self.subscribe("app-b")
        self.assertIs(self.owner.dispatch(now=0), peer.work)
        first = self.subscribe("app-a")
        self.owner.release_event(first)
        current = self.subscribe("app-a")
        self.assertEqual(first, current)
        self.assertIsNot(first, current)
        self.assertIsNone(self.owner.release_event(first, wait_exhausted=True))
        self.assertIsNone(self.owner.finish_event(old.work, Result.SUCCESS, "fixture", now=1))

        event = self.owner.finish_event(peer.work, Result.SUCCESS, "fixture", now=1)
        self.assertIs(project_outcome(first, event), first)
        clone = replace(current)
        self.assertIs(project_outcome(clone, event), clone)
        self.owner.select([PROFILE])
        next_generation = self.subscribe("app-a")
        self.assertIs(project_outcome(next_generation, event), next_generation)
        self.assertIs(project_outcome(current, event), ConsumerOutcome.COMPLETED_WITH_SUCCESS)

    def test_unknown_reason_or_result_leaves_wait_open(self):
        interest = self.subscribe("app-a")
        self.assertIs(project_outcome(interest, None), interest)
        event = self.owner.release_event(interest)
        self.assertIs(project_outcome(interest, replace(event, reason="unrecognized")), interest)
        self.assertIs(project_outcome(interest, replace(event, reason=[])), interest)
        self.assertIs(project_outcome(interest, object()), interest)

        interest = self.subscribe("app-a")
        work = self.owner.dispatch(now=0)
        completion = self.owner.finish_event(work, Result.SUCCESS, "fixture", now=0)
        self.assertIs(project_outcome(interest, replace(completion, result="success")), interest)
        self.assertIs(project_outcome(interest, replace(completion, result="unrecognized")), interest)
