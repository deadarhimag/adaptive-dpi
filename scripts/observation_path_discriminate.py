"""Repeatable CPython observation cost probe for ordinary synthetic loopback.

put_nowait never waits for capacity but uses the queue mutex. This comparison
does not isolate mutex, GIL and scheduler effects and gives no Android budget.
"""
import argparse
import json
from pathlib import Path
from queue import Empty, Full, Queue
import sys
from threading import Event as Signal, Thread
from time import perf_counter_ns, process_time_ns, sleep, thread_time_ns

from diagnostic_statistics_research import Event, ObservationWindow
from observation_async_research import CAPACITY, DELTA, FRAMES, OPERATIONS, exchange, loopback_pair


MODES = ("baseline", "queue-noconsumer", "queue-idle", "queue-model", "block-negative")
CONSUMER_MODES = frozenset(MODES[2:])


def complete_receipt(row, mode):
    """Check byte coverage and queue accounting for the expected mode."""
    consumer = mode in CONSUMER_MODES
    fields = ("verifiedExchanges", "offered", "dropped", "remaining")
    if consumer:
        fields += ("processed",)
    if any(type(row.get(key)) is not int or row[key] < 0 for key in fields):
        return False
    if row["verifiedExchanges"] != OPERATIONS or "producerError" in row or "consumerError" in row:
        return False
    offered, dropped, remaining = (row[key] for key in ("offered", "dropped", "remaining"))
    if consumer:
        return (offered + dropped == OPERATIONS and row.get("joined") is True
                and row["processed"] == offered and remaining == 0
                and (mode != "block-negative" or dropped == 0))
    if "processed" in row or "joined" in row:
        return False
    if mode == "baseline":
        return offered == dropped == remaining == 0
    return offered + dropped == OPERATIONS and remaining == offered <= CAPACITY


def trial(mode, round_id, *, open_pair=loopback_pair, make_window=ObservationWindow):
    channel, finished = Queue(CAPACITY), Signal()
    outcome = {"processed": 0}
    row = {"round": round_id, "mode": mode, "verifiedExchanges": 0, "offered": 0, "dropped": 0}
    blocking = mode == "block-negative"

    def consume():
        start_cpu = thread_time_ns()
        try:
            window = (make_window(generation=1, sequence=1, hour=1, capacity=1, extent_limit=OPERATIONS)
                      if mode == "queue-model" else None)
            while not finished.is_set() or not channel.empty():
                try:
                    item = channel.get(timeout=0.002)
                except Empty:
                    continue
                if window is not None and (not window.offer(item) or not window.consume()):
                    raise ValueError("consumer rejected a queued observation")
                if blocking:
                    sleep(0.002)
                outcome["processed"] += 1
            if window is not None:
                window.end_input(OPERATIONS)
        except Exception as error:
            outcome["consumerError"] = type(error).__name__
        finally:
            outcome["consumerCpuNanos"] = thread_time_ns() - start_cpu

    worker = None
    if mode in CONSUMER_MODES:
        worker = Thread(target=consume, daemon=True, name="observation-research")
        worker.start()
    start, cpu = perf_counter_ns(), process_time_ns()
    try:
        with open_pair() as (source, peer):
            for ordinal, frame in enumerate(FRAMES, 1):
                exchange(source, peer, frame)
                row["verifiedExchanges"] += 1
                if mode == "baseline":
                    continue
                item = Event(1, 1, ordinal, DELTA, (1, ordinal), "transport")
                try:
                    if blocking:
                        channel.put(item, timeout=10)
                    else:
                        channel.put_nowait(item)
                    row["offered"] += 1
                except Full:
                    row["dropped"] += 1
                    if blocking:
                        raise
    except Exception as error:
        row["producerError"] = type(error).__name__
    finally:
        row.update(pathWallNanos=perf_counter_ns() - start, pathProcessCpuNanos=process_time_ns() - cpu)
        finished.set()
        if worker is not None:
            worker.join(timeout=15)
            row["joined"] = not worker.is_alive()
            if row["joined"]:
                row.update(outcome)
    row["remaining"] = channel.qsize()
    row["ok"] = complete_receipt(row, mode)
    return row


def run(output, rounds, *, run_trial=trial):
    if type(rounds) is not int or rounds < 1:
        raise ValueError("rounds must be positive")
    plan = [(round_id, mode) for round_id in range(1, rounds + 1)
            for mode in (*(MODES[:-1] if round_id % 2 else MODES[-2::-1]), MODES[-1])]
    rows = []
    rejected = False
    for index, (round_id, mode) in enumerate(plan):
        expected = {"round": round_id, "mode": mode}
        row = dict(expected, ok=False)
        try:
            observed = run_trial(mode, round_id)
        except Exception as error:
            row["harnessError"] = type(error).__name__
        else:
            if (not isinstance(observed, dict) or type(observed.get("round")) is not int
                    or observed["round"] != round_id or observed.get("mode") != mode):
                row["harnessError"] = "trial-identity-mismatch"
                if isinstance(observed, dict):
                    row["observedIdentity"] = {key: observed.get(key) for key in expected}
            else:
                row = observed.copy()
                if row.get("ok") is True and not complete_receipt(row, mode):
                    row["receiptError"] = "inconsistent-trial-counters-or-lifecycle"
                row["ok"] = row.get("ok") is True and "receiptError" not in row
        release_unknown = ("harnessError" in row
                           or mode in CONSUMER_MODES and row.get("joined") is not True)
        if release_unknown:
            row["cleanup"] = "unconfirmed"
        rows.append(row)
        rejected |= not row["ok"]
        remaining = plan[index + 1:]
        finished = release_unknown or not remaining
        staged = output.with_name(output.name + ".partial")
        staged.write_text(json.dumps({
            "overall": ("FAIL" if rejected else "PASS") if finished else "PARTIAL",
            "capacity": CAPACITY, "extent": OPERATIONS, "rounds": rounds,
            "switchIntervalSeconds": sys.getswitchinterval(),
            "timingScope": "CPython comparative observation; PASS attests integrity and lifecycle only",
            "rows": rows,
            "notRun": [{"round": number, "mode": name} for number, name in remaining],
        }, indent=2) + "\n", encoding="utf-8")
        staged.replace(output)
        if release_unknown:
            return 1
    return int(rejected)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=5)
    options = parser.parse_args()
    if options.rounds < 1:
        parser.error("--rounds must be positive")
    return run(options.output, options.rounds)


if __name__ == "__main__":
    raise SystemExit(main())
