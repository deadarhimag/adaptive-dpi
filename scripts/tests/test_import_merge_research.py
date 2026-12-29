"""Проверки B04 на непрозрачных синтетических данных."""

import random
import unittest
from dataclasses import replace

from scripts.import_merge_research import (
    Decision,
    Fact,
    FactKey,
    IncomingFact,
    LocalFact,
    LocalMeasure,
    Measure,
    Observation,
    Operation,
    Reason,
    Result,
    Snapshot,
    SourceObservation,
    UserArea,
    UserEntry,
    UserKey,
    plan_import,
)


KEY = FactKey("n0", "m0", "s0", "p0")
OP = Operation("o0", "p0")
MEASURE = Measure("n0", "k0", (OP,))
CONSENT = UserKey(UserArea.EXTERNAL_CONSENT, "u0")
CONSENT_SETTING = UserKey(UserArea.SETTING, "u1")


def incoming(source, *, key=KEY, at=10, support=2, opposition=1):
    return IncomingFact(key, SourceObservation(source, Observation(support, opposition, at)))


def plan(state=Snapshot(), records=()):
    return plan_import(
        state, records,
        supported_operations=frozenset({"o0", "o1"}),
        local_consent_keys=frozenset({CONSENT_SETTING}),
    )


class ImportMergeTest(unittest.TestCase):
    def test_distinct_sources_merge_and_replay_does_not_count_twice(self):
        local = LocalFact(Observation(5, 0, 6), confirmed_at=6)
        state = Snapshot(facts=(Fact(KEY, local),))
        first = incoming("a", at=8)
        second = incoming("b", at=8)
        result = plan(state, (first, first, second))
        self.assertEqual(
            result.decisions,
            (Decision(1, Result.MERGED, Reason.NEW_SOURCE),
             Decision(2, Result.UNCHANGED, Reason.REPEATED_SOURCE),
             Decision(3, Result.MERGED, Reason.NEW_SOURCE)),
        )
        (fact,) = result.snapshot.facts
        self.assertEqual(fact.imported, (first.evidence, second.evidence))
        self.assertEqual(fact.local, local)
        self.assertEqual(fact.latest_observed_at, 8)
        self.assertEqual(sum(e.observation.support for e in fact.imported), 4)
        replay = plan(result.snapshot, (second, first, second))
        self.assertEqual(replay.snapshot, result.snapshot)
        self.assertEqual(replay.count(Result.ADDED), 0)
        self.assertEqual(replay.count(Result.UNCHANGED), 3)

    def test_conflicting_params_are_a_separate_unconfirmed_hypothesis(self):
        local = LocalFact(Observation(4, 0, 20), confirmed_at=20)
        state = Snapshot(facts=(Fact(KEY, local),))
        other = replace(KEY, parameters="p1")
        variants = (other, replace(KEY, signature="n1"), replace(KEY, mechanism="m1"),
                    replace(KEY, scope="s1"))
        records = tuple(incoming("a", key=key) for key in variants)
        result = plan(state, records)
        self.assertEqual(tuple(d.reason for d in result.decisions),
                         (Reason.COMPETING_HYPOTHESIS,) + (Reason.NEW_FACT,) * 3)
        self.assertEqual(result.snapshot.facts, state.facts + tuple(
            Fact(row.key, None, (row.evidence,)) for row in records
        ))
        self.assertEqual(state.facts[0].latest_observed_at, 20)

        second = plan(records=(records[0], incoming("a")))
        self.assertEqual(second.decisions[1].reason, Reason.COMPETING_HYPOTHESIS)
        self.assertEqual(second.snapshot.facts[1].local, None)
        self.assertEqual(second.count(Result.ADDED), 2)

    def test_revised_source_replaces_whole_observation_and_flags_same_date_conflict(self):
        older = incoming("a", at=8, support=7, opposition=1)
        latest = incoming("a", at=12, support=2, opposition=4)
        conflict = incoming("a", at=12, support=3, opposition=0)
        local = LocalFact(Observation(8, 0, 20), confirmed_at=20)
        state = Snapshot(facts=(Fact(KEY, local, (older.evidence,)),))
        result = plan(state, (latest, older, conflict, latest))
        self.assertEqual(
            result.decisions,
            (Decision(1, Result.MERGED, Reason.UPDATED_SOURCE),
             Decision(2, Result.UNCHANGED, Reason.OLDER_SOURCE),
             Decision(3, Result.REJECTED, Reason.SOURCE_COLLISION),
             Decision(4, Result.UNCHANGED, Reason.REPEATED_SOURCE)),
        )
        self.assertEqual(result.snapshot.facts, (Fact(KEY, local, (latest.evidence,)),))
        self.assertEqual(result.snapshot.facts[0].latest_observed_at, 20)

    def test_measures_are_candidates_and_capability_failure_rejects_one_record(self):
        saved = LocalMeasure(MEASURE, active=True)
        state = Snapshot(local_measures=(saved,))
        other = replace(MEASURE, operations=(OP, Operation("o1", "p1")))
        reversed_ops = replace(other, operations=tuple(reversed(other.operations)))
        other_parameters = replace(MEASURE, operations=(replace(OP, parameters="p1"),))
        other_profile = replace(MEASURE, signature="n1")
        other_key = replace(MEASURE, dpi_key="k1")
        bad = replace(other, operations=(Operation("o9", "p4"), OP, Operation("o9", "p5")))
        batch = (MEASURE, bad, other, other, reversed_ops, other_parameters, other_profile, other_key)
        result = plan(state, batch)

        self.assertEqual(result.snapshot.local_measures, (saved,))
        self.assertEqual(result.snapshot.imported_measures,
                         (other, reversed_ops, other_parameters, other_profile, other_key))
        self.assertEqual(result.decisions[1], Decision(
            2, Result.REJECTED, Reason.UNSUPPORTED_OPERATIONS, unsupported_operations=("o9",),
        ))
        self.assertEqual(result.decisions[0], Decision(1, Result.UNCHANGED, Reason.KNOWN_MEASURE))
        self.assertEqual(result.decisions[3], Decision(4, Result.UNCHANGED, Reason.KNOWN_MEASURE))
        self.assertEqual(result.count(Result.ADDED), 5)
        self.assertEqual(plan(result.snapshot, batch).snapshot, result.snapshot)

    def test_local_user_values_win_in_all_sections(self):
        keys = [UserKey(area, "u2") for area in UserArea if area != UserArea.EXTERNAL_CONSENT]
        local = tuple(UserEntry(key, "v0") for key in keys)
        records = tuple(UserEntry(key, "v1") for key in keys)
        new = UserEntry(UserKey(UserArea.APP_RULE, "u3"), "v1")
        same_key_different_section = UserEntry(UserKey(UserArea.OVERRIDE, "u3"), "v2")

        result = plan(Snapshot(user_entries=local), records + local + (new, same_key_different_section))
        self.assertEqual(result.snapshot.user_entries, local + (new, same_key_different_section))
        for index, decision in enumerate(result.decisions[:len(keys)], start=1):
            self.assertEqual(decision, Decision(index, Result.REJECTED, Reason.LOCAL_VALUE_KEPT, "v0", "v1"))
        self.assertEqual(result.count(Result.UNCHANGED), len(keys))
        self.assertEqual(result.count(Result.ADDED), 2)

    def test_two_imported_user_values_do_not_overwrite_each_other(self):
        key = UserKey(UserArea.OVERRIDE, "u3")
        first = UserEntry(key, "v0")
        later = UserEntry(key, "v1")
        result = plan(records=(first, later, first))
        self.assertEqual(result.snapshot.user_entries, (first,))
        self.assertEqual(result.decisions[1],
                         Decision(2, Result.REJECTED, Reason.EARLIER_IMPORT_VALUE_KEPT, "v0", "v1"))
        replay = plan(result.snapshot, (later, first))
        self.assertEqual(replay.snapshot, result.snapshot)
        self.assertEqual(replay.count(Result.ADDED), 0)

    def test_external_consents_cannot_be_added_or_overwritten(self):
        local = UserEntry(CONSENT, "v0")
        state = Snapshot(user_entries=(local,))
        result = plan(state, (UserEntry(CONSENT, "v1"), UserEntry(CONSENT_SETTING, "v2")))
        self.assertEqual(result.snapshot, state)
        self.assertEqual(result.decisions, (
            Decision(1, Result.REJECTED, Reason.LOCAL_CONSENT_ONLY),
            Decision(2, Result.REJECTED, Reason.LOCAL_CONSENT_ONLY),
        ))
        self.assertEqual(plan(records=(local,)).snapshot.user_entries, ())

    def test_preview_is_pure_and_counts_account_for_every_record(self):
        agreeing = incoming("a")
        state = Snapshot()
        records = [agreeing, incoming("b"), agreeing, UserEntry(CONSENT, "v1")]
        before = records.copy()
        self.assertEqual(plan(state), plan(state, ()))
        result = plan(state, iter(records))
        self.assertEqual(records, before)
        self.assertEqual(state, Snapshot())
        self.assertEqual(result, plan(state, records))
        self.assertEqual(tuple(result.count(status) for status in Result), (1, 1, 1, 1))
        self.assertEqual(tuple(d.record for d in result.decisions), (1, 2, 3, 4))
        self.assertIsNone(result.snapshot.facts[0].local)
        self.assertEqual(result.snapshot.local_measures, ())

    def test_generated_replays_match_latest_observation_per_key_and_source(self):
        rng = random.Random(39104)
        inputs = [incoming(f"a{source}", key=replace(KEY, parameters=f"p{parameter}"),
                           at=date, support=rng.randrange(10), opposition=rng.randrange(10))
                  for parameter in range(4) for source in range(5) for date in range(1, 8)]
        expected = {
            (row.key, row.evidence.source): row.evidence.observation
            for row in inputs if row.evidence.observation.observed_at == 7
        }

        for trial in range(32):
            with self.subTest(trial=trial):
                replay = inputs + rng.choices(inputs, k=60)
                rng.shuffle(replay)
                first = plan(records=replay)
                actual = {(fact.key, entry.source): entry.observation
                          for fact in first.snapshot.facts for entry in fact.imported}
                self.assertEqual(actual, expected)
                self.assertEqual(sum(len(fact.imported) for fact in first.snapshot.facts), len(expected))
                self.assertEqual(first.count(Result.ADDED), 4)
                self.assertEqual(first.count(Result.REJECTED), 0)
                self.assertTrue(all(fact.latest_observed_at == 7 for fact in first.snapshot.facts))

                rng.shuffle(replay)
                again = plan(first.snapshot, replay)
                self.assertEqual(again.snapshot, first.snapshot)
                self.assertEqual(again.count(Result.UNCHANGED), len(replay))


if __name__ == "__main__":
    unittest.main()
