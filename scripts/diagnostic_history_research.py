"""Synthetic diagnostic contracts. One serialized owner, no traffic integration."""

from dataclasses import asdict, dataclass, replace
from enum import Enum
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile


@dataclass(frozen=True)
class Resource:
    authority: str
    protocol: str
    port: int

    def __post_init__(self):
        if (type(self.authority) is not str or not self.authority.isascii()
                or not self.authority.endswith(".test") or len(self.authority) > 63
                or not all(c in "abcdefghijklmnopqrstuvwxyz0123456789.-" for c in self.authority)
                or self.protocol not in {"tcp", "tls"} or type(self.port) is not int
                or not 1 <= self.port <= 65535):
            raise ValueError("invalid synthetic service identity")


@dataclass(frozen=True)
class Profile:
    schema: int
    family: str
    resolver: str

    def __post_init__(self):
        if (type(self.schema) is not int or self.schema != 1
                or self.family not in {"v4", "v6", "dual"}
                or self.resolver not in {"mode-a", "mode-b"}):
            raise ValueError("unsupported logical profile")


class Result(str, Enum):
    SUCCESS = "success"
    FAILURE = "failure"
    INCONCLUSIVE = "inconclusive"
    INVALID = "invalid"
    LOCAL_POLICY = "local-policy"


class QueuePriority(Enum):
    P3 = 0
    P2 = 1
    P1 = 2
    P0 = 3


class AppVisibility(Enum):
    FOREGROUND = "foreground"
    BACKGROUND = "background"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class QueueConditions:
    screen_on: bool
    charging: bool
    visibility: dict[str, AppVisibility]
    power_saving: bool = False
    metered_network: bool = False


@dataclass(frozen=True)
class Work:
    generation: int
    ticket: int
    resource: Resource
    question: str
    scope: str | None
    resource_revision: int
    app_version: int | None

    @property
    def key(self):
        return self.resource, self.question, self.scope


@dataclass(frozen=True)
class Interest:
    work: Work
    app: str


class ReleaseReason(Enum):
    RELEASED = "released"
    WAIT_EXHAUSTED = "wait-exhausted"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class InterestEnded:
    interest: Interest
    reason: ReleaseReason
    retired_work: bool


@dataclass(frozen=True)
class WorkExpired:
    interests: tuple[Interest, ...]


@dataclass(frozen=True)
class WorkCompleted:
    interests: tuple[Interest, ...]
    result: Result


@dataclass(frozen=True)
class Admission:
    status: str
    interest: Interest | None = None


@dataclass
class _Job:
    work: Work
    interests: dict[str, tuple[Interest, int, QueuePriority | None]]
    deadline: int | None  # None после передачи исполнителю.
    enqueued_at: int


@dataclass(frozen=True)
class Evidence:
    resource: Resource
    profile: Profile
    question: str
    result: Result
    origin: str
    observed_at: int
    count: int
    resource_revision: int = 0
    app: str | None = None
    app_version: int | None = None

    @property
    def key(self):
        return (self.resource, self.profile, self.question, self.result, self.origin,
                self.resource_revision, self.app, self.app_version)


QUESTIONS = {"connect", "handshake"}
ORIGINS = {"fixture", "controlled-check"}
CONFIRMED = {Result.SUCCESS, Result.FAILURE}
MAX_COUNT = 65535
MAX_VERSION_ENTRIES = 4096
APP_ID = re.compile(r"[a-z][a-z0-9-]{0,31}")


def valid_app(app):
    return type(app) is str and APP_ID.fullmatch(app) is not None


def valid_revision(revision):
    return type(revision) is int and 1 <= revision <= 2**31 - 1


def unique_fields(fields):
    result = dict(fields)
    if len(result) != len(fields):
        raise ValueError("duplicate history field")
    return result


