"""Автономное расписание Unsolved для последовательного владельца.

Время — целые монотонные миллисекунды. Владелец передаёт все изменения
подписи, регистрирует ключ при входе в Unsolved и удаляет при выходе.
"""

from collections.abc import Hashable
from dataclasses import dataclass


_STABLE_MS = 5 * 60 * 1000
_INTERVALS_MS = tuple(hours * 60 * 60 * 1000 for hours in (1, 6, 24))


@dataclass
class _Retry:
    signature: Hashable
    next_interval: int = 0
    timer_at: int | None = None


class RetrySchedule:
    def __init__(self):
        self._epoch: int | None = None
        self._signature: Hashable = None
        self._stable_since = 0
        self._now = 0
        self._tasks: dict[Hashable, _Retry] = {}

    def observe(self, signature: Hashable, *, epoch: int, now: int) -> bool:
        """Принять наблюдение владельца. Старая эпоха ничего не меняет."""
        if self._epoch is not None and epoch < self._epoch:
            return False
        self._advance(now)
        if self._epoch is None or signature != self._signature:
            self._signature = signature
            self._stable_since = now
        self._epoch = epoch
        return True

    def defer(self, key: Hashable, *, epoch: int, now: int) -> None:
        """Повторная регистрация Unsolved сохраняет начатую серию."""
        if self._accept_time(epoch, now) and key not in self._tasks:
            self._tasks[key] = _Retry(self._signature)

    def forget(self, key: Hashable, *, epoch: int, now: int) -> None:
        if self._accept_time(epoch, now):
            self._tasks.pop(key, None)

    def next_due(self, key: Hashable) -> int | None:
        """Ближайшая граница допуска для текущей наблюдаемой подписи."""
        task = self._tasks.get(key)
        if task is None:
            return None
        stable_at = self._stable_since + _STABLE_MS + 1
        if task.signature != self._signature:
            return stable_at
        if task.timer_at is None:
            return None
        return max(stable_at, task.timer_at)

    def take_due(self, key: Hashable, *, epoch: int, now: int) -> bool:
        """Поглотить один наступивший автоматический допуск для ключа."""
        if not self._accept_time(epoch, now):
            return False
        due_at = self.next_due(key)
        if due_at is None or now < due_at:
            return False

        task = self._tasks[key]
        if task.signature != self._signature:
            task.signature = self._signature
            task.next_interval = 0

        task.timer_at = None
        if task.next_interval < len(_INTERVALS_MS):
            task.timer_at = now + _INTERVALS_MS[task.next_interval]
            task.next_interval += 1
        return True

    def _accept_time(self, epoch: int, now: int) -> bool:
        if self._epoch is None or epoch != self._epoch:
            return False
        self._advance(now)
        return True

    def _advance(self, now: int) -> None:
        if type(now) is not int or now < self._now:
            raise ValueError("ожидается монотонное время в целых миллисекундах")
        self._now = now
