"""Bounded statistics and observation handoff for synthetic diagnostic fixtures."""

from collections import deque
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import date, timedelta
from fractions import Fraction
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from diagnostic_history_research import Coverage, Profile, Resource, unique_fields, valid_app


@dataclass(frozen=True)
class Metric:
    unit: str
    owner: str
    ratio: bool = False
    scope: str = "any"
    properties: frozenset[str] = frozenset()


CHECK_PROPERTIES = frozenset({"connect", "handshake", "exchange"})
METRICS = {
    "transport-success": Metric("operations", "transport", True, properties=CHECK_PROPERTIES),
    "resource-access": Metric("checks", "resource", True, "shared", CHECK_PROPERTIES),
    "app-compatibility": Metric("checks", "application", True, "individual", CHECK_PROPERTIES),
    "local-block": Metric("decisions", "policy"),
    "network-failure": Metric("observations", "transport"),
    "internal-refusal": Metric("decisions", "coordinator"),
    "unknown-result": Metric("observations", "diagnostics"),
    "shared-completion": Metric("tasks", "coordinator", scope="shared"),
    "individual-completion": Metric("tasks", "coordinator", scope="individual"),
    "reuse-properties": Metric("properties", "knowledge", True, "individual"),
    "filtered-domain": Metric("decisions", "policy", True),
    "transfer-bytes": Metric("bytes", "transport"),
    "process-cpu": Metric("nanoseconds", "measurement", scope="shared"),
}
REASONS = frozenset({"queue-loss", "consumer-stop", "counter-saturation", "invalid-evidence",
                     "duplicate", "conflict", "ordinal-gap", "window-gap", "legacy-unqualified",
                     "history-boundary", "resolution", "mixed-properties", "no-window"})
MAX_COUNTER = 2**53 - 1
EPOCH = date(1970, 1, 1)
LAST_HOUR = (date.max - EPOCH).days * 24 - 24 * 32


def integer(value, *, minimum=0, maximum=MAX_COUNTER):
    return type(value) is int and minimum <= value <= maximum


def _metric_definition(metric):
    return METRICS.get(metric) if type(metric) is str else None


def _snapshot_value(value, base):
    if value is None or type(value) is base:
        return value
    if not isinstance(value, base):
        raise ValueError("invalid series")
    try:
        # Снимок хранит поля, но не класс. Проверяем исходные значения до
        # возможной нормализации в конструкторе подкласса и сохраняем его проверки.
        result = base(**{f.name: getattr(value, f.name) for f in fields(value)})
        replace(value)
    except TypeError as exc:
        raise ValueError("incompatible snapshot fields") from exc
    return result


@dataclass(frozen=True)
class Series:
    metric: str
    resource: Resource | None = None
    profile: Profile | None = None
    app: str | None = None
    property: str | None = None

    def __post_init__(self):
        if self.resource is not None and type(self.resource) is not Resource:
            object.__setattr__(self, "resource", _snapshot_value(self.resource, Resource))
        if self.profile is not None and type(self.profile) is not Profile:
            object.__setattr__(self, "profile", _snapshot_value(self.profile, Profile))
        self._validate()

    def _validate(self):
        definition = _metric_definition(self.metric)
        if (definition is None or self.resource is not None and type(self.resource) is not Resource
                or self.profile is not None and type(self.profile) is not Profile
                or self.app is not None and not valid_app(self.app)):
            raise ValueError("invalid series")
        if self.property is not None and (
                type(self.property) is not str or self.property not in definition.properties):
            raise ValueError("invalid metric property")
        scope = definition.scope
        if (scope == "shared" and self.app is not None) or (scope == "individual" and self.app is None):
            raise ValueError("invalid metric scope")
        # У базовых Resource и Profile __post_init__ только проверяет поля.
        try:
            if self.resource is not None:
                Resource.__post_init__(self.resource)
            if self.profile is not None:
                Profile.__post_init__(self.profile)
        except TypeError as exc:
            raise ValueError("invalid nested series field") from exc
        return definition


@dataclass(frozen=True)
class Delta:
    series: Series
    value: int
    denominator: int = 0

    def __post_init__(self):
        if type(self.series) is not Series:
            object.__setattr__(self, "series", _snapshot_value(self.series, Series))
        validate_measurement(self.series, self.value, self.denominator)


def validate_measurement(series, value, denominator, *, legacy=False):
    if type(series) is not Series or not integer(value) or not integer(denominator):
        raise ValueError("invalid delta")
    definition = series._validate()
    if definition.properties and series.property is None and not legacy:
        raise ValueError("missing diagnostic property")
    if (definition.ratio and value > denominator) or (not definition.ratio and denominator):
        raise ValueError("invalid denominator")


