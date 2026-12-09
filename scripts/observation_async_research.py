"""Isolated TCP loopback cost probe for a bounded consumer on a separate CPython thread."""
import argparse
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from hashlib import shake_256
import json
from pathlib import Path
from queue import Empty, Full, Queue
import socket
from threading import Event as Signal, Thread
from time import perf_counter_ns, process_time_ns, sleep, thread_time_ns

from diagnostic_statistics_research import Delta, Event, ObservationWindow, Quality, SealedWindow, Series, Statistics


CAPACITY = 8
OPERATIONS = 512
MODES = ("off", "counter", "running", "slow", "stopped", "saturated")
FRAMES = [shake_256(index.to_bytes(2, "big")).digest(64) for index in range(OPERATIONS)]
DELTA = Delta(Series("transport-success", property="exchange"), 1, 1)


def exact(stream, expected):
    received = bytearray()
    while len(received) != len(expected):
        chunk = stream.recv(len(expected) - len(received))
        if not chunk:
            raise ValueError("premature EOF")
        received.extend(chunk)
    if received != expected:
        raise ValueError("unmatched payload")


def exchange(source, peer, frame):
    source.sendall(frame)
    exact(peer, frame)
    peer.sendall(frame)
    exact(source, frame)


def observe(mode, sequence, channel, finished, release, outcome):
    start_wall, start_cpu = perf_counter_ns(), thread_time_ns()
    # Only the consumer touches the history model and its bounded coverage.
    window = ObservationWindow(generation=sequence, sequence=1, hour=1, capacity=1,
                               extent_limit=OPERATIONS)
    release.wait(10)
    if mode == "stopped":
        window.stop()
    else:
        while not finished.is_set() or not channel.empty():
            try:
                item = channel.get(timeout=0.002)
            except Empty:
                continue
            assert window.offer(item)
            assert window.consume()
            if mode == "slow":
                sleep(0.001)
    window.end_input(OPERATIONS)
    outcome["window"] = window.seal()
    outcome["consumerWallNanos"] = perf_counter_ns() - start_wall
    outcome["consumerCpuNanos"] = thread_time_ns() - start_cpu


@contextmanager
def loopback_listener():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(3)
        yield listener


@contextmanager
def loopback_pair(listener=None):
    with loopback_listener() if listener is None else nullcontext(listener) as active:
        with socket.create_connection(active.getsockname(), timeout=3) as source, active.accept()[0] as peer:
            for stream in (source, peer):
                stream.settimeout(3)
                stream.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            yield source, peer


