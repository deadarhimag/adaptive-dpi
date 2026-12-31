"""Адресный контроль измерения Stop без сокетов и дочерних процессов."""

import importlib.util
from pathlib import Path
import unittest
from unittest.mock import call, patch


spec = importlib.util.spec_from_file_location(
    "transport_native", Path(__file__).resolve().parents[1] / "transport-native.py")
native = importlib.util.module_from_spec(spec)
spec.loader.exec_module(native)

BASELINE_IDENTITIES = {"threads": ["baseline"], "fds": {"3": "original"}}


class NativeStopSample(unittest.TestCase):
    def observe(self, snapshots, identities, *, child_exits=()):
        before = {"threads": 1, "fds": 4}
        with patch.object(native, "process_snapshot", side_effect=snapshots) as read_status, \
                patch.object(native, "observed_resources", side_effect=identities) as read_task:
            stop = native.observe_stop(42, before, BASELINE_IDENTITIES)
        batch = {"resources": {"before": before, "beforeIdentities": BASELINE_IDENTITIES,
                               **stop, "childExits": child_exits}}
        return batch, read_status.call_args_list, read_task.call_args_list

    def test_out_of_step_counts_require_and_preserve_confirmation(self):
        initial = {"threads": 2, "fds": 4}
        confirmed = {"threads": 1, "fds": 4}
        same = BASELINE_IDENTITIES
        batch, status_calls, task_calls = self.observe([initial, confirmed], [same, same])
        seen = []
        with patch.object(native, "tcp_batch", return_value=batch):
            native.tcp_series(8, True, observe=seen.append)
        self.assertEqual(status_calls, [call(42), call(42)])
        self.assertEqual(task_calls, [call(42), call(42)])
        self.assertEqual([row["mismatches"] for row in seen], [[], []])
        self.assertEqual(batch["resources"]["afterInitial"], {"after": initial, "afterIdentities": same})
        self.assertEqual(batch["resources"]["after"], confirmed)

    def test_keeps_failure_for_remaining_resources_or_unconfirmed_release(self):
        same = BASELINE_IDENTITIES
        extra = {**same, "threads": ["baseline", "worker"]}
        suggest = {"threads": 2, "fds": 4}
        confirmed = {"threads": 1, "fds": 4}
        for label, snapshots, identities, children, expected in (
            ("remaining thread", [suggest], [extra], (), ["threads"]),
            ("different TID at equal count", [confirmed], [{**same, "threads": ["other"]}], (), ["threads"]),
            ("still inconsistent", [suggest, suggest], [same, same], (), ["threads"]),
            ("thread seen on confirmation", [suggest, suggest], [same, extra], (), ["threads"]),
            ("confirmation unavailable", [suggest, OSError()], [same], (), ["threads"]),
            ("initial FD mismatch", [{"threads": 2, "fds": 5}], [same], (), ["fds", "threads"]),
            ("later FD mismatch", [suggest, {"threads": 1, "fds": 5}], [same, same], (), ["fds"]),
            ("nonzero child exit", [suggest, confirmed], [same, same], ({"exitCode": 1},), []),
        ):
            with self.subTest(label=label):
                batch, _, _ = self.observe(snapshots, identities, child_exits=children)
                seen = []
                with patch.object(native, "tcp_batch", return_value=batch):
                    with self.assertRaisesRegex(ValueError, "fixture resources"):
                        native.tcp_series(8, True, observe=seen.append)
                self.assertEqual([row["mismatches"] for row in seen], [expected])

    def test_equal_fd_count_cannot_hide_a_changed_target(self):
        baseline = BASELINE_IDENTITIES
        replaced = {**baseline, "fds": {"3": "replacement"}}
        excess = {"threads": 2, "fds": 4}
        steady = {"threads": 1, "fds": 4}
        for label, snapshots, identities, expected in (
            ("initial mismatch blocks confirmation", [excess], [replaced], ["fds", "threads"]),
            ("single coherent snapshot", [steady], [replaced], ["fds"]),
            ("replacement in confirmation", [excess, steady], [baseline, replaced], ["fds"]),
        ):
            with self.subTest(label=label):
                batch, status_calls, task_calls = self.observe(snapshots, identities)
                self.assertEqual(status_calls, [call(42)] * len(snapshots))
                self.assertEqual(task_calls, [call(42)] * len(identities))
                self.assertEqual(batch["resources"]["afterIdentities"], replaced)
                seen = []
                with patch.object(native, "tcp_batch", return_value=batch):
                    with self.assertRaisesRegex(ValueError, "fixture resources"):
                        native.tcp_series(8, True, observe=seen.append)
                self.assertEqual([row["mismatches"] for row in seen], [expected])


if __name__ == "__main__":
    unittest.main()