@dataclass(frozen=True)
class Event:
    generation: int
    window: int
    ordinal: int
    delta: Delta
    observation_id: tuple[int, int]
    producer: str
    credible: bool = True
    fault: bool = False


@dataclass(frozen=True)
class Quality:
    expected: int | None
    observed: int | None
    fault: bool
    reasons: frozenset[str] = frozenset()

    def __post_init__(self):
        counts = self.expected, self.observed
        if (any(n is not None and (type(n) is not int or n < 0) for n in counts)
                or (self.expected is None) != (self.observed is None)
                or (self.expected is not None and self.observed > self.expected)
                or type(self.fault) is not bool or (self.fault and self.observed == 0)
                or type(self.reasons) is not frozenset or not self.reasons <= REASONS):
            raise ValueError("invalid observation quality")
        if self.observed is not None and self.observed < self.expected:
            object.__setattr__(self, "reasons", self.reasons | {"ordinal-gap"})

    def combine(self, other, *, bound=None):
        reasons = self.reasons | other.reasons

        def total(a, b):
            return None if a is None or b is None else a + b

        expected = total(self.expected, other.expected)
        observed = total(self.observed, other.observed)
        if bound is not None and any(n is not None and n > bound for n in (expected, observed)):
            reasons |= {"counter-saturation"}
            expected = None if expected is None else min(expected, bound)
            observed = None if observed is None else min(observed, bound)
        return Quality(expected, observed, self.fault or other.fault, reasons)


@dataclass(frozen=True)
class SealedWindow:
    generation: int
    sequence: int
    hour: int
    quality: Quality
    deltas: tuple[Delta, ...]

    @property
    def complete(self):
        return not self.quality.reasons and self.quality.expected == self.quality.observed

    @property
    def conclusion(self):
        if self.quality.fault:
            return "observed-fault"
        return "no-fault-in-window" if self.complete else "unknown"

    def __post_init__(self):
        self.validate()

    def validate(self):
        if (not integer(self.generation, minimum=1) or not integer(self.sequence, minimum=1)
                or not integer(self.hour, maximum=LAST_HOUR)
                or not isinstance(self.quality, Quality) or type(self.deltas) is not tuple
                or not integer(self.quality.expected, minimum=1, maximum=4096)
                or not integer(self.quality.observed, maximum=self.quality.expected)
                or len(self.deltas) != self.quality.observed
                or any(not isinstance(delta, Delta) for delta in self.deltas)):
            raise ValueError("invalid sealed window")
        # Reuse the same checks for an independently supplied window before mutating the store.
        checked = Quality(self.quality.expected, self.quality.observed, self.quality.fault, self.quality.reasons)
        if checked != self.quality:
            raise ValueError("unqualified sealed window")
        for delta in self.deltas:
            validate_measurement(delta.series, delta.value, delta.denominator)