def trial(mode, round_id, *, before_exchange=None, after_exchange=None, open_pair=loopback_pair):
    channel, finished, release = Queue(CAPACITY), Signal(), Signal()
    outcome = {}
    asynchronous = mode not in {"off", "counter"}
    worker = Thread(target=observe, args=(mode, round_id + 1, channel, finished, release, outcome),
                    daemon=True, name="research-window-consumer") if asynchronous else None
    if mode != "saturated":
        release.set()
    if worker:
        worker.start()
    counted = offered = dropped = 0
    try:
        with open_pair() as (source, peer):
            start, cpu, producer = perf_counter_ns(), process_time_ns(), thread_time_ns()
            for ordinal, frame in enumerate(FRAMES, 1):
                if before_exchange is not None:
                    before_exchange(ordinal)
                exchange(source, peer, frame)
                if after_exchange is not None:
                    after_exchange(ordinal, perf_counter_ns())
                if mode == "counter":
                    counted += 1
                if worker:
                    if mode == "stopped":
                        dropped += 1
                        continue
                    try:
                        channel.put_nowait(Event(round_id + 1, 1, ordinal, DELTA,
                                                 (1, ordinal), "transport"))
                        offered += 1
                    except Full:
                        dropped += 1
            wall, cpu, producer = perf_counter_ns() - start, process_time_ns() - cpu, thread_time_ns() - producer
    finally:
        finishing = perf_counter_ns()
        finished.set()
        release.set()
        if worker:
            worker.join(timeout=5)
            assert not worker.is_alive(), "consumer did not terminate"
    after_path = perf_counter_ns() - finishing
    if worker:
        assert "window" in outcome
        window = outcome.pop("window")
        if dropped and mode != "stopped":
            window = replace(window, quality=replace(window.quality, reasons=window.quality.reasons | {"queue-loss"}))
        assert offered + dropped == OPERATIONS and channel.empty()
        assert window.quality.observed == offered
        assert window.complete == (dropped == 0)
        if dropped:
            assert window.conclusion == "unknown"
        if mode == "saturated":
            assert offered == CAPACITY and dropped == OPERATIONS - CAPACITY
        if mode == "stopped":
            assert offered == 0 and "consumer-stop" in window.quality.reasons
        stats = Statistics(limit=4)
        stats.advance_generation(round_id + 1)
        assert stats.ingest(window)
        current = stats.query("transport-success", 1, 2, property="exchange")
        if dropped:
            assert current.quality != "complete"
        else:
            assert current.denominator == OPERATIONS
        stats.advance_generation(round_id + 2)
        late = replace(window, sequence=2)
        assert not stats.ingest(late), "stale generation contaminated current statistics"
        fresh = ObservationWindow(generation=round_id + 2, sequence=2, hour=2, capacity=1)
        assert fresh.offer(Event(round_id + 2, 2, 1, DELTA, (2, 1), "transport"))
        assert fresh.consume()
        fresh.end_input(1)
        assert stats.ingest(fresh.seal())
        outcome.update(quality=current.to_wire(), conclusion=window.conclusion, staleGenerationRejected=True)
    return {**outcome, "round": round_id, "mode": mode, "verifiedExchanges": OPERATIONS,
            "bidirectionalPayloadBytes": OPERATIONS * 128, "pathWallNanos": wall, "pathProcessCpuNanos": cpu, "producerCpuNanos": producer,
            "postPathFinishNanos": after_path, "counted": counted, "offered": offered, "dropped": dropped}


