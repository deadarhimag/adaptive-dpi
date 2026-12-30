"""Чистая проекция событий синтетического владельца для одного ожидающего Interest."""

from enum import Enum

from diagnostic_history_research import Interest, InterestEnded, ReleaseReason, Result, WorkCompleted, WorkExpired


class ConsumerOutcome(Enum):
    RELEASED = "released"
    INTEREST_WAIT_EXHAUSTED = "interest-wait-exhausted"
    WORK_WAIT_EXHAUSTED = "work-wait-exhausted"
    CANCELLED = "cancelled"
    COMPLETED_WITH_SUCCESS = "completed-with-success"
    COMPLETED_WITH_FAILURE = "completed-with-failure"
    COMPLETED_WITHOUT_KNOWLEDGE = "completed-without-knowledge"

    @property
    def knowledge(self) -> Result | None:
        if self is ConsumerOutcome.COMPLETED_WITH_SUCCESS:
            return Result.SUCCESS
        if self is ConsumerOutcome.COMPLETED_WITH_FAILURE:
            return Result.FAILURE
        return None


def project_outcome(waiting: Interest | ConsumerOutcome,
                    event: InterestEnded | WorkExpired | WorkCompleted | None) -> Interest | ConsumerOutcome:
    """Вернуть следующее состояние одного ожидания. Терминальное состояние поглощает повторы."""
    if isinstance(waiting, ConsumerOutcome):
        return waiting
    if (isinstance(event, InterestEnded) and event.interest is waiting
            and type(event.reason) is ReleaseReason):
        return {
            ReleaseReason.RELEASED: ConsumerOutcome.RELEASED,
            ReleaseReason.WAIT_EXHAUSTED: ConsumerOutcome.INTEREST_WAIT_EXHAUSTED,
            ReleaseReason.CANCELLED: ConsumerOutcome.CANCELLED,
        }.get(event.reason, waiting)
    if isinstance(event, (WorkExpired, WorkCompleted)) and any(
        interest is waiting for interest in event.interests
    ):
        if isinstance(event, WorkExpired):
            return ConsumerOutcome.WORK_WAIT_EXHAUSTED
        if event.result is Result.SUCCESS:
            return ConsumerOutcome.COMPLETED_WITH_SUCCESS
        if event.result is Result.FAILURE:
            return ConsumerOutcome.COMPLETED_WITH_FAILURE
        if type(event.result) is Result:
            return ConsumerOutcome.COMPLETED_WITHOUT_KNOWLEDGE
    return waiting
