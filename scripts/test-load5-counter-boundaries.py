"""Синтетический оракул границ учёта. Вход — нормализованные доказательства одного окна.

C1Trace даёт идентичность снимка и агрегаты. Строки verified подтверждают работу
фикстуры, но не заменяют подтверждение владельца и сырую дельту операции.
"""

from copy import deepcopy
import re
import unittest


def identifier(value):
    return type(value) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]*", value) is not None


def operation_id(value):
    return type(value) is str and re.fullmatch(r"[1-9][0-9]*:[1-9][0-9]*:(TCP|UDP|DNS/UDP)", value) is not None


def position(value):
    return type(value) is int and value > 0


def pair(row, key):
    count = row[key]
    if type(count) not in (tuple, list) or len(count) != 2 or any(type(n) is not int or n < 0 for n in count):
        raise ValueError("Invalid byte or packet counts")
    return tuple(count)


def missed_snapshot(stages, wanted, expectation, offer, publication):
    """Только полный синтетический журнал окна и фактического присваивания."""
    start, committed, end = [stages[key][0] for key in ("wait-start", "assigned", "wait-end")]
    wait_id = start["wait"]
    reads = stages.get("read", [])
    if not identifier(wait_id) or any(row["wait"] != wait_id for row in (committed, end, *reads)):
        return "UNKNOWN"
    if (end["outcome"] != "timeout" or end["complete_reads"] is not True or
            type(end["read_count"]) is not int or end["read_count"] != len(reads)):
        return "UNKNOWN"
    if not expectation["seq"] < start["seq"] < offer["seq"] < committed["seq"] < publication["seq"] < end["seq"]:
        return "UNKNOWN"
    if any(not start["seq"] < row["seq"] < end["seq"] for row in reads):
        return "UNKNOWN"
    if any(row["seq"] < publication["seq"] and row["sample"] == offer["sample"] for row in reads):
        return "UNKNOWN"
    if pair(offer, "delta") != wanted or any(
        current <= baseline for current, baseline in zip(pair(offer, "packets"), pair(start, "baseline_packets"))
    ):
        return "UNKNOWN"
    if any(row["sample"] == offer["sample"] for row in reads):
        return "UNKNOWN"
    return "WAIT_MISSED"