def lifecycle(scenario):
    """Run a fault between two batches on one live TCP connection."""
    channel = Queue(CAPACITY)
    primed, disrupted, finish = Signal(), Signal(), Signal()
    details = []
    terminal = []
    fault_report = Delta(Series("network-failure"), 1, 0)
    other_detail = Delta(Series("resource-access", property="connect"), 1, 1)

    def consume():
        first = channel.get(timeout=3)
        details.append(first)
        primed.set()
        try:
            if scenario == "exception":
                raise ArithmeticError("synthetic observer failure")
            if scenario == "stop":
                return
            assert finish.wait(3)
            if scenario == "slow-close":
                sleep(0.075)
            while True:
                try:
                    details.append(channel.get_nowait())
                except Empty:
                    break
        except ArithmeticError:
            terminal.append("consumer-exception")
        finally:
            if scenario == "stop":
                terminal.append("consumer-stop")
            disrupted.set()

    worker = Thread(target=consume, daemon=True)
    verified = expected = admitted = no_space = 0
    path_nanos = 0

    def batch(source, peer, start, end, detail_every):
        nonlocal verified, expected, admitted, no_space, path_nanos
        started = perf_counter_ns()
        for ordinal in range(start, end):
            exchange(source, peer, FRAMES[ordinal])
            verified += 1
            if ordinal % detail_every == 0:
                expected += 1
                try:
                    is_fault = ordinal == 0
                    delta = fault_report if is_fault else other_detail
                    channel.put_nowait(Event(1, 1, expected, delta, (1, expected),
                                            "transport" if is_fault else "resource", fault=is_fault))
                    admitted += 1
                except Full:
                    no_space += 1
        path_nanos += perf_counter_ns() - started

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        with socket.create_connection(listener.getsockname(), timeout=3) as source, listener.accept()[0] as peer:
            peer.settimeout(3)
            for stream in (source, peer):
                stream.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            worker.start()
            try:
                batch(source, peer, 0, 16, 16)
                assert primed.wait(3)
                if scenario in {"stop", "exception"}:
                    assert disrupted.wait(3)
                batch(source, peer, 16, 48, 2 if scenario != "slow-close" else 16)
            finally:
                closing = perf_counter_ns()
                finish.set()
                worker.join(4)
                assert not worker.is_alive()
            join_nanos = perf_counter_ns() - closing
            consumed = len(details)
            assert admitted + no_space == expected
            assert consumed + channel.qsize() == admitted
            assert channel.qsize() <= CAPACITY
            if scenario in {"stop", "exception"}:
                assert consumed == 1 and no_space and terminal
            if scenario == "overload":
                assert consumed == CAPACITY + 1 and no_space
            if scenario == "slow-close":
                assert consumed == expected and not no_space and join_nanos >= 70_000_000

            # An ordinary aggregate covers all independently verified exchanges. Diagnostic loss
            # applies to a different series. Missing detailed events cannot qualify that window.
            causal = {"queue-loss"} if no_space else set()
            if terminal:
                causal.add("consumer-stop")
            if scenario == "exception":
                causal.add("invalid-evidence")
            def finalize(records):
                window = ObservationWindow(generation=1, sequence=1, hour=1, capacity=1)
                for item in records:
                    assert window.offer(item) and window.consume()
                window.end_input(expected)
                sealed = window.seal()
                return replace(sealed, quality=replace(sealed.quality, reasons=sealed.quality.reasons | causal))
            detailed = finalize(details)
            assert detailed.quality.observed == consumed
            if len(details) > 1:
                duplicated = finalize([details[0], details[0], *details[2:]])
                assert not duplicated.complete and duplicated.quality.observed == consumed - 1
            assert detailed.complete == (consumed == expected and not terminal)
            assert detailed.conclusion == "observed-fault", "credited prefix must survive a consumer loss"
            without_fault = finalize([replace(item, delta=other_detail, producer="resource", fault=False)
                                      for item in details])
            assert without_fault.conclusion == ("no-fault-in-window" if detailed.complete else "unknown")
            summary = Statistics(limit=8)
            aggregate = Delta(DELTA.series, verified, verified)
            assert summary.ingest(SealedWindow(1, 1, 1, Quality(1, 1, False), (aggregate,)))
            assert summary.query("transport-success", 1, 2, property="exchange").denominator == 48
            summary.advance_generation(2)
            assert not summary.ingest(replace(detailed, sequence=2))
            # Fresh activity on the same socket after quarantine of old details.
            recovery = Queue(1)
            recovered = []
            reader = Thread(target=lambda: recovered.append(recovery.get(timeout=3)), daemon=True)
            reader.start()
            exchange(source, peer, FRAMES[48])
            recovery.put_nowait(Event(2, 2, 1, DELTA, (2, 1), "transport"))
            reader.join(4)
            assert not reader.is_alive() and len(recovered) == 1
            next_window = ObservationWindow(generation=2, sequence=2, hour=2, capacity=1)
            assert next_window.offer(recovered[0]) and next_window.consume()
            next_window.end_input(1)
            fresh = next_window.seal()
            assert fresh.complete and summary.ingest(fresh)
    return {"scenario": scenario, "verifiedExchanges": verified + 1, "aggregateDenominator": 48,
            "detailExpected": expected, "detailConsumed": consumed, "detailNotAdmitted": no_space,
            "detailDiscarded": admitted - consumed, "capacity": CAPACITY, "detailedComplete": detailed.complete,
            "conclusion": detailed.conclusion, "noFaultControl": without_fault.conclusion,
            "duplicateRejectedForCompleteness": consumed > 1,
            "reasons": sorted(detailed.quality.reasons), "terminal": terminal,
            "pathElapsedNanos": path_nanos, "finishNanos": join_nanos,
            "staleGenerationRejected": True, "recoveryComplete": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--lifecycle", action="store_true")
    options = parser.parse_args()
    if options.lifecycle:
        scenarios = ("stop", "exception", "slow-close", "overload")
        rows = [lifecycle(scenario) for scenario in scenarios]
        options.output.write_text(json.dumps({"lifecycle": rows}, indent=2) + "\n", encoding="utf8")
        return
    rows = [trial(mode, number) for number in range(1, 6)
            for mode in (MODES if number % 2 else MODES[::-1])]
    report = {"capacity": CAPACITY, "runtime": "CPython threads and local IPv4 TCP",
              "extent": OPERATIONS, "counterfactual": "same-round off control", "rows": rows}
    options.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
