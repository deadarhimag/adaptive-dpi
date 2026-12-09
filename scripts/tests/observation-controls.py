"""Fault controls for the observation harness without creating network sockets."""
from collections import deque
from contextlib import contextmanager
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch
import unittest

from observation_path_discriminate import MODES, run, trial

OUTPUT = None


@contextmanager
def streams(corrupt=False):
    first, second = deque(), deque()

    class Endpoint:
        def __init__(self, inbound, outbound, mutate):
            self.inbound, self.outbound, self.mutate = inbound, outbound, mutate

        def sendall(self, data):
            if self.mutate:
                data = bytes([data[0] ^ 1]) + data[1:]
            self.outbound.append(data)

        def recv(self, size):
            if not self.inbound:
                return b""
            frame = self.inbound.popleft()
            if len(frame) > size:
                self.inbound.appendleft(frame[size:])
            return frame[:size]

    yield Endpoint(first, second, corrupt), Endpoint(second, first, False)


class ObservationProbeControls(unittest.TestCase):
    def test_exact_oracle_detects_bit_flip_and_keeps_completion_count(self):
        clean = trial("baseline", 1, open_pair=streams)
        self.assertTrue(clean["ok"])
        self.assertEqual(clean["verifiedExchanges"], 512)
        corrupt = trial("baseline", 1, open_pair=lambda: streams(corrupt=True))
        self.assertFalse(corrupt["ok"])
        self.assertEqual(corrupt["producerError"], "ValueError")
        self.assertEqual(corrupt["verifiedExchanges"], 0)

    def test_consumer_fault_propagates_through_report_and_status(self):
        class BrokenConsumer:
            def __init__(self, **_):
                pass

            def offer(self, _):
                raise ArithmeticError()

        def run_trial(mode, round_id):
            if mode == "queue-model":
                return trial(mode, round_id, open_pair=streams, make_window=BrokenConsumer)
            return trial(mode, round_id, open_pair=streams)

        code, data = self.run_probe(run_trial)
        self.assertEqual(code, 1)
        self.assertEqual(data["overall"], "FAIL")
        self.assertEqual([row["mode"] for row in data["rows"]], list(MODES))
        fault = data["rows"][3]
        self.assertEqual(fault["consumerError"], "ArithmeticError")
        self.assertTrue(fault["joined"])
        self.assertEqual(fault["verifiedExchanges"], 512)
        self.assertTrue(data["rows"][4]["ok"])
        self.assertEqual(data["notRun"], [])

    def run_probe(self, run_trial, rounds=1):
        with tempfile.TemporaryDirectory() as directory:
            output = OUTPUT or Path(directory) / "obs.json"
            with patch("observation_path_discriminate.sleep"):
                code = run(output, rounds, run_trial=run_trial)
            return code, json.loads(output.read_bytes())

    def test_complete_ordered_matrix_is_required_for_pass(self):
        code, data = self.run_probe(lambda mode, n: trial(mode, n, open_pair=streams), rounds=2)
        self.assertEqual((code, data["overall"], data["notRun"]), (0, "PASS", []))
        expected = [*MODES, *reversed(MODES[:-1]), MODES[-1]]
        self.assertEqual([(r["round"], r["mode"]) for r in data["rows"]],
                         [(i // len(MODES) + 1, mode) for i, mode in enumerate(expected)])

    def test_repeated_baseline_and_wrong_round_are_rejected(self):
        for replay in (lambda mode, n: trial("baseline", n, open_pair=streams),
                       lambda mode, n: trial(mode, n + 1, open_pair=streams)):
            with self.subTest(replay=replay):
                code, data = self.run_probe(replay)
                self.assertEqual((code, data["overall"]), (1, "FAIL"))
                self.assertEqual(data["rows"][-1]["harnessError"], "trial-identity-mismatch")
                self.assertEqual(len(data["rows"]) + len(data["notRun"]), 5)

    def test_inconsistent_counters_cannot_turn_into_pass(self):
        cases = (
            ("baseline", {"offered": -1, "dropped": -1, "processed": -2, "remaining": 99, "joined": True}),
            ("baseline", {"offered": 1}),
            ("queue-noconsumer", {"offered": True}),
            ("queue-noconsumer", {"offered": 9, "dropped": 503, "remaining": 9}),
            ("queue-noconsumer", {"remaining": 0}),
            ("queue-idle", {"offered": 100, "dropped": 300, "processed": 100}),
            ("queue-idle", {"processed": -1}),
            ("queue-model", {"offered": 100, "dropped": 412, "processed": 99}),
            ("block-negative", {"offered": 511, "dropped": 1, "processed": 511}),
            ("block-negative", {"remaining": 1}),
        )
        for expected_mode, fields in cases:
            with self.subTest(mode=expected_mode, fields=fields):
                def replay(mode, n):
                    row = trial(mode, n, open_pair=streams)
                    return {**row, **fields, "ok": True} if mode == expected_mode else row

                code, data = self.run_probe(replay)
                self.assertEqual((code, data["overall"], data["notRun"]), (1, "FAIL", []))
                rejected = [row for row in data["rows"] if not row["ok"]]
                self.assertEqual([row["mode"] for row in rejected], [expected_mode])
                self.assertEqual(rejected[0]["receiptError"], "inconsistent-trial-counters-or-lifecycle")

    def test_unjoined_consumer_stops_dependent_measurements(self):
        def replay(mode, n):
            row = trial(mode, n, open_pair=streams)
            return dict(row, joined=False, ok=True) if mode == "queue-idle" else row

        code, data = self.run_probe(replay)
        self.assertEqual((code, data["overall"]), (1, "FAIL"))
        self.assertEqual(data["rows"][-1]["cleanup"], "unconfirmed")
        self.assertEqual([row["mode"] for row in data["notRun"]], ["queue-model", "block-negative"])


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        OUTPUT = Path(sys.argv.pop(1))
    unittest.main()
