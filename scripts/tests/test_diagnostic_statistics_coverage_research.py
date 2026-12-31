"""Независимые ожидаемые ответы для отметок S14."""

import random
import unittest

from diagnostic_statistics_coverage_research import OwnerCalendarSpan, Source, calendar_coverage
from diagnostic_statistics_research import MAX_COUNTER, Quality, SealedWindow


def wire_span(start, end, observation="UNKNOWN", obs_source=None, history="UNKNOWN", hist_source=None):
    return {
        "startUtcHour": start,
        "endUtcHourExclusive": end,
        "observation": observation,
        "observationSource": obs_source,
        "history": history,
        "historySource": hist_source,
    }


class CalendarCoverageTest(unittest.TestCase):
    def assert_spans(self, start, end, marks, expected):
        self.assertEqual(calendar_coverage(start, end, marks), {"calendarCoverageSpans": expected})

    def test_s14_01_distinguishes_clear_gap_uncovered_and_unproven(self):
        cases = (
            (Source.EXPLICIT_CLEAR, wire_span(10, 11, history="REMOVED", hist_source="explicit-clear")),
            (Source.SEQUENCE_GAP, wire_span(10, 11, "PARTIAL", "sequence-gap")),
            (Source.UNCOVERED_PERIOD, wire_span(10, 11, "UNKNOWN", "uncovered-period")),
        )
        for source, expected in cases:
            with self.subTest(source=source):
                self.assert_spans(10, 11, (OwnerCalendarSpan(10, 11, source),), [expected])
        self.assertEqual(calendar_coverage(10, 11), {"calendarCoverageSpans": [wire_span(10, 11)]})

    def test_s14_02_same_hour_new_observation_preserves_clear(self):
        marks = (
            OwnerCalendarSpan(23, 24, Source.EXPLICIT_CLEAR),
            OwnerCalendarSpan(24, 25, Source.EXPLICIT_PARTIAL_CLEAR),
            OwnerCalendarSpan(24, 26, Source.CONTINUOUS_OBSERVATION),
            OwnerCalendarSpan(25, 26, Source.RETAINED_HISTORY),
        )
        self.assert_spans(23, 26, marks, [
            wire_span(23, 24, history="REMOVED", hist_source="explicit-clear"),
            wire_span(24, 25, "FULL", "continuous-observation", "PARTIALLY_REMOVED", "explicit-partial-clear"),
            wire_span(25, 26, "FULL", "continuous-observation", "NO_REMOVAL", "retained-history"),
        ])

    def test_s14_03_clips_partition_and_ignores_exact_touches(self):
        marks = (
            OwnerCalendarSpan(18, 19, Source.SEQUENCE_GAP),
            OwnerCalendarSpan(19, 22, Source.CONTINUOUS_OBSERVATION),
            OwnerCalendarSpan(20, 25, Source.RETAINED_HISTORY),
            OwnerCalendarSpan(23, 27, Source.UNCOVERED_PERIOD),
            OwnerCalendarSpan(26, 28, Source.EXPLICIT_CLEAR),
        )
        self.assert_spans(19, 26, marks, [
            wire_span(19, 20, "FULL", "continuous-observation"),
            wire_span(20, 22, "FULL", "continuous-observation", "NO_REMOVAL", "retained-history"),
            wire_span(22, 23, history="NO_REMOVAL", hist_source="retained-history"),
            wire_span(23, 25, "UNKNOWN", "uncovered-period", "NO_REMOVAL", "retained-history"),
            wire_span(25, 26, "UNKNOWN", "uncovered-period"),
        ])

    def test_s14_04_rejects_overlap_duplicate_and_out_of_order_on_each_axis(self):
        for first, second in (
            (Source.CONTINUOUS_OBSERVATION, Source.SEQUENCE_GAP),
            (Source.RETAINED_HISTORY, Source.EXPLICIT_CLEAR),
        ):
            for start, end in ((6, 8), (5, 7), (1, 2)):
                with self.subTest(first=first, start=start, end=end):
                    marks = (OwnerCalendarSpan(5, 7, first), OwnerCalendarSpan(start, end, second))
                    with self.assertRaisesRegex(ValueError, "overlapping or unordered"):
                        calendar_coverage(10, 11, marks)

    def test_s14_05_rejects_legacy_boundary_raw_mark_and_sealed_window(self):
        for other in (
            {"availableFromUtcHour": 11},
            {"startUtcHour": 10, "endUtcHourExclusive": 11, "source": "explicit-clear"},
            SealedWindow(1, 1, 10, Quality(1, 0, False), ()),
        ):
            with self.subTest(kind=type(other)):
                with self.assertRaisesRegex(ValueError, "expected an owner calendar span"):
                    calendar_coverage(10, 11, (other,))
        with self.assertRaisesRegex(ValueError, "invalid calendar source"):
            OwnerCalendarSpan(10, 11, "explicit-clear")
        self.assert_spans(10, 11, (), [wire_span(10, 11)])

    def test_s14_06_validates_half_open_utc_limits_without_expanding_hours(self):
        for start, end in ((0, 0), (12, 11), (-1, 1), (False, 1), (1, 2.0), (0, MAX_COUNTER + 1)):
            with self.subTest(start=start, end=end):
                with self.assertRaisesRegex(ValueError, "invalid UTC interval"):
                    calendar_coverage(start, end)
                with self.assertRaisesRegex(ValueError, "invalid UTC interval"):
                    OwnerCalendarSpan(start, end, Source.EXPLICIT_CLEAR)
        self.assert_spans(0, MAX_COUNTER, (OwnerCalendarSpan(23, 24, Source.UNCOVERED_PERIOD),), [
            wire_span(0, 23),
            wire_span(23, 24, "UNKNOWN", "uncovered-period"),
            wire_span(24, MAX_COUNTER),
        ])

    def test_s14_07_partition_matches_independent_hour_oracle(self):
        generator = random.Random(14)
        cases = (
            {
                Source.CONTINUOUS_OBSERVATION: ("FULL", "continuous-observation"),
                Source.SEQUENCE_GAP: ("PARTIAL", "sequence-gap"),
                Source.UNCOVERED_PERIOD: ("UNKNOWN", "uncovered-period"),
            },
            {
                Source.EXPLICIT_CLEAR: ("REMOVED", "explicit-clear"),
                Source.EXPLICIT_PARTIAL_CLEAR: ("PARTIALLY_REMOVED", "explicit-partial-clear"),
                Source.RETAINED_HISTORY: ("NO_REMOVAL", "retained-history"),
            },
        )
        for sample in range(100):
            marks = []
            expected_axes = []
            for mapping in cases:
                expected = [("UNKNOWN", None)] * 29
                edge = 0
                while edge < 29:
                    left = edge + generator.randrange(4)
                    edge = min(29, left + generator.randrange(1, 6))
                    if left < edge:
                        source = generator.choice(tuple(mapping))
                        marks.append(OwnerCalendarSpan(left, edge, source))
                        expected[left:edge] = [mapping[source]] * (edge - left)
                expected_axes.append(expected)
            start, end = sorted(generator.sample(range(30), 2))
            spans = calendar_coverage(start, end, marks)["calendarCoverageSpans"]
            with self.subTest(sample=sample, start=start, end=end):
                cursor = start
                actual = []
                for item in spans:
                    left, right = item["startUtcHour"], item["endUtcHourExclusive"]
                    self.assertEqual(left, cursor)
                    self.assertLess(left, right)
                    self.assertLessEqual(right, end)
                    actual.extend(
                        [((item["observation"], item["observationSource"]), (item["history"], item["historySource"]))]
                        * (right - left)
                    )
                    cursor = right
                self.assertEqual(cursor, end)
                self.assertEqual(actual, list(zip(*(axis[start:end] for axis in expected_axes))))


if __name__ == "__main__":
    unittest.main()
