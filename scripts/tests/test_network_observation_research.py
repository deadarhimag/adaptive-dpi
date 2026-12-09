from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from network_observation_research import NetworkObservations


class NetworkObservationTest(unittest.TestCase):
    def test_selection_and_loss_do_not_reuse_dns_from_previous_observation(self):
        model = NetworkObservations()
        old = model.select("profile-a")
        self.assertTrue(model.update_link(old, {4}, ["192.0.2.53"]))
        self.assertEqual(model.observation.resolvers(4), ("192.0.2.53",))
        new = model.select("profile-b")
        self.assertIsNone(model.observation)
        self.assertFalse(model.update_link(old, {4}, ["192.0.2.99"]))
        self.assertFalse(model.lose(old))
        self.assertTrue(model.update_link(new, {6}, ["2001:db8::53"]))
        self.assertEqual(model.observation.resolvers(6), ("2001:db8::53",))
        self.assertTrue(model.lose(new))
        self.assertFalse(model.update_link(new, {4}, ["192.0.2.54"]))
        self.assertIsNone(model.observation)

    def test_reused_handle_is_still_a_new_generation(self):
        model = NetworkObservations()
        first = model.select("profile-a")
        second = model.select("profile-a")
        self.assertNotEqual(first, second)
        self.assertTrue(model.update_link(second, {6}, ["2001:db8::53"]))
        self.assertFalse(model.update_link(first, {4}, ["192.0.2.53"]))
        self.assertEqual(model.observation.generation, second)
        self.assertEqual(model.observation.resolvers(4), ())

    def test_dns_is_canonical_and_kept_separate_by_confirmed_family(self):
        model = NetworkObservations()
        token = model.select("profile-a")
        model.update_link(token, {4, 6}, ["2001:DB8::53", "192.0.2.53", "2001:db8::53"])
        current = model.observation
        self.assertEqual(current.resolvers(4), ("192.0.2.53",))
        self.assertEqual(current.resolvers(6), ("2001:db8::53",))
        model.update_link(token, {4}, ["2001:db8::53", "192.0.2.53"])
        self.assertEqual(model.observation.resolvers(6), ())
        self.assertEqual(current.resolvers(6), ("2001:db8::53",))

    def test_bad_observation_does_not_publish_partial_link_state(self):
        model = NetworkObservations()
        token = model.select("profile-a")
        model.update_link(token, {4}, ["192.0.2.53"])
        prior = model.observation
        with self.assertRaises(ValueError):
            model.update_link(token, {4, 7}, ["192.0.2.99"])
        with self.assertRaises(ValueError):
            model.update_link(token, {6}, ["2001:db8::53", "not-an-address"])
        self.assertIs(model.observation, prior)