def classify(window):
    """Требует полный порядок событий и положительные подтверждения атрибуции."""
    try:
        if window["lost"] is not False or window["closed"] is not True:
            return "UNKNOWN"
        run, session, generation, owner = (window[key] for key in ("run", "session", "generation", "owner"))
        if not all(identifier(key) for key in (run, session, generation, owner)):
            return "UNKNOWN"
        width = window["event_count"]
        if type(width) is not int or width < 1:
            return "UNKNOWN"
        records = window["records"]
        if any(not position(row["seq"]) for row in records) or [row["seq"] for row in records] != list(range(1, width + 1)):
            return "UNKNOWN"
        if any((row["run"], row["session"], row["generation"]) != (run, session, generation) for row in records):
            return "UNKNOWN"
        by_stage = {}
        for record in records:
            by_stage.setdefault(record["stage"], []).append(record)
        common = {"expectation", "raw", "offer", "publication"}
        wait_stages = {"wait-start", "assigned", "wait-end"}
        operations = by_stage.pop("operation")
        ids = [row["id"] for row in operations]
        expected_ids = window["operation_ids"]
        if (type(expected_ids) is not list or not ids or not all(operation_id(value) for value in ids + expected_ids)
                or len(set(ids)) != len(ids) or len(set(expected_ids)) != len(expected_ids)
                or set(ids) != set(expected_ids)):
            return "UNKNOWN"
        wait_window = by_stage.keys() - common - {"read"}
        if wait_window not in (set(), wait_stages) or not common <= by_stage.keys():
            return "UNKNOWN"
        if any(len(by_stage[stage]) != 1 for stage in common | wait_window):
            return "UNKNOWN"
        reads = by_stage.get("read", [])
        if not wait_window and len(reads) != 1:
            return "UNKNOWN"
        expectation, raw, offer, publication = [
            by_stage[stage][0] for stage in ("expectation", "raw", "offer", "publication")
        ]
        if not max(row["seq"] for row in operations) < expectation["seq"] < raw["seq"] < offer["seq"] < publication["seq"]:
            return "UNKNOWN"
        if not wait_window and reads[0]["seq"] <= publication["seq"]:
            return "UNKNOWN"
        if any(row["owner"] != owner or row["confirmed_io"] is not True for row in operations):
            return "UNKNOWN"
        if raw["owner"] != owner or raw["exclusive_window"] is not True:
            return "UNKNOWN"
        sample = raw["sample"]
        bound = (raw, offer, publication, *(by_stage["assigned"] if wait_window else reads))
        if (any(not position(row["sample"]) or row["sample"] != sample for row in bound) or
                any(not position(row["sample"]) for row in reads) or
                publication["currentAtPostCheck"] is not True):
            return "UNKNOWN"

        verified = tuple(map(sum, zip(*(pair(row, "verified_delta") for row in operations))))
        increments = tuple(map(sum, zip(*(pair(row, "raw_delta") for row in operations))))
        wanted = pair(expectation, "delta")
        sampled = pair(raw, "delta")
        offered = pair(offer, "delta")
        if sampled != increments:
            return "UNKNOWN"
        if wait_window:
            if not (verified == wanted == sampled == offered):
                return "UNKNOWN"
            return missed_snapshot(by_stage, wanted, expectation, offer, publication)
        if verified != wanted:
            return "EXPECTATION"
        if increments != verified:
            return "ACCOUNTING"
        if offered != sampled or pair(reads[0], "delta") != offered:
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
    return dict(run="run-1", session="session-1", generation="gen-1", owner="relay-1", lost=False, closed=True, event_count=7,
                operation_ids=["7:17:TCP", "7:17:UDP"],
                records=[dict(row, seq=i, run="run-1", session="session-1", generation="gen-1") for i, row in enumerate(rows, 1)])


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

    def test_strict_identity_and_positions(self):
        for index, key, value in ((0, "seq", True), (4, "sample", 4.0), (6, "sample", 4.0),
                                  (0, "id", "7:0:TCP"), (6, "generation", "gen-2")):
            with self.subTest(key=key):
                window = sample_window()
                window["records"][index][key] = value
                self.assertEqual("UNKNOWN", classify(window))
        for key, value in (("run", " "), ("owner", 1), ("operation_ids", ("7:17:TCP", "7:17:UDP")),
                           ("operation_ids", ["7:17:TCP", "7:17:UDP", "7:17:UDP"])):
            with self.subTest(key=key):
                self.assertEqual("UNKNOWN", classify(sample_window() | {key: value}))

    def test_read_before_postcheck_is_unknown(self):
        window = sample_window()
        rows = window["records"]
        rows[-1], rows[-2] = rows[-2], rows[-1]
        rows[-2]["seq"], rows[-1]["seq"] = 6, 7
        self.assertEqual("UNKNOWN", classify(window))

    def test_wait_missed_needs_complete_synthetic_window(self):
        window = sample_window()
        rows = window["records"]
        rows.pop()
        rows.insert(3, dict(stage="wait-start", wait="wait-1", baseline_packets=(3, 0)))
        rows[5]["packets"] = (4, 1)
        rows.insert(6, dict(stage="assigned", wait="wait-1", sample=4))
        rows.extend([
            dict(stage="read", wait="wait-1", sample=3),
            dict(stage="wait-end", wait="wait-1", outcome="timeout", complete_reads=True, read_count=1),
        ])
        for i, row in enumerate(rows, 1):
            row.update(seq=i, run=window["run"], session=window["session"], generation=window["generation"])
        window["event_count"] = len(rows)
        self.assertEqual("WAIT_MISSED", classify(window))
        for index, key, value in (
            (5, "packets", (3, 1)), (6, "sample", 4.0), (6, "wait", "wait-2"),
            (8, "sample", 4), (9, "complete_reads", False), (9, "read_count", True),
        ):
            with self.subTest(key=key, value=value):
                changed = deepcopy(window)
                changed["records"][index][key] = value
                self.assertEqual("UNKNOWN", classify(changed))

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
