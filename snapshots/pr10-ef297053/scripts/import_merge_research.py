"""Автономная модель B04 для уже разобранных синтетических записей."""

from dataclasses import dataclass
from enum import Enum
from typing import Iterable


@dataclass(frozen=True)
class FactKey:
    signature: str
    mechanism: str
    scope: str
    parameters: str

    @property
    def hypothesis(self) -> tuple[str, str, str]:
        return self.signature, self.mechanism, self.scope


@dataclass(frozen=True)
class Observation:
    support: int
    opposition: int
    observed_at: int


@dataclass(frozen=True)
class SourceObservation:
    source: str
    observation: Observation


@dataclass(frozen=True)
class LocalFact:
    observation: Observation
    confirmed_at: int | None


@dataclass(frozen=True)
class Fact:
    key: FactKey
    local: LocalFact | None
    imported: tuple[SourceObservation, ...] = ()

    @property
    def latest_observed_at(self) -> int:
        dates = [entry.observation.observed_at for entry in self.imported]
        if self.local is not None:
            dates.append(self.local.observation.observed_at)
        return max(dates)


@dataclass(frozen=True)
class IncomingFact:
    key: FactKey
    evidence: SourceObservation


@dataclass(frozen=True)
class Operation:
    label: str
    parameters: str


@dataclass(frozen=True)
class Measure:
    signature: str
    dpi_key: str
    operations: tuple[Operation, ...]


@dataclass(frozen=True)
class LocalMeasure:
    measure: Measure
    active: bool


class UserArea(str, Enum):
    SETTING = "setting"
    APP_RULE = "app_rule"
    RESOURCE_LIST = "resource_list"
    OVERRIDE = "override"
    EXTERNAL_CONSENT = "external_consent"


@dataclass(frozen=True)
class UserKey:
    area: UserArea
    label: str


@dataclass(frozen=True)
class UserEntry:
    key: UserKey
    value: str


@dataclass(frozen=True)
class Snapshot:
    facts: tuple[Fact, ...] = ()
    local_measures: tuple[LocalMeasure, ...] = ()
    imported_measures: tuple[Measure, ...] = ()
    user_entries: tuple[UserEntry, ...] = ()


class Result(str, Enum):
    ADDED = "added"
    MERGED = "merged"
    UNCHANGED = "unchanged"
    REJECTED = "rejected"


class Reason(str, Enum):
    NEW_FACT = "new_fact"
    COMPETING_HYPOTHESIS = "competing_hypothesis"
    NEW_SOURCE = "new_source"
    UPDATED_SOURCE = "updated_source"
    REPEATED_SOURCE = "repeated_source"
    OLDER_SOURCE = "older_source"
    SOURCE_COLLISION = "source_collision"
    INACTIVE_MEASURE = "inactive_measure"
    KNOWN_MEASURE = "known_measure"
    UNSUPPORTED_OPERATIONS = "unsupported_operations"
    NEW_USER_ENTRY = "new_user_entry"
    SAME_USER_VALUE = "same_user_value"
    LOCAL_VALUE_KEPT = "local_value_kept"
    EARLIER_IMPORT_VALUE_KEPT = "earlier_import_value_kept"
    LOCAL_CONSENT_ONLY = "local_consent_only"


@dataclass(frozen=True)
class Decision:
    record: int
    result: Result
    reason: Reason
    kept_value: str | None = None
    incoming_value: str | None = None
    unsupported_operations: tuple[str, ...] = ()


@dataclass(frozen=True)
class Plan:
    snapshot: Snapshot
    decisions: tuple[Decision, ...]

    def count(self, result: Result) -> int:
        return sum(decision.result == result for decision in self.decisions)


