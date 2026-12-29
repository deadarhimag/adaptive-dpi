from pathlib import Path
from sched import scheduler
import sys
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from profile_save_research import ProfileSaveController


class VirtualClock:
    def __init__(self):
        self.now_ms = 0
        self._scheduler = scheduler(lambda: self.now_ms, lambda _: None)

    @property
    def scheduled(self):
        return len(self._scheduler.queue)

    def schedule(self, delay_ms, callback):
        event = self._scheduler.enter(delay_ms, 0, callback)
        return lambda: self._scheduler.cancel(event)

    def advance_to(self, target_ms):
        if target_ms < self.now_ms:
            raise ValueError("virtual time cannot go backwards")
        while self._scheduler.queue and self._scheduler.queue[0].time <= target_ms:
            self.now_ms = self._scheduler.queue[0].time
            self._scheduler.run(blocking=False)
        self.now_ms = target_ms


class ProfileSaveTest(unittest.TestCase):
    def setUp(self):
        self.clock = VirtualClock()
        self.attempts = []
        self.failures = []
        self.committed = 0
        self.refuse_write = False
        self.controller = ProfileSaveController(
            self.clock.schedule, self.save, self.failures.append,
        )

    def save(self, snapshot):
        self.attempts.append((self.clock.now_ms, snapshot))
        if self.refuse_write:
            raise OSError("synthetic write failure")
        self.committed = snapshot

    def test_p04_01_frequent_updates_keep_one_timer_and_latest_snapshot(self):
        for instant in range(0, 5_000):
            self.clock.advance_to(instant)
            self.controller.update(instant + 1)
            self.assertEqual(self.clock.scheduled, 1)
        self.assertEqual(self.attempts, [])

        self.clock.advance_to(5_000)
        self.assertEqual(self.attempts, [(5_000, 5_000)])
        self.controller.update(5_001)
        self.clock.advance_to(9_999)
        self.assertEqual(self.attempts, [(5_000, 5_000)])
        self.controller.update(5_002)
        self.clock.advance_to(10_000)
        self.assertEqual(self.attempts, [(5_000, 5_000), (10_000, 5_002)])
        self.assertEqual(self.committed, 5_002)
        self.assertEqual(self.clock.scheduled, 0)

    def test_p04_02_stop_flushes_before_timer_and_cancels_it(self):
        self.controller.update(1)
        self.clock.advance_to(4_999)
        self.controller.update(2)
        self.assertTrue(self.controller.stop())
        self.assertTrue(self.controller.stop())
        with self.assertRaises(RuntimeError):
            self.controller.update(3)
        self.clock.advance_to(20_000)
        self.assertEqual(self.attempts, [(4_999, 2)])
        self.assertEqual(self.committed, 2)
        self.assertEqual(self.clock.scheduled, 0)

    def test_p04_03_failed_timer_retains_snapshot_without_another_update(self):
        self.controller.update(1)
        self.refuse_write = True
        self.clock.advance_to(5_000)
        self.assertEqual(self.committed, 0)
        self.assertEqual(len(self.failures), 1)
        self.assertIsInstance(self.failures[0], OSError)
        self.clock.advance_to(9_999)
        self.assertEqual(self.attempts, [(5_000, 1)])
        self.refuse_write = False
        self.clock.advance_to(10_000)
        self.assertEqual(self.attempts, [(5_000, 1), (10_000, 1)])
        self.assertEqual(self.committed, 1)
        self.assertEqual(self.clock.scheduled, 0)

    def test_p04_04_new_snapshot_supersedes_failed_one_and_failed_stop_retries(self):
        self.controller.update(1)
        self.refuse_write = True
        self.clock.advance_to(5_000)
        self.controller.update(2)
        self.clock.advance_to(5_001)
        self.assertFalse(self.controller.stop())
        self.assertEqual(self.committed, 0)
        self.assertEqual(len(self.failures), 2)
        self.assertEqual(self.clock.scheduled, 0)
        self.clock.advance_to(20_000)
        self.assertEqual(self.attempts, [(5_000, 1), (5_001, 2)])

        self.refuse_write = False
        self.assertTrue(self.controller.stop())
        self.assertEqual(self.attempts, [(5_000, 1), (5_001, 2), (20_000, 2)])
        self.assertEqual(self.committed, 2)
        self.assertEqual(len(self.failures), 2)

    def test_p04_05_stop_without_pending_changes_does_not_save(self):
        self.clock.advance_to(20_000)
        self.assertTrue(self.controller.stop())
        self.assertEqual(self.attempts, [])
        self.assertEqual(self.failures, [])
        self.assertEqual(self.clock.scheduled, 0)


if __name__ == "__main__":
    unittest.main()
