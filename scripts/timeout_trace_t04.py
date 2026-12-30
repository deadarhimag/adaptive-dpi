"""Автономная атрибуция первого срабатывания по нормализованному следу T04."""

import argparse
from graphlib import CycleError, TopologicalSorter
from hashlib import sha256
from itertools import combinations
import json
from pathlib import Path
import re
import sys


TIMERS = {
    "TCP": {"HEV_TCP_IO": "HEV", "RELAY_TCP_IDLE": "RELAY", "FIXTURE_TCP_IO": "FIXTURE"},
    "UDP": {"HEV_UDP_IO": "HEV", "RELAY_UDP_IDLE": "RELAY", "RELAY_UDP_FRAME": "RELAY"},
}
FIELDS = {
    "expire": {"timer"},
    "cover": {"layer"},
    "gap": {"layer"},
    "stop": set(),
    "witness": {"code"},
}
WITNESS_CODES = {"TIMEOUT", "EOF", "RESET", "UDP_RECEIVE_RETRY", "HANDOFF"}
IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")
MAX_EVENTS = 256
MAX_BYTES = 256 * 1024


def require(condition, message):
    if not condition:
        raise ValueError(message)


def object_fields(value, fields, name):
    require(isinstance(value, dict) and value.keys() == fields, f"Неверные поля: {name}")


def identifier(value):
    return isinstance(value, str) and IDENTIFIER.fullmatch(value) is not None


def validate(trace):
    object_fields(trace, {"schema", "scope", "events"}, "trace")
    require(trace["schema"] == "t04-trace-v1", "Неизвестная версия следа")
    scope = trace["scope"]
    object_fields(scope, {"run", "generation", "flow", "protocol"}, "scope")
    require(all(identifier(value) for value in scope.values()), "Неверная область следа")
    require(scope["protocol"] in TIMERS, "Неизвестный протокол")
    timers = TIMERS[scope["protocol"]]
    layers = set(timers.values())
    rows = trace["events"]
    require(isinstance(rows, list) and len(rows) <= MAX_EVENTS, "Неверный размер следа")
    events = {}
    for event in rows:
        kind = event.get("kind") if isinstance(event, dict) else None
        require(isinstance(kind, str) and kind in FIELDS, "Неизвестный вид события")
        object_fields(event, {"id", "kind", "clock", "tick", "after"} | FIELDS[kind], kind)
        name = event["id"]
        require(identifier(name) and name not in events, "Неверный или повторный ID события")
        require(identifier(event["clock"]), "Неверный ID монотонных часов")
        require(type(event["tick"]) is int and 0 <= event["tick"] < 2**64, "Неверный отсчёт")
        after = event["after"]
        require(isinstance(after, list) and len(after) <= MAX_EVENTS
                and all(identifier(ref) for ref in after) and len(set(after)) == len(after),
                "Неверные ссылки причинного порядка")
        if kind == "expire":
            timer = event["timer"]
            require(isinstance(timer, str) and timer in timers, "Таймер вне протокола или фазы")
        elif kind in {"cover", "gap"}:
            layer = event["layer"]
            require(isinstance(layer, str) and layer in layers, "Наблюдатель вне протокола")
        elif kind == "witness":
            code = event["code"]
            require(isinstance(code, str) and code in WITNESS_CODES, "Неизвестная метка наблюдения")
        events[name] = event
    stops = [name for name, event in events.items() if event["kind"] == "stop"]
    require(len(stops) <= 1, "След содержит несколько эффективных Stop")
    return events, timers, stops[0] if stops else None


def predecessors(events):
    edges = {name: set(event["after"]) for name, event in events.items()}
    for refs in edges.values():
        require(refs <= events.keys(), "Ссылка за пределы следа")
    for left, right in combinations(events.values(), 2):
        if left["clock"] != right["clock"] or left["tick"] == right["tick"]:
            continue
        earlier, later = sorted((left, right), key=lambda event: event["tick"])
        edges[later["id"]].add(earlier["id"])
    closure = {}
    try:
        for name in TopologicalSorter(edges).static_order():
            closure[name] = edges[name].union(*(closure[ref] for ref in edges[name]))
    except CycleError as error:
        raise ValueError("Причинный порядок противоречит следу") from error
    return closure


def classify(trace):
    events, timers, stop = validate(trace)
    before = predecessors(events)
    expiries = sorted(name for name, event in events.items() if event["kind"] == "expire")
    late = [name for name in expiries if stop in before[name]]
    pre_stop = [name for name in expiries if stop is not None and name in before[stop]]
    unplaced = sorted(set(expiries) - set(pre_stop) - set(late))
    earliest = [name for name in pre_stop if not before[name].intersection(pre_stop)]
    report = {
        "schema": "t04-report-v1",
        "scope": trace["scope"],
        "status": "UNKNOWN",
        "reason": None,
        "first": None,
        "stop": stop,
        "pre_stop_minima": earliest,
        "after_stop": late,
        "unordered_to_stop": unplaced,
        "coverage": {},
        "missing_coverage": [],
    }
    if stop is None:
        report["reason"] = "STOP_UNOBSERVED"
    elif unplaced:
        report["reason"] = "STOP_ORDER_UNKNOWN"
    elif not earliest:
        report["reason"] = "NO_PRE_STOP_EXPIRY"
    elif len(earliest) > 1:
        report["reason"] = "EXPIRIES_UNORDERED"
    else:
        first = earliest[0]
        for layer in sorted(set(timers.values())):
            coverage = sorted(name for name, event in events.items()
                              if event["kind"] == "cover" and event["layer"] == layer
                              and first in before[name])
            gaps = [name for name, event in events.items()
                    if event["kind"] == "gap" and event["layer"] == layer
                    and first not in before[name]]
            if coverage and not gaps:
                report["coverage"][layer] = coverage
            else:
                report["missing_coverage"].append(layer)
        if report["missing_coverage"]:
            report["reason"] = "OBSERVATION_GAP"
        else:
            timer = events[first]["timer"]
            report.update(status="FIRST", reason="ORDER_AND_COVERAGE", first={
                "event": first, "timer": timer, "layer": timers[timer],
            })
    return report


def reject_duplicate_fields(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "Повторное поле JSON")
    return obj


def reject_constant(_value):
    raise ValueError("Нестандартное значение JSON")


def read_json(path):
    with path.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    require(len(raw) <= MAX_BYTES, "Превышен размер файла")
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=reject_duplicate_fields,
                     parse_constant=reject_constant)
    return raw, obj


def canonical(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("--check-report", type=Path)
    args = parser.parse_args(argv)
    try:
        raw, trace = read_json(args.trace)
        report = classify(trace)
        report["trace_sha256"] = sha256(raw).hexdigest()
        if args.check_report:
            _, claimed = read_json(args.check_report)
            require(canonical(claimed) == canonical(report), "Отчёт не совпадает с пересчётом")
            print("OK: отчёт совпадает с пересчётом", file=sys.stderr)
        else:
            print(canonical(report))
        return 0
    except (OSError, ValueError, RecursionError) as error:
        # Имена путей и содержимое недоверенного файла не включаются в ошибки.
        detail = str(error) if type(error) is ValueError else type(error).__name__
        print(f"Ошибка T04: {detail}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