class Diagnostics:
    """Current facts expire within a connection generation, history spans runs."""

    def __init__(self, *, ttl, retention, limit, pending_limit=32, active_limit=4,
                 interests_limit=128, interests_per_work=8, wait_limit=30):
        budgets = (pending_limit, active_limit, interests_limit, interests_per_work, wait_limit)
        if any(type(value) is not int or not 1 <= value <= 4096 for value in budgets):
            raise ValueError("invalid coordination budgets")
        lifetimes = dict(ttl) if type(ttl) is dict else dict.fromkeys(QUESTIONS, ttl)
        if (type(retention) is not int or type(limit) is not int or not 0 < limit <= 4096
                or lifetimes.keys() != QUESTIONS or any(type(value) is not int or not 0 < value < retention
                                                        for value in lifetimes.values())):
            raise ValueError("invalid history bounds")
        self._ttl, self.retention, self.limit = lifetimes, retention, limit
        self.generation = self.ticket = self.last_time = 0
        self.profile = None
        self.context_status = "unknown"
        self._jobs: dict[tuple[Resource, str, str | None], _Job] = {}
        self.pending_limit, self._active_limit = pending_limit, active_limit
        self.interests_limit, self.interests_per_work = interests_limit, interests_per_work
        self.wait_limit = wait_limit
        self._current = {}
        self._history = []
        self._app_versions = {}
        self._resource_revisions = {}

    @staticmethod
    def _set_version(registry, key, version):
        if registry.get(key, 1) == version:
            return False
        if version == 1:
            del registry[key]
        else:
            if key not in registry and len(registry) == MAX_VERSION_ENTRIES:
                raise ValueError("version registry budget exhausted")
            registry[key] = version
        return True

    def set_app_version(self, app, version):
        if not valid_app(app) or not valid_revision(version):
            raise ValueError("invalid application version")
        if not self._set_version(self._app_versions, app, version):
            return
        for job in list(self._jobs.values()):
            if app in job.interests:
                self.release(job.interests[app][0])
        self._current = {key: outcomes for key, outcomes in self._current.items() if key[2] != app}

    def set_resource_revision(self, resource, revision):
        if not isinstance(resource, Resource) or not valid_revision(revision):
            raise ValueError("invalid resource revision")
        if not self._set_version(self._resource_revisions, resource, revision):
            return
        for key in list(self._jobs):
            if key[0] == resource:
                del self._jobs[key]
        self._current = {key: outcomes for key, outcomes in self._current.items() if key[0] != resource}

    def select(self, candidates):
        possible = set(candidates)
        self.generation += 1
        self.profile = next(iter(possible)) if len(possible) == 1 else None
        self.context_status = "known" if self.profile else ("conflict" if possible else "unknown")
        self._jobs.clear()
        self._current.clear()

    def request(self, resource, question, app, priority, *, individual=False, allowed=True):
        interest = self.subscribe(resource, question, app, priority, individual=individual, allowed=allowed)
        return interest.work if interest else None

    def subscribe(self, resource, question, app, priority, *, individual=False, allowed=True):
        return self.admit(resource, question, app, priority, now=self.last_time,
                          individual=individual, allowed=allowed).interest

    def admit(self, resource, question, app, priority, *, now, individual=False, allowed=True,
              queue_class: QueuePriority | None = None):
        if (not isinstance(resource, Resource) or question not in QUESTIONS or not valid_app(app)
                or type(priority) is not int or not -255 <= priority <= 255
                or (queue_class is not None and not isinstance(queue_class, QueuePriority))):
            raise ValueError("invalid task")
        self._prune(now)
        scope = app if individual else None
        key = resource, question, scope
        job = self._jobs.get(key)
        if not allowed:
            if job is not None:
                self.cancel(job.work, app)
            return Admission("policy")
        if self.profile is None:
            return Admission("no-context")
        if job is not None and app in job.interests:
            interest = job.interests[app][0]
            job.interests[app] = interest, priority, queue_class
            return Admission("existing", interest)
        pending, _, interests = self.usage()
        if (job is not None and len(job.interests) >= self.interests_per_work
                or interests >= self.interests_limit):
            return Admission("interest-budget")
        status = "joined"
        if job is None:
            if pending >= self.pending_limit:
                return Admission("pending-budget")
            self.ticket += 1
            work = Work(self.generation, self.ticket, *key, self._resource_revisions.get(resource, 1),
                        self._app_versions.get(app, 1) if individual else None)
            job = self._jobs[key] = _Job(work, {}, now + self.wait_limit, now)
            status = "new"
        interest = Interest(job.work, app)
        job.interests[app] = interest, priority, queue_class
        return Admission(status, interest)

    def usage(self):
        """Report pending work, active work and current interests as immutable counts."""
        pending = interests = 0
        for job in self._jobs.values():
            pending += job.deadline is not None
            interests += len(job.interests)
        return pending, len(self._jobs) - pending, interests

    def dispatch(self, *, now, conditions: QueueConditions | None = None):
        self._prune(now)
        active = sum(job.deadline is None for job in self._jobs.values())
        if active >= self._active_limit:
            return None

        best = None
        best_key = None
        for job in self._jobs.values():
            if job.deadline is None:
                continue
            priority = self._dispatch_priority(job, now, conditions)
            if priority is None:
                continue
            key = *priority, -job.work.ticket
            if best_key is None or key > best_key:
                best, best_key = job, key
        if best is None:
            return None
        best.deadline = None
        return best.work

    def _dispatch_priority(self, job, now, conditions):
        if conditions is None:
            return (self.priority(job.work),)
        priorities = []
        aging = (now - job.enqueued_at) // 600
        defer_low = conditions.power_saving or conditions.metered_network
        for app, (_, priority, queue_class) in job.interests.items():
            # В модели старение меняет ранг сортировки. Допуск смотрит на явный класс.
            if defer_low and queue_class in (QueuePriority.P2, QueuePriority.P3):
                continue
            if queue_class is QueuePriority.P0:
                priorities.append((queue_class.value, priority))
            elif (conditions.screen_on or conditions.charging
                  or conditions.visibility.get(app) is AppVisibility.FOREGROUND):
                # Без явного класса сохраняется числовой порядок без старения.
                rank = -1 if queue_class is None else min(QueuePriority.P1.value, queue_class.value + aging)
                priorities.append((rank, priority))
        return max(priorities, default=None)

    def _job(self, work):
        job = self._jobs.get(work.key)
        return job if job and job.work is work else None

    def _interests(self, interest):
        job = self._job(interest.work)
        binding = job.interests.get(interest.app) if job else None
        return job.interests if binding and binding[0] is interest else None

    def priority(self, work):
        job = self._job(work)
        return max(priority for _, priority, _ in job.interests.values()) if job else None

    def reprioritize(self, interest, priority):
        if type(priority) is not int or not -255 <= priority <= 255:
            raise ValueError("invalid priority")
        interests = self._interests(interest)
        if interests is None:
            return False
        _, _, queue_class = interests[interest.app]
        interests[interest.app] = interest, priority, queue_class
        return True

    def release(self, interest):
        """A consumer may finish waiting or withdraw. Return whether the task retired."""
        event = self.release_event(interest)
        return event is not None and event.retired_work

    def release_event(self, interest: Interest, *,
                      wait_exhausted: bool = False) -> InterestEnded | None:
        """Принять адресное снятие, в том числе по внешнему сигналу исчерпания ожидания."""
        if type(wait_exhausted) is not bool:
            raise ValueError("invalid wait exhaustion signal")
        reason = ReleaseReason.WAIT_EXHAUSTED if wait_exhausted else ReleaseReason.RELEASED
        return self._end_interest(interest, reason)

    def _end_interest(self, interest: Interest, reason: ReleaseReason) -> InterestEnded | None:
        interests = self._interests(interest)
        if interests is None:
            return None
        del interests[interest.app]
        retired_work = not interests
        if retired_work:
            del self._jobs[interest.work.key]
        return InterestEnded(interest, reason, retired_work)

    def cancel(self, work, app):
        """Immediate withdrawal by the serialized owner. Delayed events use Interest."""
        event = self.cancel_event(work, app)
        return event is not None and event.retired_work

    def cancel_event(self, work: Work, app: str) -> InterestEnded | None:
        """Немедленная отмена текущего интереса владельцем в том же проходе сериализации."""
        job = self._job(work)
        if job is None or app not in job.interests:
            return None
        return self._end_interest(job.interests[app][0], ReleaseReason.CANCELLED)

    def expire_pending(self, *, now):
        """Expose removals when the serialized owner services its deadline timer."""
        return tuple(job.work for job in self._prune(now))

    def expire_pending_events(self, *, now: int) -> tuple[WorkExpired, ...]:
        return tuple(WorkExpired(tuple(binding[0] for binding in job.interests.values()))
                     for job in self._prune(now))

    def _prune(self, now: int) -> tuple[_Job, ...]:
        if type(now) is not int or now < self.last_time:
            raise ValueError("invalid or regressing clock")
        self.last_time = now
        expired = tuple(job for job in self._jobs.values()
                        if job.deadline is not None and now >= job.deadline)
        for job in expired:
            del self._jobs[job.work.key]
        self._history = [row for row in self._history if 0 <= now - row.observed_at < self.retention]
        for key, outcomes in list(self._current.items()):
            ttl = self._ttl[key[1]]
            active = {result: stamp for result, stamp in outcomes.items() if 0 <= now - stamp < ttl}
            if active:
                self._current[key] = active
            else:
                del self._current[key]
        return expired

    def finish(self, work, result, origin, *, now):
        return self.finish_event(work, result, origin, now=now) is not None

    def finish_event(self, work: Work, result: Result, origin: str, *, now: int) -> WorkCompleted | None:
        if not self._job(work):
            return None
        if not isinstance(result, Result) or origin not in ORIGINS:
            raise ValueError("unsupported observation")
        if result == Result.LOCAL_POLICY and work.scope is None:
            return None
        self._prune(now)
        job = self._job(work)
        if job is None or job.deadline is not None:
            return None
        event = WorkCompleted(tuple(binding[0] for binding in job.interests.values()), result)
        del self._jobs[work.key]
        if result == Result.LOCAL_POLICY:
            return event
        if result in CONFIRMED:
            self._current.setdefault(work.key, {})[result] = now
            if len(self._current) > self.limit:
                oldest = min(self._current, key=lambda item: max(self._current[item].values()))
                del self._current[oldest]
        if work.scope is None or result in CONFIRMED:
            evidence = Evidence(work.resource, self.profile, work.question, result, origin, now, 1,
                                work.resource_revision, work.scope, work.app_version)
            self._remember(evidence)
        return event

    @property
    def history(self):
        return tuple(self._history)

    def _remember(self, evidence):
        for index, row in enumerate(self._history):
            if row.key == evidence.key:
                self._history[index] = replace(evidence, count=min(MAX_COUNT, row.count + 1))
                return
        self._history.append(evidence)
        if len(self._history) > self.limit:
            self._history.remove(min(self._history, key=lambda row: (row.result in CONFIRMED, row.observed_at)))

    def reusable(self, resource, questions, *, now, app=None):
        """Choose the fresh, unambiguous subset in precisely one evidence scope."""
        self._prune(now)
        result = {}
        for question in questions:
            outcomes = self._current.get((resource, question, app), {})
            if len(outcomes) == 1:
                result[question] = next(iter(outcomes))
        return result

    def lookup(self, resource, question, *, now, app=None):
        self._prune(now)
        results = self._current.get((resource, question, app), {})
        if len(results) > 1:
            return "conflict"
        if results:
            return next(iter(results)).value
        revision = self._resource_revisions.get(resource, 1)
        version = self._app_versions.get(app, 1) if app is not None else None
        if any((row.resource, row.profile, row.question, row.app, row.app_version)
               == (resource, self.profile, question, app, version) and row.result in CONFIRMED
               and (row.resource_revision == revision or row.resource_revision == 0 and app is None)
               for row in self._history):
            return "historical-candidate"
        return "unknown"

    def save(self, path, *, now):
        self._prune(now)
        path = Path(path)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            stage = Path(file.name)
            try:
                json.dump({"schema": 2, "history": [asdict(row) for row in self._history]}, file)
                file.close()
                stage.replace(path)
            finally:
                stage.unlink(missing_ok=True)

    def restore(self, path, *, now):
        if type(now) is not int or now < self.last_time:
            return False
        try:
            with Path(path).open(encoding="utf-8") as file:
                maximum = self.limit * 1024 + 1024
                raw = file.read(maximum + 1)
                if len(raw) > maximum:
                    raise ValueError("oversized history")
                document = json.loads(raw, object_pairs_hook=unique_fields)
            if (type(document) is not dict or set(document) != {"schema", "history"}
                    or type(document["schema"]) is not int or document["schema"] not in {1, 2}):
                raise ValueError("invalid history schema")
            if type(document["history"]) is not list or len(document["history"]) > self.limit:
                raise ValueError("invalid history length")
            rows = []
            keys = set()
            expected = {"resource", "profile", "question", "result", "origin", "observed_at", "count"}
            if document["schema"] == 2:
                expected |= {"resource_revision", "app", "app_version"}
            for item in document["history"]:
                if type(item) is not dict:
                    raise ValueError("invalid history entry")
                if item.keys() != expected:
                    raise ValueError("invalid history fields")
                row = Evidence(**{**item, "resource": Resource(**item["resource"]),
                                  "profile": Profile(**item["profile"]), "result": Result(item["result"])})
                legacy = type(row.resource_revision) is int and row.resource_revision == 0
                shared = row.app is None and row.app_version is None
                individual = (valid_app(row.app) and valid_revision(row.app_version)
                              and not legacy and row.result in CONFIRMED)
                if (not (shared or individual) or not (legacy or valid_revision(row.resource_revision))
                        or row.result == Result.LOCAL_POLICY or row.question not in QUESTIONS
                        or row.origin not in ORIGINS or type(row.count) is not int
                        or not 1 <= row.count <= MAX_COUNT or type(row.observed_at) is not int
                        or not 0 <= row.observed_at <= now or row.key in keys):
                    raise ValueError("invalid history entry")
                keys.add(row.key)
                rows.append(row)
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            return False
        snapshots = {row.key: row for row in self._history}
        for row in rows:
            prior = snapshots.get(row.key)
            snapshots[row.key] = (row if prior is None else replace(
                row, count=max(row.count, prior.count), observed_at=max(row.observed_at, prior.observed_at)))
        self._history = list(snapshots.values())
        self._prune(now)
        if len(self._history) > self.limit:
            ranked = sorted(reversed(self._history),
                            key=lambda row: (row.result in CONFIRMED, row.observed_at), reverse=True)
            keep = {row.key for row in ranked[:self.limit]}
            self._history = [row for row in self._history if row.key in keep]
        return True


