"""Оракулы H01. Все входы состоят из фиктивных маркеров."""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dpi_change_research import DpiChange, ProfileChanges


class DpiChangeResearchTest(unittest.TestCase):
    def setUp(self):
        self.journal = ProfileChanges()

    def changes(self, signature):
        return self.journal.project_changes(signature)["changes"]

    def test_h01_01_keeps_newest_100_per_profile(self):
        # Соседний профиль заполняется вперемешку. Поздняя запись со старым временем
        # должна проиграть уже сохранённым событиям.
        for at in range(1, 102):
            self.journal.record(11, DpiChange(at, at, 2, 3))
            self.journal.record(29, DpiChange(at, at + 1000, 3, 2))
            if at == 100:
                self.assertEqual(len(self.changes(11)), 100)
                self.assertEqual(len(self.changes(29)), 100)
        self.journal.record(11, DpiChange(0, 900, 2, 3))

        self.assertEqual([row["fact"] for row in self.changes(11)], list(range(101, 1, -1)))
        self.assertEqual([row["fact"] for row in self.changes(29)], list(range(1101, 1001, -1)))

    def test_h01_02_breaks_time_ties_by_latest_acceptance_at_limit(self):
        for fact in range(100):
            self.journal.record(11, DpiChange(5, fact, 2, 3))
        self.journal.record(11, DpiChange(6, 100, 2, 3))
        self.journal.record(11, DpiChange(5, 101, 2, 3))

        self.assertEqual(
            [row["fact"] for row in self.changes(11)],
            [100, 101, *range(99, 1, -1)],
        )

    def test_h01_03_switches_profile_and_keeps_prior_facts_and_history(self):
        self.journal.add_profile(11, (19, 31))
        self.journal.record(11, DpiChange(5, 19, 2, 3))
        old_profile = self.journal.profile(11)
        old_projection = self.journal.project_changes(11)
        self.assertIsNone(self.journal.profile(29))
        self.assertEqual(self.journal.project_changes(29), {"changes": []})
        self.assertIsNone(self.journal.profile(29))

        self.journal.record(29, DpiChange(5, 19, 4, 5))
        self.assertEqual(self.journal.profile(29).facts, ())
        self.assertEqual(self.journal.profile(11), old_profile)
        self.assertEqual(self.journal.profile(11).facts, (19, 31))
        self.assertEqual(self.journal.project_changes(11), old_projection)
        self.assertEqual([row["signature"] for row in self.changes(29)], [29])

        self.journal.record(11, DpiChange(7, 31, 3, 2))
        self.assertEqual([row["fact"] for row in self.changes(11)], [31, 19])
        self.assertEqual([row["fact"] for row in old_projection["changes"]], [19])
        self.assertEqual([row["after"] for row in self.changes(29)], [5])

    def test_h01_04_projects_only_json_scalars_and_rejects_extra_inputs(self):
        change = DpiChange(5, 19, 2, 3)
        self.journal.record(11, change)
        expected = {"changes": [{"at": 5, "signature": 11, "fact": 19, "before": 2, "after": 3}]}
        projection = self.journal.project_changes(11)
        self.assertEqual(json.loads(json.dumps(projection)), expected)
        projection["changes"][0]["fact"] = 0

        for field in ("at", "fact", "before", "after"):
            for value in ("synthetic-app-marker", b"synthetic-payload", {"x": 1}, True):
                fields = dict(at=5, fact=19, before=2, after=3)
                fields[field] = value
                with self.subTest(field=field, value=value):
                    with self.assertRaises(ValueError):
                        DpiChange(**fields)
        with self.assertRaises(TypeError):
            DpiChange(5, 19, 2, 3, app_id=7)
        with self.assertRaises(TypeError):
            DpiChange(5, 19, 2, 3, payload=b"synthetic-payload")
        with self.assertRaises(TypeError):
            self.journal.record(11, {"fact": 19, "app_id": 7})
        with self.assertRaises(ValueError):
            self.journal.record("synthetic-app-marker", change)
        self.assertEqual(self.journal.project_changes(11), expected)

    def test_h01_05_bounds_integers_for_json(self):
        highest = 9_007_199_254_740_991
        self.journal.record(highest, DpiChange(highest, highest, 0, highest))
        projection = self.journal.project_changes(highest)
        self.assertEqual(json.loads(json.dumps(projection)), projection)
        self.assertEqual(projection["changes"][0]["fact"], highest)

        for value in (-1, highest + 1, 10**4300):
            with self.assertRaises(ValueError):
                DpiChange(5, value, 2, 3)
            with self.assertRaises(ValueError):
                self.journal.record(value, DpiChange(5, 19, 2, 3))
