import unittest

from retry_schedule import RetrySchedule


class RetryScheduleTest(unittest.TestCase):
    def setUp(self):
        self.schedule = RetrySchedule()
        self.key = object()
        self.a, self.b = object(), object()
        self.schedule.observe(self.a, epoch=1, now=0)
        self.schedule.defer(self.key, epoch=1, now=0)

    def check_due(self, *, epoch, at):
        self.assertEqual(self.schedule.next_due(self.key), at)
        self.assertFalse(self.schedule.take_due(self.key, epoch=epoch, now=at - 1))
        self.assertTrue(self.schedule.take_due(self.key, epoch=epoch, now=at))
        self.assertFalse(self.schedule.take_due(self.key, epoch=epoch, now=at))

    def test_q02_01_epoch_changes_do_not_start_or_delay_retry(self):
        for epoch in range(2, 122):
            now = (epoch - 1) * 30_000
            self.schedule.observe(self.a, epoch=epoch, now=now)
            self.assertIsNone(self.schedule.next_due(self.key))
            self.assertFalse(self.schedule.take_due(self.key, epoch=epoch, now=now))
        self.schedule.observe(self.b, epoch=122, now=3_600_001)
        self.schedule.observe(self.b, epoch=123, now=3_900_001)
        self.check_due(epoch=123, at=3_900_002)
        self.schedule.observe(self.b, epoch=124, now=7_500_001)
        self.check_due(epoch=124, at=7_500_002)

    def test_q02_02_signature_flapping_for_one_hour(self):
        for step in range(1, 121):
            signature = self.b if step % 2 else self.a
            now = step * 30_000
            # Проверка перед переключением исключает скрытые допуски между событиями.
            self.assertFalse(self.schedule.take_due(self.key, epoch=step, now=now - 1))
            self.schedule.observe(signature, epoch=step + 1, now=now)
            self.assertFalse(self.schedule.take_due(self.key, epoch=step + 1, now=now))
        self.schedule.observe(self.b, epoch=122, now=3_630_000)
        self.check_due(epoch=122, at=3_930_001)

    def test_q02_03_limits_reset_only_after_a_different_stable_signature(self):
        self.schedule.observe(self.b, epoch=2, now=0)
        # Независимый оракул использует абсолютные метки условного стенда.
        for at in (300_001, 3_900_001, 25_500_001, 111_900_001):
            with self.subTest(at=at):
                self.check_due(epoch=2, at=at)
                self.schedule.defer(self.key, epoch=2, now=at)
        self.assertIsNone(self.schedule.next_due(self.key))
        self.schedule.observe(self.b, epoch=3, now=200_000_000)
        self.assertFalse(self.schedule.take_due(self.key, epoch=3, now=200_000_000))
        self.schedule.defer(self.key, epoch=3, now=200_000_000)
        self.assertIsNone(self.schedule.next_due(self.key))

        self.schedule.observe(self.a, epoch=4, now=200_001_000)
        self.check_due(epoch=4, at=200_301_001)
        self.check_due(epoch=4, at=203_901_001)

    def test_q02_04_late_wakeup_never_replays_a_batch(self):
        self.schedule.observe(self.b, epoch=2, now=0)
        self.check_due(epoch=2, at=300_001)
        woke_at = 120_000_000
        self.assertTrue(self.schedule.take_due(self.key, epoch=2, now=woke_at))
        for _ in range(10):
            self.assertFalse(self.schedule.take_due(self.key, epoch=2, now=woke_at))
        self.check_due(epoch=2, at=141_600_000)
        self.check_due(epoch=2, at=228_000_000)
        self.assertIsNone(self.schedule.next_due(self.key))

    def test_q02_05_stale_epoch_cannot_consume_or_rebase(self):
        self.schedule.observe(self.b, epoch=2, now=0)
        self.schedule.observe(self.b, epoch=3, now=200_000)
        self.assertFalse(self.schedule.observe(self.a, epoch=2, now=999_999))
        self.schedule.forget(self.key, epoch=2, now=999_999)
        self.assertFalse(self.schedule.take_due(self.key, epoch=2, now=999_999))
        self.check_due(epoch=3, at=300_001)

    def test_q02_06_interrupted_change_does_not_restart_series(self):
        self.schedule.observe(self.b, epoch=2, now=0)
        self.check_due(epoch=2, at=300_001)
        self.schedule.observe(self.a, epoch=3, now=3_850_000)
        self.schedule.observe(self.b, epoch=4, now=3_899_000)
        # Просроченный таймер ждёт стабильности восстановившейся подписи.
        self.check_due(epoch=4, at=4_199_001)
        self.check_due(epoch=4, at=25_799_001)

    def test_q02_07_key_isolation_and_exit_from_unsolved(self):
        second = object()
        self.schedule.defer(second, epoch=1, now=0)
        self.schedule.observe(self.b, epoch=2, now=0)
        self.check_due(epoch=2, at=300_001)
        self.assertTrue(self.schedule.take_due(second, epoch=2, now=300_001))
        self.schedule.forget(self.key, epoch=2, now=301_000)
        self.assertFalse(self.schedule.take_due(self.key, epoch=2, now=3_900_001))
        self.assertTrue(self.schedule.take_due(second, epoch=2, now=3_900_001))
        self.schedule.defer(self.key, epoch=2, now=3_900_001)
        self.assertIsNone(self.schedule.next_due(self.key))
        self.assertEqual(self.schedule.next_due(second), 25_500_001)

    def test_q02_08_regressing_clock_has_no_side_effects(self):
        self.schedule.observe(self.b, epoch=2, now=100)
        with self.assertRaises(ValueError):
            self.schedule.observe(self.a, epoch=2, now=99)
        with self.assertRaises(ValueError):
            self.schedule.take_due(self.key, epoch=2, now=99)
        self.check_due(epoch=2, at=300_101)


if __name__ == "__main__":
    unittest.main()
