"""Автономная модель планирования сохранений для §3.4."""

from collections.abc import Callable
from typing import Generic, TypeVar


SAVE_INTERVAL_MS = 5_000
Schedule = Callable[[int, Callable[[], None]], Callable[[], None]]
Snapshot = TypeVar("Snapshot")


class ProfileSaveController(Generic[Snapshot]):
    """Один последовательный владелец, один ожидающий неизменяемый снимок.

    schedule ставит вызов по монотонному времени и возвращает его отмену.
    Таймер, update, stop и внешние вызовы выполняются владельцем последовательно,
    без повторного входа. save возвращается после подтверждения записи или
    поднимает OSError. on_failure сообщает об отказе и возвращается штатно.
    """

    def __init__(
        self,
        schedule: Schedule,
        save: Callable[[Snapshot], None],
        on_failure: Callable[[OSError], None],
    ):
        self._schedule = schedule
        self._save = save
        self._on_failure = on_failure
        self._pending: tuple[Snapshot] | None = None
        self._cancel_timer: Callable[[], None] | None = None
        self._stopped = False

    def update(self, snapshot: Snapshot) -> None:
        if self._stopped:
            raise RuntimeError("profile save controller is stopped")
        self._pending = (snapshot,)
        if self._cancel_timer is None:
            self._arm_timer()

    def stop(self) -> bool:
        """Подтверждает финальную запись. При отказе повторный Stop может её повторить."""
        self._stopped = True
        if self._cancel_timer is not None:
            self._cancel_timer()
            self._cancel_timer = None
        return self._flush()

    def _arm_timer(self) -> None:
        self._cancel_timer = self._schedule(SAVE_INTERVAL_MS, self._on_timer)

    def _on_timer(self) -> None:
        self._cancel_timer = None
        if not self._flush():
            self._arm_timer()

    def _flush(self) -> bool:
        pending = self._pending
        if pending is None:
            return True

        (snapshot,) = pending
        try:
            self._save(snapshot)
        except OSError as error:
            self._on_failure(error)
            return False

        self._pending = None
        return True