class ObservationWindow:
    """A bounded in-memory link; the producer supplies a separate final extent."""

    def __init__(self, *, generation, sequence, hour, capacity, extent_limit=128):
        values = (generation, sequence, capacity, extent_limit)
        if (not all(integer(value, minimum=1) for value in values) or not integer(hour, maximum=LAST_HOUR)
                or not capacity <= extent_limit <= 4096):
            raise ValueError("invalid window")
        self.generation, self.sequence, self.hour = generation, sequence, hour
        self.capacity = capacity
        self._coverage = Coverage(extent_limit)
        self._queue = deque()
        self._seen = {}
        self._final_extent = None
        self._reasons = set()

    def offer(self, event):
        if (self._final_extent is not None or self._coverage.consumer_stopped
                or (event.generation, event.window) != (self.generation, self.sequence)):
            return False
        valid = (integer(event.ordinal, minimum=1, maximum=self._coverage.limit)
                 and type(event.observation_id) is tuple and len(event.observation_id) == 2
                 and all(integer(value, minimum=1) for value in event.observation_id)
                 and event.observation_id[0] == self.sequence
                 and isinstance(event.delta, Delta) and type(event.credible) is bool and type(event.fault) is bool
                 and isinstance(event.delta.series, Series))
        if valid:
            definition = _metric_definition(event.delta.series.metric)
            valid = definition is not None and event.producer == definition.owner
        accepted = valid and len(self._queue) < self.capacity
        if not accepted:
            self._reasons.add("queue-loss" if valid else "invalid-evidence")
        self._coverage.offered(accepted)
        if accepted:
            self._queue.append(event)
        return accepted

    def end_input(self, expected):
        if self._final_extent is not None or not integer(expected, minimum=1, maximum=self._coverage.limit):
            raise ValueError("invalid producer extent")
        self._final_extent = expected

    def consume(self):
        if not self._queue:
            return False
        event = self._queue.popleft()
        duplicate = event.ordinal in self._seen
        original = self._seen.get(event.ordinal)
        valid = not duplicate and event.credible
        if self._coverage.consumed + self._coverage.discarded < self._coverage.accepted:
            self._coverage.consumed_event(credible=valid, fault=event.fault)
        if not event.credible:
            self._reasons.add("invalid-evidence")
        if not duplicate:
            self._seen[event.ordinal] = event
        else:
            self._reasons.add("duplicate")
            if original != event:
                self._reasons.add("conflict")
                self._seen[event.ordinal] = None
        return True

    def stop(self):
        if self._coverage.degraded and not self._coverage.consumer_stopped:
            self._reasons.add("counter-saturation")
        self._coverage.stopped()
        self._reasons.add("consumer-stop")
        self._queue.clear()

    def seal(self):
        if self._final_extent is None or self._queue:
            raise ValueError("wait for producer boundary and drain")
        reasons = self._reasons.copy()
        if self._coverage.degraded and not self._coverage.consumer_stopped:
            reasons.add("counter-saturation")
        facts = {}
        for ordinal, event in self._seen.items():
            if ordinal > self._final_extent:
                reasons.add("invalid-evidence")
            elif event is not None and event.credible:
                series = event.delta.series
                validate_measurement(series, event.delta.value, event.delta.denominator)
                key = series.metric, series.property, event.observation_id
                item = event.delta, event.fault
                if key not in facts:
                    facts[key] = item
                else:
                    reasons.add("duplicate")
                    if facts[key] != item:
                        reasons.add("conflict")
                        facts[key] = None
        validated = [item for item in facts.values() if item is not None]
        if len(validated) != self._final_extent:
            reasons.add("ordinal-gap")
        quality = Quality(self._final_extent, len(validated), any(fault for _, fault in validated),
                          frozenset(reasons))
        result = SealedWindow(self.generation, self.sequence, self.hour, quality,
                              tuple(delta for delta, _ in validated))
        self._coverage.seal(self._final_extent)
        return result


@dataclass
class Bucket:
    width: int
    quality: Quality
    rows: dict[Series, tuple[int, int]]


@dataclass(frozen=True)
class Aggregate:
    value: int | None
    denominator: int | None
    quality: str
    coverage: Quality = field(default=Quality(None, None, False), compare=False)
    available_from_hour: int | None = field(default=None, compare=False)

    @property
    def fraction(self):
        if self.quality == "complete" and self.denominator:
            return Fraction(self.value, self.denominator)
        return None

    def to_wire(self):
        """Exact decimal integers, including when the consumer uses IEEE-754."""
        def number(value):
            return None if value is None else str(value)

        if self.coverage.reasons & {"history-boundary", "resolution", "window-gap"}:
            calendar = "partial"
        else:
            calendar = "unknown" if "no-window" in self.coverage.reasons else "unproven"
        return {"value": number(self.value), "denominator": number(self.denominator),
                "quality": self.quality, "expected": number(self.coverage.expected),
                "observed": number(self.coverage.observed), "faultObserved": self.coverage.fault,
                "reasons": sorted(self.coverage.reasons), "calendarCoverage": calendar,
                "coverageScope": "window", "availableFromUtcHour": self.available_from_hour}


