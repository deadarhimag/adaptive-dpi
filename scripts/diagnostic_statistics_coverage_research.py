"""Автономная проекция календарных отметок владельца статистики."""

from dataclasses import dataclass
from enum import Enum
from itertools import pairwise

from diagnostic_statistics_research import integer


class Source(Enum):
    CONTINUOUS_OBSERVATION = "continuous-observation"
    SEQUENCE_GAP = "sequence-gap"
    UNCOVERED_PERIOD = "uncovered-period"
    EXPLICIT_CLEAR = "explicit-clear"
    EXPLICIT_PARTIAL_CLEAR = "explicit-partial-clear"
    RETAINED_HISTORY = "retained-history"


_OBSERVATION = {
    Source.CONTINUOUS_OBSERVATION: "FULL",
    Source.SEQUENCE_GAP: "PARTIAL",
    Source.UNCOVERED_PERIOD: "UNKNOWN",
}
_HISTORY = {
    Source.EXPLICIT_CLEAR: "REMOVED",
    Source.EXPLICIT_PARTIAL_CLEAR: "PARTIALLY_REMOVED",
    Source.RETAINED_HISTORY: "NO_REMOVAL",
}


def _validate_interval(start, end):
    if not integer(start) or not integer(end) or start >= end:
        raise ValueError("invalid UTC interval")


@dataclass(frozen=True)
class OwnerCalendarSpan:
    """Уже удостоверенная владельцем отметка для одного полуоткрытого диапазона."""

    start_utc_hour: int
    end_utc_hour_exclusive: int
    source: Source

    def __post_init__(self):
        _validate_interval(self.start_utc_hour, self.end_utc_hour_exclusive)
        if type(self.source) is not Source:
            raise ValueError("invalid calendar source")


def calendar_coverage(start, end, owner_spans=()):
    """Спроецировать отметки одного согласованного снимка владельца.

    В каждой из двух осей отметки идут по возрастанию UTC и не пересекаются.
    Владелец удостоверяет как источник, так и весь указанный диапазон.
    """
    _validate_interval(start, end)
    changes = {start: {}, end: {}}
    previous_end = {"observation": 0, "history": 0}

    for span in owner_spans:
        if type(span) is not OwnerCalendarSpan:
            raise ValueError("expected an owner calendar span")
        axis = "observation" if span.source in _OBSERVATION else "history"
        if span.start_utc_hour < previous_end[axis]:
            raise ValueError("overlapping or unordered owner calendar spans")
        previous_end[axis] = span.end_utc_hour_exclusive

        left = max(start, span.start_utc_hour)
        right = min(end, span.end_utc_hour_exclusive)
        if left < right:
            changes.setdefault(left, {})[axis] = span.source
            changes.setdefault(right, {}).setdefault(axis, None)

    state = {"observation": None, "history": None}
    spans = []
    for left, right in pairwise(sorted(changes)):
        state.update(changes[left])
        observation, history = state["observation"], state["history"]
        spans.append({
            "startUtcHour": left,
            "endUtcHourExclusive": right,
            "observation": _OBSERVATION.get(observation, "UNKNOWN"),
            "observationSource": observation.value if observation is not None else None,
            "history": _HISTORY.get(history, "UNKNOWN"),
            "historySource": history.value if history is not None else None,
        })
    return {"calendarCoverageSpans": spans}