def plan_import(
    local: Snapshot,
    incoming: Iterable[IncomingFact | Measure | UserEntry],
    *,
    supported_operations: frozenset[str],
    local_consent_keys: frozenset[UserKey],
) -> Plan:
    """Ключи, метки источников и проверенные возможности задаёт вызывающая сторона.

    Снимок содержит уникальные ключи в каждом разделе, а запись источника
    представляет его накопленные свидетельства по одному полному ключу факта.
    """
    local_facts = {fact.key: fact.local for fact in local.facts}
    evidence = {
        fact.key: {entry.source: entry for entry in fact.imported}
        for fact in local.facts
    }
    hypotheses = {key.hypothesis for key in evidence}
    local_measures = {entry.measure for entry in local.local_measures}
    imported_measures = dict.fromkeys(local.imported_measures)
    local_values = {entry.key: entry.value for entry in local.user_entries}
    user_values = local_values.copy()
    decisions = []

    for number, entry in enumerate(incoming, start=1):
        if isinstance(entry, IncomingFact):
            key = entry.key
            observation = entry.evidence
            if key not in evidence:
                competing = key.hypothesis in hypotheses
                evidence[key] = {observation.source: observation}
                hypotheses.add(key.hypothesis)
                reason = Reason.COMPETING_HYPOTHESIS if competing else Reason.NEW_FACT
                decision = Decision(number, Result.ADDED, reason)
            else:
                decision = _merge_source(number, evidence[key], observation)
        elif isinstance(entry, Measure):
            unsupported = tuple(sorted({op.label for op in entry.operations} - supported_operations))
            if unsupported:
                decision = Decision(
                    number, Result.REJECTED, Reason.UNSUPPORTED_OPERATIONS,
                    unsupported_operations=unsupported,
                )
            elif entry in local_measures or entry in imported_measures:
                decision = Decision(number, Result.UNCHANGED, Reason.KNOWN_MEASURE)
            else:
                imported_measures[entry] = None
                decision = Decision(number, Result.ADDED, Reason.INACTIVE_MEASURE)
        elif isinstance(entry, UserEntry):
            key = entry.key
            if key.area == UserArea.EXTERNAL_CONSENT or key in local_consent_keys:
                decision = Decision(number, Result.REJECTED, Reason.LOCAL_CONSENT_ONLY)
            elif key not in user_values:
                user_values[key] = entry.value
                decision = Decision(number, Result.ADDED, Reason.NEW_USER_ENTRY)
            elif user_values[key] == entry.value:
                decision = Decision(number, Result.UNCHANGED, Reason.SAME_USER_VALUE)
            else:
                reason = (Reason.LOCAL_VALUE_KEPT if key in local_values
                          else Reason.EARLIER_IMPORT_VALUE_KEPT)
                decision = Decision(number, Result.REJECTED, reason, user_values[key], entry.value)
        else:
            raise TypeError("Ожидалась разобранная запись импорта")
        decisions.append(decision)

    snapshot = Snapshot(
        facts=tuple(Fact(key, local_facts.get(key), tuple(sources.values()))
                    for key, sources in evidence.items()),
        local_measures=local.local_measures,
        imported_measures=tuple(imported_measures),
        user_entries=tuple(UserEntry(key, value) for key, value in user_values.items()),
    )
    return Plan(snapshot, tuple(decisions))


def _merge_source(
    number: int, sources: dict[str, SourceObservation], incoming: SourceObservation
) -> Decision:
    prior = sources.get(incoming.source)
    if prior is None:
        sources[incoming.source] = incoming
        return Decision(number, Result.MERGED, Reason.NEW_SOURCE)
    if prior == incoming:
        return Decision(number, Result.UNCHANGED, Reason.REPEATED_SOURCE)

    incoming_date = incoming.observation.observed_at
    prior_date = prior.observation.observed_at
    if incoming_date < prior_date:
        return Decision(number, Result.UNCHANGED, Reason.OLDER_SOURCE)
    if incoming_date == prior_date:
        return Decision(number, Result.REJECTED, Reason.SOURCE_COLLISION)

    sources[incoming.source] = incoming
    return Decision(number, Result.MERGED, Reason.UPDATED_SOURCE)