def period_bounds(period, hour):
    if not integer(hour, maximum=LAST_HOUR):
        raise ValueError("invalid UTC hour")
    day_start = hour - hour % 24
    if period == "all":
        return 0, hour + 1
    if period == "hour":
        return hour, hour + 1
    if period == "day":
        return day_start, day_start + 24
    day = EPOCH + timedelta(days=day_start // 24)
    if period == "week":
        start = max(0, day_start - 24 * day.weekday())
        return start, day_start + 24 * (7 - day.weekday())
    if period == "month":
        start = day.replace(day=1)
        end = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
        return (start - EPOCH).days * 24, (end - EPOCH).days * 24
    raise ValueError("unknown period")


class Statistics:
    """Versioned summaries of disjoint UTC hours and older UTC days."""

    RECENT_HOURS = 48
    RETAIN_HOURS = 24 * 366

    def __init__(self, *, limit, counter_limit=MAX_COUNTER):
        if not integer(limit, minimum=1, maximum=4096) or not integer(counter_limit, minimum=1):
            raise ValueError("invalid statistics bounds")
        self.limit, self.counter_limit = limit, counter_limit
        self.byte_limit = limit * 1024 + 1024
        self.generation = 1
        self._last_sequence = 0
        self._last_hour = None
        self._discard_before = 0
        self._buckets = {}

    def _add(self, bucket, series, n, d):
        old_n, old_d = bucket.rows.get(series, (0, 0))
        n, d = old_n + n, old_d + d
        if max(n, d) > self.counter_limit:
            bucket.quality = replace(bucket.quality, reasons=bucket.quality.reasons | {"counter-saturation"})
        bucket.rows[series] = min(self.counter_limit, n), min(self.counter_limit, d)

    def _compact(self):
        cutoff = self._last_hour - self.RECENT_HOURS
        for hour in sorted(self._buckets):
            day_start = hour - hour % 24
            bucket = self._buckets[hour]
            if bucket.width == 1 and day_start + 24 <= cutoff:
                # Remove the hour before finding the day, since their keys may coincide.
                del self._buckets[hour]
                day = self._buckets.setdefault(day_start, Bucket(24, Quality(0, 0, False), {}))
                day.quality = day.quality.combine(bucket.quality, bound=MAX_COUNTER)
                for series, (n, d) in bucket.rows.items():
                    self._add(day, series, n, d)
        retain = self._last_hour - self.RETAIN_HOURS
        size = sum(1 + len(bucket.rows) for bucket in self._buckets.values())
        for hour in sorted(self._buckets):
            bucket = self._buckets[hour]
            if size <= self.limit and hour + bucket.width > retain:
                break
            if hour == self._last_hour and size > self.limit:
                while size > self.limit:
                    bucket.rows.pop(next(reversed(bucket.rows)))
                    size -= 1
                bucket.quality = replace(bucket.quality, reasons=bucket.quality.reasons | {"history-boundary"})
                break
            size -= 1 + len(bucket.rows)
            self._discard_before = max(self._discard_before, hour + bucket.width)
            del self._buckets[hour]

    def advance_generation(self, generation):
        if not integer(generation, minimum=self.generation + 1):
            raise ValueError("generation must advance")
        self.generation = generation

    def ingest(self, window):
        if type(window) is not SealedWindow:
            raise ValueError("expected a sealed observation window")
        window.validate()
        if window.generation != self.generation or window.sequence <= self._last_sequence:
            return False
        gap = window.sequence != self._last_sequence + 1
        self._last_sequence = window.sequence
        if self._last_hour is not None and window.hour < self._last_hour:
            self._discard_before = max(self._discard_before, self._last_hour + 1)
            return False
        if gap:
            self._discard_before = max(self._discard_before, window.hour)
        self._last_hour = window.hour
        bucket = self._buckets.setdefault(window.hour, Bucket(1, Quality(0, 0, False), {}))
        quality = window.quality
        if gap:
            quality = replace(quality, reasons=quality.reasons | {"window-gap"})
        bucket.quality = bucket.quality.combine(quality, bound=MAX_COUNTER)
        for delta in window.deltas:
            self._add(bucket, delta.series, delta.value, delta.denominator)
        self._compact()
        return True

    def query(self, metric, start, end, *, app=None, resource=None, profile=None, property=None):
        definition = METRICS[metric]
        resource = _snapshot_value(resource, Resource)
        profile = _snapshot_value(profile, Profile)
        if not integer(start) or not integer(end) or start >= end:
            raise ValueError("invalid UTC interval")
        value = denominator = 0
        properties = set()
        quality = Quality(0, 0, False)
        seen_window = False
        reasons = {"history-boundary"} if start < self._discard_before else set()
        if property is not None and property not in definition.properties:
            raise ValueError("invalid query property")
        for hour, bucket in self._buckets.items():
            if hour >= end or hour + bucket.width <= start:
                continue
            if start > hour or end < hour + bucket.width:
                reasons.add("resolution")
                continue
            seen_window = True
            quality = quality.combine(bucket.quality)
            for series, (n, d) in bucket.rows.items():
                if (series.metric == metric and (app is None or app == series.app)
                        and (resource is None or resource == series.resource)
                        and (profile is None or profile == series.profile)
                        and (property is None or property == series.property)):
                    properties.add(series.property)
                    value += n
                    denominator += d
        if not seen_window:
            quality = Quality(None, None, False)
        incomplete = bool(reasons or quality.reasons)
        if not seen_window:
            reasons.add("no-window")
        if len(properties) > 1:
            reasons.add("mixed-properties")
            incomplete = True
        quality = replace(quality, reasons=quality.reasons | reasons)
        if not properties or len(properties) > 1 or definition.ratio and not denominator:
            return Aggregate(None, None, "partial" if incomplete else "unknown", quality, self._discard_before or None)
        return Aggregate(value, denominator if definition.ratio else None,
                         "partial" if incomplete else "complete", quality, self._discard_before or None)

    def clear(self, *, hour, through_sequence):
        """The owner fences every opened window up to the supplied sequence."""
        if not integer(hour, minimum=self._last_hour or 0, maximum=LAST_HOUR) or not integer(
                through_sequence, minimum=self._last_sequence):
            raise ValueError("invalid clear boundary")
        self._buckets.clear()
        self._last_hour = hour
        self._last_sequence = through_sequence
        self._discard_before = hour + 1

    def save(self, path):
        rows = [[hour, bucket.width, [bucket.quality.expected, bucket.quality.observed,
                                    bucket.quality.fault, sorted(bucket.quality.reasons)],
                 [[asdict(series), n, d] for series, (n, d) in bucket.rows.items()]]
                for hour, bucket in sorted(self._buckets.items())]
        data = json.dumps({"schema": 2, "generation": self.generation, "sequence": self._last_sequence,
                           "hour": self._last_hour,
                           "discardBefore": self._discard_before, "buckets": rows}, separators=(",", ":")).encode()
        if len(data) > self.byte_limit:
            raise ValueError("statistics byte budget")
        path = Path(path)
        file = NamedTemporaryFile(dir=path.parent, delete=False)
        staged = Path(file.name)
        try:
            with file:
                file.write(data)
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)

    def restore(self, path):
        if self._last_hour is not None:
            return False
        try:
            with Path(path).open("rb") as file:
                raw = file.read(self.byte_limit + 1)
            if len(raw) > self.byte_limit:
                return False
            data = json.loads(raw, object_pairs_hook=unique_fields)
            expected = {"schema", "generation", "sequence", "hour", "discardBefore", "buckets"}
            if (type(data) is not dict or data.keys() != expected
                    or type(data["schema"]) is not int or data["schema"] not in {1, 2}
                    or not integer(data["generation"], minimum=self.generation)
                    or not integer(data["sequence"]) or not integer(data["discardBefore"])
                    or data["hour"] is not None and not integer(data["hour"], maximum=LAST_HOUR)
                    or type(data["buckets"]) is not list):
                return False
            if (data["hour"] is None and (data["sequence"] or data["discardBefore"] or data["buckets"])
                    or data["hour"] is not None and (data["discardBefore"] > data["hour"] + 1
                    or not data["sequence"] and data["buckets"])):
                return False
            buckets = {}
            remaining = self.limit
            edge = 0
            for hour, width, evidence, rows in data["buckets"]:
                if (not integer(hour, minimum=edge, maximum=data["hour"]) or type(width) is not int
                        or width not in {1, 24} or width == 24 and (
                            hour % 24 or hour + 24 > data["hour"] - self.RECENT_HOURS)
                        or type(rows) is not list):
                    return False
                remaining -= 1 + len(rows)
                if remaining < 0:
                    return False
                edge = hour + width
                if data["schema"] == 1:
                    if type(evidence) is not bool:
                        return False
                    quality = Quality(None, None, False, frozenset({"legacy-unqualified"}))
                else:
                    expected_count, observed_count, fault, causes = evidence
                    if (not all(value is None or integer(value) for value in (expected_count, observed_count))
                            or expected_count is not None and observed_count is not None and observed_count > expected_count
                            or type(causes) is not list
                            or not causes and (not expected_count or observed_count != expected_count)):
                        return False
                    quality = Quality(expected_count, observed_count, fault, frozenset(causes))
                bucket = Bucket(width, quality, {})
                for key, n, d in rows:
                    fields = {**key}
                    fields["resource"] = Resource(**key["resource"]) if key["resource"] is not None else None
                    fields["profile"] = Profile(**key["profile"]) if key["profile"] is not None else None
                    series = Series(**fields)
                    if (series in bucket.rows or not integer(n, maximum=self.counter_limit)
                            or not integer(d, maximum=self.counter_limit)):
                        return False
                    validate_measurement(series, n, d, legacy="legacy-unqualified" in quality.reasons)
                    bucket.rows[series] = n, d
                buckets[hour] = bucket
        except (ValueError, TypeError, KeyError, OSError, RecursionError):
            return False
        self.generation = data["generation"]
        self._last_sequence, self._last_hour = data["sequence"], data["hour"]
        self._discard_before, self._buckets = data["discardBefore"], buckets
        return True
