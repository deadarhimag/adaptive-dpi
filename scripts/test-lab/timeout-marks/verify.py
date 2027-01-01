"""Автономная сверка первички T05 с существующей фикстурой и принятым T04."""

import argparse
from contextlib import redirect_stdout
from importlib.util import module_from_spec, spec_from_file_location
from io import BytesIO, StringIO
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


FIELDS = ("owner", "kind", "type", "session", "protocol", "sequence", "tickNanos")


def load_module(name, path):
    spec = spec_from_file_location(name, path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read_marks(path, expected):
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert all(row.keys() == set(FIELDS) for row in rows)
    assert [tuple(row[key] for key in FIELDS) for row in rows] == expected
    return rows


def trace(rows, session, clock):
    scoped = [row for row in rows if row["session"] == session]
    protocol = scoped[0]["protocol"]
    events = []
    for row in scoped:
        if row["type"] == "RELAY_IDLE_REARM":
            continue
        event = {"id": f"m{row['sequence']}", "clock": clock, "tick": row["tickNanos"],
                 "after": [], "kind": row["kind"]}
        if event["kind"] == "expire":
            event["timer"] = row["type"]
        if event["kind"] == "witness":
            event["code"] = row["type"]
        events.append(event)
    return {"schema": "t04-trace-v1", "scope": {
        "run": "synthetic", "generation": "sample", "flow": f"{clock}-{session}", "protocol": protocol,
    }, "events": events}


def check_fixture(fixture):
    """Запускает обработчики существующей фикстуры с подставным вводом-выводом."""
    for owner in (fixture.LongTcpFixture, fixture.TcpEcho):
        for outcome in (TimeoutError, ConnectionResetError, None):
            def read_outcome(_limit):
                if outcome is not None:
                    raise outcome()
                return b""

            reads = iter((b"I",))
            handler = SimpleNamespace(
                server=SimpleNamespace(),
                request=SimpleNamespace(settimeout=lambda _: None, recv=read_outcome),
                rfile=SimpleNamespace(read=lambda limit: next(reads, None) or read_outcome(limit)),
                wfile=BytesIO(),
            )
            stdout = StringIO()
            with redirect_stdout(stdout), patch.object(fixture.time, "monotonic_ns", return_value=900):
                owner.handle(handler)
            rows = [json.loads(line.removeprefix("TCP_EVENT ")) for line in stdout.getvalue().splitlines()]
            finishes = [row for row in rows if row["event"] == "finish"]
            assert len(finishes) == 1
            assert finishes[0]["error"] == (outcome.__name__ if outcome else None)
            assert finishes[0]["monotonicNs"] == 900
    print("PASS T05-FIXTURE-BRANCH: 6 исходов существующих обработчиков без сокетов")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("relay", "fixture", "fixture-source", "t04", "report"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    relay = read_marks(args.relay, [
        ("RELAY", "witness", "UDP_RECEIVE_RETRY", 1, "UDP", 1, 1),
        ("RELAY", "witness", "RELAY_IDLE_REARM", 1, "UDP", 2, 1),
        ("RELAY", "expire", "RELAY_UDP_IDLE", 1, "UDP", 3, 2),
        ("RELAY", "expire", "RELAY_TCP_IDLE", 2, "TCP", 4, 2),
        ("SCOPE", "stop", "STOP", 1, "UDP", 5, 3),
        ("SCOPE", "stop", "STOP", 3, "UDP", 6, 3),
        ("RELAY", "expire", "RELAY_UDP_FRAME", 3, "UDP", 7, 5_000_000_003),
        ("SCOPE", "stop", "STOP", 2, "TCP", 8, 5_000_000_003),
    ])
    host = read_marks(args.fixture, [("FIXTURE", "expire", "FIXTURE_TCP_IO", 1, "TCP", 1, 2)])
    print("PASS T05-WIRE: два потока, точные поля и независимые псевдонимы")
    check_fixture(load_module("transport_fixture", args.fixture_source))

    t04 = load_module("timeout_trace_t04", args.t04)
    equal_ticks = trace(relay, 3, "relay")
    equal_ticks["events"][1]["tick"] = equal_ticks["events"][0]["tick"]
    cases = {
        "udp-retry-idle": (trace(relay, 1, "relay"), "OBSERVATION_GAP", ["m3"], []),
        "tcp-idle": (trace(relay, 2, "relay"), "OBSERVATION_GAP", ["m4"], []),
        "late-frame": (trace(relay, 3, "relay"), "NO_PRE_STOP_EXPIRY", [], ["m7"]),
        "equal-ticks": (equal_ticks, "STOP_ORDER_UNKNOWN", [], []),
        "fixture-clock": (trace(host, 1, "fixture"), "STOP_UNOBSERVED", [], []),
    }
    results = {}
    for name, (source, reason, minima, late) in cases.items():
        report = t04.classify(source)
        assert (report["status"], report["reason"], report["pre_stop_minima"], report["after_stop"]) == (
            "UNKNOWN", reason, minima, late,
        )
        results[name] = {"trace": source, "report": report}
    args.report.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print("PASS T05-T04: 5/5, UNKNOWN сохранён во всех неподтверждённых случаях")


if __name__ == "__main__":
    main()
