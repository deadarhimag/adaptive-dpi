"""Локальная модель H01 для синтетических входов."""

from dataclasses import dataclass, replace


_CHANGE_LIMIT = 100
_MAX_JSON_INTEGER = (1 << 53) - 1


def _require_token(value: int) -> None:
    if type(value) is not int or not 0 <= value <= _MAX_JSON_INTEGER:
        raise ValueError("Маркер вне диапазона целых чисел с точным представлением в JSON")


@dataclass(frozen=True, slots=True)
class DpiChange:
    at: int
    fact: int
    before: int
    after: int

    def __post_init__(self) -> None:
        for value in (self.at, self.fact, self.before, self.after):
            _require_token(value)


@dataclass(frozen=True, slots=True)
class Profile:
    facts: tuple[int, ...] = ()
    changes: tuple[DpiChange, ...] = ()


class ProfileChanges:
    def __init__(self) -> None:
        self._profiles: dict[int, Profile] = {}

    def add_profile(self, signature: int, facts: tuple[int, ...]) -> None:
        """Добавляет исходный снимок фактов профиля для локального опыта."""
        _require_token(signature)
        if type(facts) is not tuple:
            raise ValueError("Ожидался кортеж маркеров фактов")
        for fact in facts:
            _require_token(fact)
        if signature in self._profiles:
            raise ValueError("Профиль уже существует")
        self._profiles[signature] = Profile(facts=facts)

    def profile(self, signature: int) -> Profile | None:
        _require_token(signature)
        return self._profiles.get(signature)

    def record(self, signature: int, change: DpiChange) -> None:
        _require_token(signature)
        if type(change) is not DpiChange:
            raise TypeError("Ожидалось подготовленное синтетическое событие")
        profile = self._profiles.get(signature, Profile())
        # При равенстве времени последнее принятое событие идёт первым.
        changes = sorted((change, *profile.changes), key=lambda item: item.at, reverse=True)
        self._profiles[signature] = replace(profile, changes=tuple(changes[:_CHANGE_LIMIT]))

    def project_changes(self, signature: int) -> dict[str, list[dict[str, int]]]:
        """Проекция changes для проверки структуры и состава синтетических полей."""
        profile = self.profile(signature)
        return {
            "changes": [
                {
                    "at": change.at,
                    "signature": signature,
                    "fact": change.fact,
                    "before": change.before,
                    "after": change.after,
                }
                for change in (() if profile is None else profile.changes)
            ]
        }
