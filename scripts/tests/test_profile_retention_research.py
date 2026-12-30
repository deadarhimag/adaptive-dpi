"""Оракулы P05 на случайных локальных ID с фиксированными seed."""

import json
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import unittest

from scripts.profile_retention_research import Key, LimitExceeded, Profile, Snapshot, select_for_write


NOW = 1_798_500_000_000
BEFORE_30_DAYS = NOW - 2_592_000_000


def encoded(snapshot):
    metadata = [
        [p.profile_id, p.last_seen_ms, [[k.key_id, k.state, k.last_seen_ms] for k in p.keys]]
        for p in snapshot.profiles
    ]
    return json.dumps(metadata, separators=(",", ":")).encode("utf-8") + snapshot.user_decisions


def measure(snapshot):
    return len(encoded(snapshot)) + 37  # Синтетический объём остальных файлов.


class ProfileRetentionTest(unittest.TestCase):
    def setUp(self):
        self.random = Random(3405)
        self.decisions = self.random.randbytes(57)

    def id(self):
        return self.random.randbytes(12).hex()

    def key(self, state="Protected", seen=NOW):
        return Key(self.id(), state, seen)

    def profile(self, seen=NOW, keys=()):
        return Profile(self.id(), seen, tuple(keys))

    def select(self, profiles, *, current=None, max_bytes=2_000_000, measure_bytes=measure):
        return select_for_write(
            Snapshot(tuple(profiles), self.decisions),
            current_profile_id=current.profile_id if current else None,
            now_ms=NOW,
            max_bytes=max_bytes,
            measure_bytes=measure_bytes,
        )

    def test_p05_01_key_limit_is_inclusive_and_per_profile(self):
        a = self.profile(keys=[self.key() for _ in range(500)])
        first_to_evict = self.key("Unknown", NOW - 1)
        b = self.profile(keys=(first_to_evict, *a.keys))
        selected = self.select([a, b], current=b)
        self.assertEqual(selected.profiles, (a, Profile(b.profile_id, NOW, a.keys)))

    def test_p05_02_all_pairs_in_documented_key_tiers(self):
        body = [self.key() for _ in range(499)]
        for weaker, stronger in (
            ("Ok", "NotLocal"), ("Unknown", "NotLocal"), ("Ok", "Protected"),
            ("Unknown", "Protected"), ("NotLocal", "Protected"),
        ):
            with self.subTest(weaker=weaker, stronger=stronger):
                drop = self.key(weaker, NOW)
                keep = self.key(stronger, NOW - 100)
                keys = [*body, drop, keep]
                self.random.shuffle(keys)
                selected, = self.select([self.profile(keys=keys)]).profiles
                self.assertEqual(selected.keys, tuple(k for k in keys if k != drop))

    def test_p05_03_oldest_within_each_tier_and_stable_tie(self):
        for older_state, newer_state in (
            ("Ok", "Unknown"), ("Unknown", "Ok"),
            ("NotLocal", "NotLocal"), ("Protected", "Protected"),
        ):
            for tied in (False, True):
                with self.subTest(older=older_state, newer=newer_state, tied=tied):
                    body = [self.key() for _ in range(499)]
                    first_id, second_id = sorted((self.id(), self.id()))
                    drop = Key(first_id, older_state, NOW - (1 if tied else 2))
                    keep = Key(second_id, newer_state, NOW - 1)
                    if not tied:
                        drop = Key(second_id, older_state, NOW - 2)
                        keep = Key(first_id, newer_state, NOW - 1)
                    a = self.profile(keys=(*body, keep, drop))
                    b = Profile(a.profile_id, NOW, tuple(reversed(a.keys)))
                    for profile in (a, b):
                        selected, = self.select([profile]).profiles
                        self.assertEqual(selected.keys, tuple(k for k in profile.keys if k != drop))

    def test_p05_04_cutoff_is_inclusive_and_current_survives(self):
        old = self.profile(BEFORE_30_DAYS - 1, [self.key()])
        boundary = self.profile(BEFORE_30_DAYS, [self.key()])
        newer = self.profile(BEFORE_30_DAYS + 1, [self.key()])
        current = self.profile(BEFORE_30_DAYS - 2, [self.key()])
        selected = self.select([boundary, current, newer, old], current=current)
        self.assertEqual(selected, Snapshot((current, newer), self.decisions))

    def test_p05_05_profile_limit_inclusive_and_oldest_whole_profile(self):
        current = self.profile(NOW - 100)
        older = self.profile(NOW - 99, [self.key("Protected")])
        newer = [self.profile(NOW - i, [self.key("Unknown")]) for i in range(19)]
        under_limit = self.select([*newer, current], current=current)
        self.assertEqual(under_limit.profiles, (*newer, current))
        inputs = [*newer, current, older]
        self.random.shuffle(inputs)
        selected = self.select(inputs, current=current)
        self.assertEqual(selected.profiles, tuple(p for p in inputs if p != older))
        self.assertEqual(selected.user_decisions, self.decisions)

    def test_p05_06_equal_profile_dates_break_ties_by_id(self):
        others = [self.profile(NOW - 100), self.profile(NOW - 100)]
        drop = min(others, key=lambda p: p.profile_id)
        newer = [self.profile() for _ in range(19)]
        for inputs in ([*others, *newer], [*newer, *reversed(others)]):
            selected = self.select(inputs)
            self.assertEqual(selected.profiles, tuple(p for p in inputs if p != drop))

    def test_p05_07_byte_edges_for_both_interpretations_of_mb(self):
        oldest = self.profile(NOW - 20, [self.key()])
        current = self.profile(NOW - 30, [self.key()])
        newer = self.profile(NOW - 10, [self.key("Unknown")])
        profiles = (newer, current, oldest)
        for limit in (2_000_000, 2_097_152):
            for surplus in (-1, 0, 1):
                with self.subTest(limit=limit, surplus=surplus):
                    amount = limit - measure(Snapshot(profiles, b"")) + surplus
                    self.decisions = self.random.randbytes(amount)
                    selected = self.select(profiles, current=current, max_bytes=limit)
                    expected = profiles if surplus <= 0 else (newer, current)
                    self.assertEqual(selected, Snapshot(expected, self.decisions))
                    self.assertLessEqual(measure(selected), limit)

    def test_p05_08_expiry_then_key_count_then_whole_profiles_while_over_bytes(self):
        current = self.profile(BEFORE_30_DAYS - 1, [self.key() for _ in range(500)])
        expired = self.profile(BEFORE_30_DAYS)
        older = self.profile(NOW - 100, [self.key()])
        second_oldest = self.profile(NOW - 99, [self.key()])
        third_oldest = self.profile(NOW - 98, [self.key()])
        newest = [
            self.profile(NOW - 10, [self.key("Ok", NOW - 1), *current.keys])
            for _ in range(18)
        ]
        fixed_newest = tuple(Profile(p.profile_id, p.last_seen_ms, current.keys) for p in newest)
        expected = Snapshot((current, *fixed_newest), self.decisions)
        limit = measure(expected)
        measured = []

        def observe(snapshot):
            measured.append(tuple(p.profile_id for p in snapshot.profiles))
            return measure(snapshot)

        inputs = (current, expired, third_oldest, second_oldest, older, *newest)
        result = self.select(inputs, current=current, max_bytes=limit, measure_bytes=observe)
        self.assertEqual(result, expected)
        self.assertEqual(measured, [
            (current.profile_id, third_oldest.profile_id, *(p.profile_id for p in newest)),
            (current.profile_id, *(p.profile_id for p in newest)),
        ])
        self.assertEqual(self.select(
            result.profiles, current=current, max_bytes=limit,
        ), result)

    def test_p05_09_rejected_write_cannot_change_existing_bytes(self):
        old = self.profile(NOW - 10, [self.key()])
        current = self.profile(NOW, [self.key()])
        proposed = Snapshot((old, current), self.decisions)
        initial = encoded(Snapshot((old,), b"saved"))
        limit = measure(Snapshot((current,), self.decisions)) - 1
        visited = []

        def observe(snapshot):
            visited.append(snapshot)
            return measure(snapshot)

        with TemporaryDirectory() as directory:
            saved = Path(directory) / "snapshot"
            saved.write_bytes(initial)
            with self.assertRaisesRegex(LimitExceeded, "Общий размер"):
                saved.write_bytes(encoded(self.select(
                    proposed.profiles, current=current, max_bytes=limit, measure_bytes=observe,
                )))
            self.assertEqual(saved.read_bytes(), initial)
        self.assertEqual(visited, [proposed, Snapshot((current,), self.decisions)])
        self.assertEqual(proposed, Snapshot((old, current), self.decisions))
        with self.assertRaises(LimitExceeded):
            self.select([old], max_bytes=measure(Snapshot((), self.decisions)) - 1)

    def test_p05_10_no_invented_rank_for_unspecified_states(self):
        unspecified = ("Suspect", "Queued", "Diagnosing", "Candidate", "Degraded", "Unsolved")
        for state in unspecified:
            with self.subTest(state=state):
                unresolved = self.profile(NOW - 1, [self.key(state) for _ in range(501)])
                with self.assertRaisesRegex(LimitExceeded, "числом ключей"):
                    self.select([unresolved], current=unresolved)
                known = self.key("Ok")
                mixed = self.profile(keys=(*unresolved.keys[:500], known))
                selected, = self.select([mixed], current=mixed).profiles
                self.assertEqual(selected.keys, unresolved.keys[:500])
                # При общем пределе такой профиль остаётся кандидатом на удаление целиком.
                current = self.profile()
                limit = measure(Snapshot((current,), self.decisions))
                selected = self.select([unresolved, current], current=current, max_bytes=limit)
                self.assertEqual(selected.profiles, (current,))

    def test_p05_11_no_further_key_eviction_under_byte_pressure(self):
        current = self.profile(keys=[self.key("Ok")])
        empty_size = measure(Snapshot((Profile(current.profile_id, NOW),), self.decisions))
        with self.assertRaises(LimitExceeded):
            self.select([current], current=current, max_bytes=empty_size)

    def test_p05_12_invalid_identity_or_size_refuses_selection(self):
        a = self.profile()
        duplicate = self.key()
        with self.assertRaisesRegex(ValueError, "ID профиля"):
            self.select([a, a])
        with self.assertRaisesRegex(ValueError, "ID ключа"):
            self.select([self.profile(keys=(duplicate, duplicate))])
        with self.assertRaisesRegex(ValueError, "Текущий профиль отсутствует"):
            self.select([], current=a)
        for bad in (-1, 0.1, False):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.select([a], measure_bytes=lambda snapshot: bad)
                with self.assertRaises(ValueError):
                    self.select([a], max_bytes=bad)

    def test_p05_13_import_candidate_uses_the_same_prewrite_limits(self):
        current = self.profile(keys=[self.key()])
        imported_excess = self.key("Ok")
        imported = self.profile(NOW - 1, [imported_excess, *(self.key() for _ in range(500))])
        merged = Snapshot((current, imported), self.decisions)
        result = select_for_write(
            merged,
            current_profile_id=current.profile_id,
            now_ms=NOW,
            max_bytes=2_000_000,
            measure_bytes=measure,
        )
        self.assertEqual(result.profiles, (current, Profile(
            imported.profile_id, imported.last_seen_ms, imported.keys[1:],
        )))
        self.assertEqual(result.user_decisions, self.decisions)
        self.assertEqual(len(merged.profiles[1].keys), 501)