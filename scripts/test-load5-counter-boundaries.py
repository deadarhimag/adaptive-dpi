"""Синтетический оракул границ учёта. Вход — нормализованные доказательства одного окна.

C1Trace даёт идентичность снимка и агрегаты. Строки verified подтверждают работу
фикстуры, но не заменяют подтверждение владельца и сырую дельту операции.
"""

from copy import deepcopy
import unittest


def classify(window):
    """Требует полный порядок событий и положительные подтверждения атрибуции."""
    try:
        if window["lost"] is not False or window["closed"] is not True:
            return "UNKNOWN"
        run, session, owner = (window[key] for key in ("run", "session", "owner"))
        if not all(isinstance(key, str) and key for key in (run, session, owner)):
            return "UNKNOWN"
        width = window["event_count"]
        if type(width) is not int or width < 1:
            return "UNKNOWN"
        records = window["records"]
        if [row["seq"] for row in records] != list(range(1, width + 1)):
            return "UNKNOWN"
        if any((row["run"], row["session"]) != (run, session) for row in records):
            return "UNKNOWN"
        by_stage = {}
        for record in records:
            by_stage.setdefault(record["stage"], []).append(record)
        if by_stage.keys() != {"operation", "expectation", "raw", "offer", "publication", "read"}:
            return "UNKNOWN"
        operations = by_stage.pop("operation")
        ids = [row["id"] for row in operations]
        expected_ids = window["operation_ids"]
        if len(set(ids)) != len(ids) or set(ids) != set(expected_ids) or not ids:
            return "UNKNOWN"
        expectation, raw, offer, publication, read = [
            by_stage[stage][0] for stage in ("expectation", "raw", "offer", "publication", "read")
        ]
        if any(len(group) != 1 for group in by_stage.values()):
            return "UNKNOWN"
        if not max(row["seq"] for row in operations) < expectation["seq"] < raw["seq"] < offer["seq"]:
            return "UNKNOWN"
        if not offer["seq"] < publication["seq"] < read["seq"]:
            return "UNKNOWN"
        if any(row["owner"] != owner or row["confirmed_io"] is not True for row in operations):
            return "UNKNOWN"
        if raw["owner"] != owner or raw["exclusive_window"] is not True:
            return "UNKNOWN"
        sample = raw["sample"]
        if (type(sample) is not int or sample <= 0 or
                any(row["sample"] != sample for row in (offer, publication, read)) or
                publication["currentAtPostCheck"] is not True):
            return "UNKNOWN"

        def pair(row, key):
            count = row[key]
            if len(count) != 2 or any(type(n) is not int or n < 0 for n in count):
                raise ValueError("Invalid byte counts")
            return tuple(count)

        verified = tuple(map(sum, zip(*(pair(row, "verified_delta") for row in operations))))
        increments = tuple(map(sum, zip(*(pair(row, "raw_delta") for row in operations))))
        wanted = pair(expectation, "delta")
        sampled = pair(raw, "delta")
        offered = pair(offer, "delta")
        observed = pair(read, "delta")
        if sampled != increments:
            return "UNKNOWN"
        if verified != wanted:
            return "EXPECTATION"
        if increments != verified:
            return "ACCOUNTING"
        if offered != sampled or observed != offered:
            return "PUBLICATION"
        return "MATCH"
    except (KeyError, TypeError, ValueError, IndexError):
        return "UNKNOWN"


def sample_window():
    rows = [
        dict(stage="operation", id="7:17:TCP", owner="relay-1", verified_delta=(5, 5),
             raw_delta=(5, 5), confirmed_io=True),
        dict(stage="operation", id="7:17:UDP", owner="relay-1", verified_delta=(5, 5),
             raw_delta=(5, 5), confirmed_io=True),
        dict(stage="expectation", delta=(10, 10)),
        dict(stage="raw", owner="relay-1", sample=4, delta=(10, 10), exclusive_window=True),
        dict(stage="offer", sample=4, delta=(10, 10)),
        dict(stage="publication", sample=4, currentAtPostCheck=True),
        dict(stage="read", sample=4, delta=(10, 10)),
    ]
    return dict(run="run-1", session="session-1", owner="relay-1", lost=False, closed=True, event_count=7,
                operation_ids=["7:17:TCP", "7:17:UDP"],
                records=[dict(row, seq=i, run="run-1", session="session-1") for i, row in enumerate(rows, 1)])


class CounterBoundariesTest(unittest.TestCase):
    def test_match(self):
        self.assertEqual(classify(sample_window()), "MATCH")

    def test_expectation(self):
        window = sample_window()
        window["records"][2]["delta"] = (15, 15)
        self.assertEqual(classify(window), "EXPECTATION")

    def test_accounting(self):
        window = sample_window()
        window["records"][1]["raw_delta"] = (0, 0)
        for index in (3, 4, 6):
            window["records"][index]["delta"] = (5, 5)
        self.assertEqual(classify(window), "ACCOUNTING")

    def test_publication(self):
        for indexes in ((4, 6), (6,)):
            window = sample_window()
            for index in indexes:
                window["records"][index]["delta"] = (5, 5)
            self.assertEqual(classify(window), "PUBLICATION")

    def test_aggregate_alone_cannot_attribute_operation(self):
        window = sample_window()
        del window["records"][1]["raw_delta"]
        self.assertEqual(classify(window), "UNKNOWN")

    def test_incomplete_or_ambiguous_evidence(self):
        for index, key, value in (
            (0, "confirmed_io", False), (1, "id", "7:17:TCP"), (1, "owner", "relay-2"),
            (3, "exclusive_window", False), (3, "delta", (11, 10)), (5, "currentAtPostCheck", False),
            (6, "sample", 5), (6, "session", "session-2"), (6, "seq", 9),
        ):
            with self.subTest(key=key):
                window = deepcopy(sample_window())
                window["records"][index][key] = value
                self.assertEqual(classify(window), "UNKNOWN")
        for key, value in (("lost", True), ("closed", False), ("operation_ids", ["7:17:TCP"])):
            with self.subTest(key=key):
                window = sample_window() | {key: value}
                self.assertEqual(classify(window), "UNKNOWN")


if __name__ == "__main__":
    unittest.main(verbosity=2)