@dataclass
class Coverage:
    """Consumer-side summary; sealing requires an independent expected count."""

    limit: int
    accepted: int = 0
    dropped: int = 0
    consumed: int = 0
    discarded: int = 0
    credible: int = 0
    faults: int = 0
    degraded: bool = False
    sealed: bool = False
    consumer_stopped: bool = False

    def __post_init__(self):
        if type(self.limit) is not int or self.limit <= 0:
            raise ValueError("invalid counter bound")

    def _increment(self, name):
        if self.sealed:
            raise ValueError("coverage already sealed")
        value = getattr(self, name)
        if value == self.limit:
            self.degraded = True
        else:
            setattr(self, name, value + 1)

    def offered(self, accepted):
        self._increment("accepted" if accepted and not self.consumer_stopped else "dropped")

    def consumed_event(self, *, credible, fault):
        if self.consumed + self.discarded >= self.accepted:
            raise ValueError("event without admission")
        self._increment("consumed")
        if credible:
            self._increment("credible")
            if fault:
                self._increment("faults")

    def stopped(self):
        if self.sealed:
            raise ValueError("coverage already sealed")
        self.consumer_stopped = True
        self.discarded = self.accepted - self.consumed
        self.degraded = True

    def seal(self, expected):
        if self.sealed:
            raise ValueError("coverage already sealed")
        if type(expected) is not int or expected <= 0:
            raise ValueError("expected coverage required")
        self.sealed = True
        complete = (not (self.dropped or self.discarded or self.degraded)
                    and self.credible == self.consumed == self.accepted == expected)
        return complete, "observed-fault" if self.faults else ("no-fault-in-window" if complete else "unknown")
