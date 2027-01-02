"""Автономный выбор записей перед сохранением по §3.4 ROADMAP и §§20–21 ENGINE."""

from collections.abc import Callable
from dataclasses import dataclass, replace


MAX_KEYS = 500
MAX_PROFILES = 20
PROFILE_AGE_MS = 30 * 24 * 60 * 60 * 1000
KEY_EVICTION_TIER = {"Ok": 0, "Unknown": 0, "NotLocal": 1, "Protected": 2}


@dataclass(frozen=True)
class Key:
    key_id: str
    state: str
    last_seen_ms: int


@dataclass(frozen=True)
class Profile:
    profile_id: str
    last_seen_ms: int
    keys: tuple[Key, ...] = ()


@dataclass(frozen=True)
class Snapshot:
    profiles: tuple[Profile, ...]
    user_decisions: bytes


class LimitExceeded(ValueError):
    """Допустимыми удалениями нельзя получить снимок для записи."""


def _trim_keys(profile: Profile) -> Profile:
    excess = len(profile.keys) - MAX_KEYS
    if excess <= 0:
        return profile

    eligible = sorted(
        (key for key in profile.keys if key.state in KEY_EVICTION_TIER),
        key=lambda key: (KEY_EVICTION_TIER[key.state], key.last_seen_ms, key.key_id),
    )
    removed_ids = {key.key_id for key in eligible[:excess]}
    return replace(profile, keys=tuple(key for key in profile.keys if key.key_id not in removed_ids))


def select_for_write(
    proposed: Snapshot,
    *,
    current_profile_id: str | None,
    now_ms: int,
    max_bytes: int,
    measure_bytes: Callable[[Snapshot], int],
) -> Snapshot:
    """Возвращает допустимый снимок, не меняя предложенный или сохранённый вход.

    proposed уже содержит составленный снимок, в том числе после импорта.
    Метки времени заданы в миллисекундах UTC, now_ms задаётся доверенными часами.
    measure_bytes без записи измеряет весь результат, включая пользовательские
    решения, служебные поля и прочие файлы, входящие в общий предел.
    """
    if type(max_bytes) is not int or max_bytes < 0:
        raise ValueError("Предел размера должен быть неотрицательным целым числом")

    profile_ids = {profile.profile_id for profile in proposed.profiles}
    if len(profile_ids) != len(proposed.profiles):
        raise ValueError("Повторяющийся ID профиля")
    if current_profile_id is not None and current_profile_id not in profile_ids:
        raise ValueError("Текущий профиль отсутствует в предложенном снимке")
    for profile in proposed.profiles:
        if len({key.key_id for key in profile.keys}) != len(profile.keys):
            raise ValueError("Повторяющийся ID ключа в профиле")

    cutoff_ms = now_ms - PROFILE_AGE_MS
    kept = {
        profile.profile_id: _trim_keys(profile)
        for profile in proposed.profiles
        if profile.profile_id == current_profile_id or profile.last_seen_ms > cutoff_ms
    }
    eviction_order = iter(sorted(
        (profile for profile in kept.values() if profile.profile_id != current_profile_id),
        key=lambda profile: (profile.last_seen_ms, profile.profile_id),
    ))
    for _ in range(max(0, len(kept) - MAX_PROFILES)):
        del kept[next(eviction_order).profile_id]

    while True:
        candidate = replace(proposed, profiles=tuple(kept.values()))
        size = measure_bytes(candidate)
        if type(size) is not int or size < 0:
            raise ValueError("Размер снимка должен быть неотрицательным целым числом")
        if size <= max_bytes:
            if any(len(profile.keys) > MAX_KEYS for profile in kept.values()):
                raise LimitExceeded("Остались профили с числом ключей выше предела")
            return candidate

        oldest = next(eviction_order, None)
        if oldest is None:
            raise LimitExceeded("Общий размер превышен после допустимого вытеснения")
        del kept[oldest.profile_id]