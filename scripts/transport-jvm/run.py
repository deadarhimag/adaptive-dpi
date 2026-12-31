"""Compile the standalone loopback experiment using the existing offline Kotlin cache."""

import argparse
from collections import defaultdict
from hashlib import sha256
from functools import lru_cache
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
from itertools import groupby
import platform
import re
import statistics
import struct
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]
STAND = ROOT / "scripts/transport-jvm"
ENGINE = ROOT / "engine/src/main/kotlin"
SHARED_RUNNER = ROOT / "scripts/domain-jvm/run.py"
TIMELINE_RUNNER = STAND / "timeline.py"
timeline_spec = spec_from_file_location("transport_timeline", TIMELINE_RUNNER)
timeline = module_from_spec(timeline_spec)
timeline_spec.loader.exec_module(timeline)

VARIANTS = ("blocking-control", "nio-candidate")
CASES = {
    "duplex", "chunk-progress", "half-close", "failed-prepare", "capacity-and-reuse", "delayed-fixture-other-flow",
    "cancel-active-read", "generation-and-owner", "observer-stall-and-failure", "negative-changed-payload",
    "negative-early-eof", "shutdown-concurrent-peers", "operation-stream-oracle", "observer-lifecycle-live",
}
LOADS = ((1, 16384), (4, 1024))
SCALE_LOADS = (
    (8, 4096, 192, 32, False, 0, 3),
    (32, 4096, 192, 32, False, 0, 3),
    (32, 4096, 192, 32, True, 0, 3),
    (8, 1024, 1500, 32, True, 15, 2),
)


def shared_compiler():
    spec = spec_from_file_location("domain_jvm_compiler", SHARED_RUNNER)
    shared = module_from_spec(spec)
    spec.loader.exec_module(shared)
    return shared


def git(*args):
    return subprocess.check_output(["git", "--no-optional-locks", *args], cwd=ROOT).decode().strip()


def revision():
    commit, tree = git("rev-parse", "HEAD", "HEAD^{tree}").splitlines()
    return {"commit": commit, "tree": tree, "clean": not git("status", "--porcelain")}


def write(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def command(args, output, name, timeout, *, collect_host=False):
    with (output / (name + ".stdout")).open("wb") as stdout, (output / (name + ".stderr")).open("wb") as stderr:
        host_samples = []
        try:
            environment = {name: value for name, value in os.environ.items()
                           if name not in {"JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS", "CLASSPATH"}}
            if collect_host:
                code = timeline.sampled_process(args, host_samples, cwd=ROOT, stdout=stdout, stderr=stderr,
                                                timeout=timeout, env=environment)
            else:
                code = subprocess.run(args, cwd=ROOT, stdout=stdout, stderr=stderr, timeout=timeout,
                                      env=environment, check=False).returncode
        except subprocess.TimeoutExpired:
            write(output / (name + "-execution.json"), {"timedOut": True, "timeoutSeconds": timeout})
            raise
        finally:
            if collect_host:
                write(output / (name + "-host.json"), host_samples)
    write(output / (name + "-execution.json"), {"exitCode": code, "timeoutSeconds": timeout})
    return code


def check_cases(output):
    rows = []
    for line in (output / "check.stdout").read_text(encoding="utf-8").splitlines():
        if not line.startswith("CASE\t"):
            raise ValueError("unexpected check output")
        _, adapter, case, result = line.split("\t")
        rows.append({"adapter": adapter, "case": case, "result": result})
    expected = {(variant, case) for variant in VARIANTS for case in CASES}
    actual = {(row["adapter"], row["case"]) for row in rows}
    write(output / "cases.json", rows)
    if len(rows) != len(expected) or actual != expected or any(row["result"] != "pass" for row in rows):
        raise ValueError("a common scenario failed, is missing or duplicated")


def percentile95(values):
    ordered = sorted(values)
    return ordered[(len(ordered) * 95 + 99) // 100 - 1]


def expected_digest(streams, size):
    """Independent re-creation of the fixed Java Random.nextBytes fixture."""
    multiplier = 0x5DEECE66D
    mask = (1 << 48) - 1
    digest = sha256()
    for index in range(streams):
        state = ((86141 + index) ^ multiplier) & mask
        data = bytearray()
        for _ in range((size + 3) // 4):
            state = (multiplier * state + 11) & mask
            data.extend((state >> 16).to_bytes(4, "little"))
        data[0] = 0x42
        digest.update(data[:size])
    return digest.hexdigest()


def parse_measurements(output, scale=False):
    rows = []
    for line in (output / ("scale.stdout" if scale else "measure.stdout")).read_text(encoding="utf-8").splitlines():
        tag, body = line.split("\t", 1)
        if tag != "SAMPLE":
            raise ValueError("unexpected measurement output")
        rows.append(json.loads(body))
    write(output / "raw-measurements.json", rows)
    series = defaultdict(list)
    schedule = []
    loads = SCALE_LOADS if scale else tuple((n, size, 64, 24, True, 0, 5) for n, size in LOADS)
    for _, group in groupby(loads, lambda item: item[:2]):
        modes = list(group)
        for number in range(1, modes[0][-1] + 1):
            odd = number % 2
            order = VARIANTS if odd else VARIANTS[::-1]
            for *load, _ in (modes if odd else modes[::-1]):
                schedule.extend((load, number, variant, position) for position, variant in enumerate(order, 1))
    if len(rows) != len(schedule):
        raise ValueError("measurement matrix is incomplete")
    for row, (load, number, variant, position) in zip(rows, schedule):
        streams, size, operations, warmups, observe, pace = load
        if ((row["streams"], row["bytesPerOperation"], row["round"], row["variant"], row["position"])
                != (streams, size, number, variant, position) or row["seed"] != 86141
                or row["operationsPerStream"] != operations or row["warmupsPerStream"] != warmups
                or row["inputSha256"] != expected_digest(streams, size)):
            raise ValueError("unexpected round identity, order or input digest")
        if scale and (row["observations"] is not observe or row["paceMillis"] != pace
                      or any(row[key] is not None and (type(row[key]) is not int or row[key] < 0)
                             for key in ("processCpuNanos", "relayCpuNanos"))):
            raise ValueError("invalid scaling mode or CPU counter")
        positive = ("wallNanos", "closeNanos", "relayWorkers", "fixtureWorkers", "threadsBefore", "threadsAfter")
        nonnegative = ("heapBefore", "heapActive", "heapAfter")
        if (any(type(row[key]) is not int or row[key] < 1 for key in positive)
                or any(type(row[key]) is not int or row[key] < 0 for key in nonnegative)
                or row["fixtureWorkers"] != 2 * streams
                or type(row["relayWorkersAfter"]) is not int or row["relayWorkersAfter"] != 0
                or type(row["fixtureWorkersAfter"]) is not int or row["fixtureWorkersAfter"] != 0):
            raise ValueError("invalid resource evidence or unclosed workers")
        samples = row["samplesNanos"]
        if (len(samples) != streams or any(len(group) != operations for group in samples)
                or any(type(sample) is not int or sample < 1 for group in samples for sample in group)):
            raise ValueError("invalid sample set")
        if scale and any(sum(group) > row["wallNanos"] for group in samples):
            raise ValueError("sequential operations exceed their wall interval")
        flat = [entry for group in samples for entry in group]
        key = (streams, size, variant, observe, pace)
        summary = {
            "round": number, "operationMedianNanos": statistics.median(flat),
            "operationP95Nanos": percentile95(flat), "wallNanos": row["wallNanos"], "closeNanos": row["closeNanos"],
            "relayWorkers": row["relayWorkers"],
        }
        if scale:
            # Compare equal operation counts in the first and last quarter of every flow.
            quarter = operations // 4
            summary.update({key: row[key] for key in ("processCpuNanos", "relayCpuNanos",
                                                       "heapBefore", "heapActive", "heapAfter")})
            summary["firstQuarterP95Nanos"] = percentile95([n for group in samples for n in group[:quarter]])
            summary["lastQuarterP95Nanos"] = percentile95([n for group in samples for n in group[-quarter:]])
            summary["roundTripPayloadBytes"] = 2 * streams * size * operations
        series[key].append(summary)
    result = []
    for (streams, size, variant, observe, pace), data in sorted(series.items()):
        result.append({"variant": variant, "streams": streams, "bytesPerOperation": size, "rounds": data,
                       "medianRoundOperationNanos": statistics.median(row["operationMedianNanos"] for row in data),
                       "medianRoundP95Nanos": statistics.median(row["operationP95Nanos"] for row in data),
                       "medianCloseNanos": statistics.median(row["closeNanos"] for row in data),
                       "relayWorkers": sorted({item["relayWorkers"] for item in data})})
        if scale:
            result[-1].update({"observations": observe, "paceMillis": pace})
    write(output / "comparison.json", result)


ACTIVE_PROFILES = (
    ("tcp32-mixed", 32, 8, 256, 20, 0, False),
    ("tcp32-full", 32, 32, 4096, 16, 0, False),
    ("tcp128-mixed", 128, 32, 1024, 24, 0, False),
    ("tcp128-full", 128, 128, 1024, 16, 0, False),
    ("tcp500-mixed", 500, 125, 256, 16, 0, False),
    ("tcp500-full", 500, 500, 1024, 12, 0, False),
    ("tcp128-paced", 128, 32, 1024, 120, 125, False),
    ("tcp128-observed", 128, 32, 1024, 24, 0, True),
)


EXTENDED_PROFILE = ("tcp32-variable", 32, 32, 256, 240, 260, False)
TIMELINE_PROFILE = ("tcp32-timeline", 32, 32, 256, 360, 310, False)
IDLE_SCALE_PROFILE = ("tcp128-idle-scale", 128, 32, 1024, 40, 125, False)
EXTENDED_VARIANTS = ("direct", *VARIANTS)


def wave_counts(profile):
    label, _, active, _, waves, _, _ = profile
    return [8 if label in {EXTENDED_PROFILE[0], TIMELINE_PROFILE[0], IDLE_SCALE_PROFILE[0]} and ordinal // 20 % 2 == 0 else active
            for ordinal in range(4, waves + 4)]


def operation_frame(flow, ordinal, direction, size):
    header = struct.pack(">IIII", flow, ordinal, direction, size)
    prefix = 14073 + 17 * flow + 29 * ordinal + 53 * direction
    return header + bytes((prefix + 7 * index + ((index ^ ordinal) // 4)) % 256 for index in range(16, size))


@lru_cache(maxsize=16)
def active_digest(connections, active, size, waves, counts=None, stride=None):
    result = sha256()
    for ordinal, count in enumerate(counts or (active,) * waves, start=4):
        origin = ordinal * (stride or active) % connections
        for index in range(count):
            slot = (origin + index) % connections
            for direction in (0, 1):
                result.update(operation_frame(slot, ordinal, direction, size))
    return result.hexdigest()


@lru_cache(maxsize=3)
def capacity_digest(connections):
    result = sha256()
    for slot in range(connections):
        result.update(operation_frame(slot, 0, 0, 64))
        result.update(operation_frame(slot, 0, 1, 97))
    return result.hexdigest()


def distinct_json_fields(fields):
    result = dict(fields)
    if len(result) != len(fields):
        raise ValueError("duplicate workload field")
    return result


def rows_from(output, files, tag, other=None, *, per_file_round=False):
    rows = []
    for round_id, name in enumerate(files, start=1):
        path = output / name
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            prefix, _, payload = line.partition("\t")
            if prefix == tag:
                row = json.loads(payload, object_pairs_hook=distinct_json_fields)
                if per_file_round and (type(row) is not dict or type(row.get("round")) is not int
                                       or row["round"] != round_id):
                    raise ValueError("record belongs to another round file")
                rows.append(row)
            elif prefix != other:
                raise ValueError("unexpected workload output")
    write(output / f"{tag.lower()}-raw.json", rows)
    return rows


def positive_counter(row, field):
    return type(row[field]) is int and row[field] > 0


def validate_capacity(output, ceiling):
    rows = rows_from(output, [f"capacity-{x}.stdout" for x in VARIANTS], "CAPACITY", other="OCCUPIED")
    expected = [(variant, count) for variant in VARIANTS for count in (32, 128, 500) if count <= ceiling]
    actual = [(row["variant"], row["connections"]) for row in rows]
    if actual != expected:
        raise ValueError("missing or substituted capacity rung")
    occupied = []
    for variant in VARIANTS:
        path = output / f"capacity-{variant}.stdout"
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("OCCUPIED\t"):
                _, owner, connections, workers = line.split("\t")
                if owner != variant:
                    raise ValueError("occupation proof belongs to another adapter")
                occupied.append((owner, int(connections), int(workers)))
    if occupied != [(row["variant"], row["connections"], row["relayWorkers"]) for row in rows]:
        raise ValueError("capacity occupation and completion records disagree")
    for row in rows:
        if (any(type(row[key]) is not int for key in ("connections", "fixtureWorkers", "relayWorkersAfter"))
                or row["fixtureWorkers"] != 0 or row["relayWorkersAfter"] != 0
                or any(not positive_counter(row, key) for key in ("relayWorkers", "wallNanos", "closeNanos"))
                or row["sha256"] != capacity_digest(row["connections"])):
            raise ValueError("invalid capacity evidence")
    return rows


def verify_active_resources(row, proof, *, idle_required=False, timeline_required=False):
    fields = {"profile", "variant", "round", "activeWorkers", "afterWorkers", "fixtureLanes",
              "processCpuStart", "processCpuEnd", "relayCpuStart", "relayCpuEnd", "heapUsed", "intervals"}
    if idle_required:
        fields.add("idle")
    if timeline_required:
        fields.add("timeline")
    if row["profile"] == IDLE_SCALE_PROFILE[0]:
        fields.add("idleScale")
    if type(proof) is not dict or proof.keys() != fields or type(proof["round"]) is not int or any(
            row[key] != proof[key] for key in ("profile", "variant", "round")):
        raise ValueError("invalid resource proof identity")
    for ids, key in ((proof["activeWorkers"], "relayWorkers"), (proof["afterWorkers"], "relayWorkersAfter")):
        if (type(ids) is not list or any(type(item) is not int or item <= 0 for item in ids)
                or sorted(set(ids)) != ids or len(ids) != row[key]):
            raise ValueError("resource worker snapshot disagrees with summary")
    if type(proof["fixtureLanes"]) is not int or proof["fixtureLanes"] != 8:
        raise ValueError("unexpected fixture lane budget")
    for field, keys in (("heapUsed", ("heapBefore", "heapActive", "heapAfter")),
                        ("intervals", ("wallNanos", "closeNanos"))):
        values = proof[field]
        if (type(values) is not list or any(type(value) is not int for value in values)
                or values != [row[key] for key in keys]):
            raise ValueError("resource samples disagree with summary")
    for prefix in ("processCpu", "relayCpu"):
        start, end = proof[prefix + "Start"], proof[prefix + "End"]
        if any(value is not None and (type(value) is not int or value < 0) for value in (start, end)):
            raise ValueError("invalid primary CPU counter")
        delta = end - start if end is not None and start is not None and end >= start else None
        if prefix == "relayCpu" and not proof["activeWorkers"] and (
                start not in (None, 0) or end not in (None, 0)):
            raise ValueError("relay CPU witness has no workers")
        if row[prefix + "Nanos"] != delta:
            raise ValueError("resource CPU samples disagree with summary")


def verify_idle(proof, *, minimum_seconds=5):
    idle = proof["idle"]
    keys = {"wallNanos", "processCpuStart", "relayCpuStart", "heapAndGc"}
    if type(idle) is not dict or idle.keys() != keys or not positive_counter(idle, "wallNanos"):
        raise ValueError("invalid idle proof")
    if idle["wallNanos"] < minimum_seconds * 1_000_000_000:
        raise ValueError("idle window too short")
    heap_gc = idle["heapAndGc"]
    if type(heap_gc) is not list or len(heap_gc) != 6 or any(
            type(value) is not int or value < 0 for value in heap_gc[:3]):
        raise ValueError("invalid resource samples during idle and load")
    if heap_gc[1] != proof["heapUsed"][1]:
        raise ValueError("idle and active heap snapshots disagree")
    gc = heap_gc[3:]
    if (any(value is not None and (type(value) is not int or value < 0) for value in gc)
            or (all(value is not None for value in gc) and sorted(gc) != gc)):
        raise ValueError("invalid GC counters")
    result = {"wallNanos": idle["wallNanos"], "heapUsed": heap_gc[:3], "gcCollections": gc}
    for prefix in ("processCpu", "relayCpu"):
        start, end = idle[prefix + "Start"], proof[prefix + "Start"]
        if start is not None and (type(start) is not int or start < 0 or end is not None and start > end):
            raise ValueError("invalid idle CPU counter")
        result[prefix + "Nanos"] = end - start if end is not None and start is not None else None
    return result


def heap_pool_samples(rows, *, reset_phase):
    if type(rows) is not list:
        raise ValueError("invalid heap-pool inventory")
    samples = {}
    for row in rows:
        if type(row) is not list or len(row) != 4:
            raise ValueError("invalid heap-pool sample")
        pool, reset, used, peak = row
        if (type(pool) is not str or not re.fullmatch(r"[A-Za-z0-9_-]+", pool) or pool in samples
                or type(reset) is not bool or reset and not reset_phase
                or any(n is not None and (type(n) is not int or n < 0) for n in (used, peak))
                or used is not None and peak is not None and used > peak):
            raise ValueError("invalid heap-pool sample")
        samples[pool] = reset, used, peak
    return samples


def heap_peak_upper_bound(witness, minimum_duration):
    times = ("resetEnd", "openStart", "cleanupEnd", "sampleEnd")
    if type(witness) is not dict or witness.keys() != {*times, "reset", "final"}:
        raise ValueError("invalid heap window")
    reset_end, open_start, cleanup_end, sample_end = (witness[key] for key in times)
    if (any(type(n) is not int for n in (reset_end, open_start, cleanup_end, sample_end))
            or not 0 <= reset_end <= open_start <= cleanup_end - minimum_duration < sample_end
            or cleanup_end > sample_end):
        raise ValueError("invalid heap window boundaries")
    reset = heap_pool_samples(witness["reset"], reset_phase=True)
    final = heap_pool_samples(witness["final"], reset_phase=False)
    if reset.keys() != final.keys():
        raise ValueError("heap-pool inventory changed")
    available = bool(reset)
    for pool, (reset_ok, initial_used, initial_peak) in reset.items():
        _, used, peak = final[pool]
        if reset_ok and initial_peak is not None and peak is not None and peak < initial_peak:
            raise ValueError("heap-pool peak fell after reset")
        available &= reset_ok and None not in (initial_used, initial_peak, used, peak)
    return sum(values[2] for values in final.values()) if available else None


def verify_idle_scale(proof, *, legacy_idle_heap=False):
    sample = proof["idleScale"]
    heap_field = "heapPoolPeaks" if legacy_idle_heap else "heapWindow"
    keys = {"openNanos", "baseline", "afterClose", heap_field, "idleUtcStart", "idleUtcEnd"}
    if (type(sample) is not dict or sample.keys() != keys
            or any(not positive_counter(sample, key) for key in ("openNanos", "idleUtcStart", "idleUtcEnd"))
            or not sample["idleUtcStart"] < sample["idleUtcEnd"] <= proof["timeline"]["utcStart"]):
        raise ValueError("invalid opening or idle witnesses")
    peak_upper_bound = None
    if legacy_idle_heap:
        peaks = sample[heap_field]
        if type(peaks) is not list or not peaks or any(type(n) is not int or n < 0 for n in peaks):
            raise ValueError("invalid historical heap-pool peaks")
    else:
        # These elapsed phases are disjoint and all occur inside the heap window.
        minimum_duration = sample["openNanos"] + proof["idle"]["wallNanos"] + sum(proof["intervals"])
        peak_upper_bound = heap_peak_upper_bound(sample[heap_field], minimum_duration)
    retained = []
    for name in ("baseline", "afterClose"):
        row = sample[name]
        if (type(row) is not list or len(row) != 4 or any(type(n) is not int or n < 0 for n in row[:2])
                or any(n is not None and (type(n) is not int or n < 0) for n in row[2:])
                or (row[2] is None) != (row[3] is None) or row[2] is not None and row[3] < row[2]):
            raise ValueError("invalid retention snapshot")
        retained.append(row[1] if row[2] is not None and row[3] > row[2] else None)
    heap_status = "historical-positional" if legacy_idle_heap else "unavailable" if peak_upper_bound is None else "qualified"
    return {"openNanos": sample["openNanos"], "sumHeapPoolPeakUpperBound": peak_upper_bound,
            "heapEvidence": heap_status,
            "baselineAfterGcBytes": retained[0], "closedAfterGcBytes": retained[1],
            "closedMinusBaselineBytes": None if None in retained else retained[1] - retained[0]}


def verify_active_row(row, profile, variant, round_id, proof=None, *, idle_required=False, timeline_required=False,
                      legacy_idle_heap=False):
    label, connections, active, size, waves, _, observed = profile
    actual = tuple(row[key] for key in ("profile","connections","active","size","waves","paceMs","observation"))
    integral = ("connections","active","size","waves","paceMs","round","seed","warmupWaves","fixtureWorkers",
                "relayWorkersAfter","sessionRefusals","workerRefusals")
    if any(type(row[key]) is not int for key in integral) or any(type(n) is not int for n in row["waveSizes"]):
        raise ValueError("non-integer workload counters")
    counts = wave_counts(profile)
    stride = 8 if label in {EXTENDED_PROFILE[0], TIMELINE_PROFILE[0], IDLE_SCALE_PROFILE[0]} else active
    workers = row["relayWorkers"]
    if (type(workers) is not int or (workers != 0 if variant == "direct" else workers <= 0)):
        raise ValueError("invalid relay worker count")
    if (actual != profile or row["observation"] is not observed or row["variant"] != variant
            or row["round"] != round_id or row["seed"] != 14073 or row["warmupWaves"] != 4
            or row["sha256"] != active_digest(connections, active, size, waves, tuple(counts), stride)):
        raise ValueError("invalid workload identity, order or digest")
    if (row["waveSizes"] != counts or row["fixtureWorkers"] != 16
            or row["relayWorkersAfter"] != 0 or row["cancelled"] is not True
            or row["sessionRefusals"] != 0 or row["workerRefusals"] != 0
            or any(not positive_counter(row, key) for key in ("wallNanos", "closeNanos"))):
        raise ValueError("invalid workload progress or cleanup")
    samples = row["samplesNanos"]
    if (len(samples) != sum(counts) or row["wallNanos"] < (waves - 1) * profile[5] * 1_000_000
            or any(type(x) is not int or not 0 < x <= row["wallNanos"] for x in samples)):
        raise ValueError("invalid workload latency samples")
    for key in ("heapActive", "heapBefore", "heapAfter", "observerAccepted", "observerDropped", "observerConsumed"):
        if type(row[key]) is not int or row[key] < 0:
            raise ValueError("invalid workload counters")
    for key in ("processCpuNanos", "relayCpuNanos"):
        if row[key] is not None and (type(row[key]) is not int or row[key] < 0):
            raise ValueError("invalid CPU counters")
    if (row["observerAccepted"] != row["observerConsumed"]
            or observed != (row["observerAccepted"] > 0)
            or (observed and row["observerAccepted"] + row["observerDropped"] < active * (waves + 4))
            or (not observed and row["observerDropped"] != 0)):
        raise ValueError("inconsistent observation accounting")
    if proof is not None:
        verify_active_resources(row, proof, idle_required=idle_required, timeline_required=timeline_required)
    if idle_required and proof is None:
        raise ValueError("missing idle proof")
    ordered = sorted(samples)
    quarters = waves // 4
    first, last = sum(counts[:quarters]), sum(counts[-quarters:])
    payload = 2 * size * sum(counts)
    return {"profile": label, "variant": variant, "round": round_id, "payloadBytes": payload,
            "goodputBytesPerSecond": payload * 1e9 / row["wallNanos"],
            "rttMedianNanos": statistics.median(samples), "rttP95Nanos": percentile95(samples),
            "rttP99Nanos": ordered[(99 * len(ordered) + 99) // 100 - 1],
            "openingQuarterP95Nanos": percentile95(samples[:first]), "closingQuarterP95Nanos": percentile95(samples[-last:]),
            **({"idle": verify_idle(proof, minimum_seconds=45 if label == IDLE_SCALE_PROFILE[0] else 5)}
               if idle_required else {}),
            **({"idleScale": verify_idle_scale(proof, legacy_idle_heap=legacy_idle_heap)}
               if label == IDLE_SCALE_PROFILE[0] else {})}


def validate_active(output, ceiling, repeats, *, historical=False, extended=False, series=False, timeline_run=False,
                    idle_scale=False, legacy_idle_heap=False, focused_500=False):
    if focused_500 and (historical or ceiling != 500 or repeats != 2 or extended or series or timeline_run or idle_scale):
        raise ValueError("the focused 500 profile requires two complete resource-backed rounds")
    files = [f"active-{x}.stdout" for x in range(1, repeats + 1)]
    rows = rows_from(output, files, "ACTIVE", other=None if historical else "ACTIVE_RESOURCES",
                     per_file_round=series or focused_500)
    proofs = ([None] * len(rows) if historical else
              rows_from(output, files, "ACTIVE_RESOURCES", other="ACTIVE", per_file_round=series or focused_500))
    if len(proofs) != len(rows) or (not historical and any(proof is None for proof in proofs)):
        raise ValueError("incomplete active resource proofs")
    schedule = [(p, variant, round_id) for round_id in range(1, repeats+1)
                for p in ACTIVE_PROFILES if p[1] <= ceiling
                for variant in (VARIANTS if round_id % 2 else VARIANTS[::-1])]
    if extended or series:
        measured_profile = IDLE_SCALE_PROFILE if idle_scale else TIMELINE_PROFILE if timeline_run else EXTENDED_PROFILE
        schedule = [(measured_profile, variant, round_id) for round_id in range(1, repeats + 1)
                    for variant in (EXTENDED_VARIANTS if round_id % 2 else EXTENDED_VARIANTS[::-1])]
    if focused_500:
        schedule = [(profile, variant, round_id) for round_id in range(1, repeats + 1)
                    for profile in ACTIVE_PROFILES if profile[1] == 500
                    for variant in (EXTENDED_VARIANTS if round_id % 2 else EXTENDED_VARIANTS[::-1])]
    if len(rows) != len(schedule):
        raise ValueError("incomplete active workload matrix")
    report = [verify_active_row(row, profile, variant, round_id, proof, idle_required=series,
                                timeline_required=timeline_run, legacy_idle_heap=legacy_idle_heap)
              for row, proof, (profile, variant, round_id) in zip(rows, proofs, schedule)]
    write(output / "active-comparison.json", report)
    if timeline_run:
        intervals = {r: timeline.host_intervals(json.loads((output / f"active-{r}-host.json").read_bytes()))
                     for r in range(1, repeats + 1)}
        verdicts = [timeline.qualify(row, proof, intervals[row["round"]], timeline.verify_timeline(row, proof))
                    for row, proof in zip(rows, proofs)]
        write(output / "timeline-qualification.json", verdicts)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    measures = parser.add_mutually_exclusive_group()
    measures.add_argument("--measure", action="store_true")
    measures.add_argument("--scale", action="store_true")
    measures.add_argument("--capacity", action="store_true")
    measures.add_argument("--active", action="store_true")
    measures.add_argument("--active-500", action="store_true")
    measures.add_argument("--extended", action="store_true")
    measures.add_argument("--series", action="store_true")
    measures.add_argument("--timeline", action="store_true")
    measures.add_argument("--idle-scale", action="store_true")
    parser.add_argument("--max-connections", type=int, choices=(32, 128, 500))
    parser.add_argument("--rounds", type=int, choices=(1, 2, 3))
    parser.add_argument("--development", action="store_true", help="record a dirty development run without measurements")
    args = parser.parse_args()
    timeline_run = args.timeline or args.idle_scale
    series = args.series or timeline_run
    if (args.extended or series or args.active_500) and (args.max_connections is not None or args.rounds is not None):
        parser.error("this profile has a fixed connection count and schedule")
    args.max_connections = args.max_connections or (500 if args.active_500 else 32 if args.extended or args.timeline or args.series else 128)
    args.rounds = args.rounds or (1 if args.extended else 2)
    if args.development and (args.measure or args.scale or args.active or args.active_500 or args.capacity or args.extended or series):
        parser.error("measurements require a clean checkout")
    before = revision()
    if not before["clean"] and not args.development:
        parser.error("commit the tested sources or use --development")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    shared = shared_compiler()
    hashes = {}
    status = {"revision": before, "success": False}
    try:
        cache = shared.compiler_cache()
        java = shared.java_binary()
        if command([java, "-version"], output, "java", 10) != 0:
            raise ValueError("Java failed")
        version = (output / "java.stderr").read_text(encoding="utf-8").splitlines()
        if not version or not re.match(r'^(?:openjdk|java) version "17[."]', version[0]):
            raise ValueError("Java 17 is required")
        jars = [shared.cached_jar(cache, item) for item in shared.COMPILER_JARS]
        sources = [*sorted(ENGINE.rglob("*.kt")), *sorted((STAND / "src").glob("*.kt"))]
        hashes = {path.relative_to(ROOT).as_posix(): shared.digest(path) for path in [*sources, SHARED_RUNNER, Path(__file__), TIMELINE_RUNNER]}
        classes = output / "classes"
        classes.mkdir()
        status.update({"system": platform.system(), "systemVersion": platform.version(), "architecture": platform.machine(),
                       "processors": os.cpu_count(), "javaVersion": version[0], "compilerVersion": shared.KOTLIN_VERSION,
                       "sourceHashes": hashes, "heapLimitMiB": 256})
        if command([java, "-Xmx512m", "-cp", os.pathsep.join(map(str, jars)),
                    "org.jetbrains.kotlin.cli.jvm.K2JVMCompiler", "-no-stdlib", "-no-reflect", "-jvm-target", "17",
                    "-classpath", os.pathsep.join(map(str, (jars[1], jars[-1]))),
                    "-d", str(classes), *map(str, sources)], output, "compile", 180) != 0:
            raise ValueError("compiler failed")
        compiled = shared.class_inventory(classes)
        write(output / "classes.json", compiled)
        status.update({"classCount": len(compiled), "stdlibSha256": shared.digest(jars[1])})
        runtime = [java, "-Xms64m", "-Xmx256m", "-cp", os.pathsep.join(map(str, (classes, jars[1]))),
                   "research.transport.MainKt"]
        code = command([*runtime, "check"], output, "check", 150)
        check_cases(output)
        if code:
            raise ValueError("the common scenarios returned an error")
        if args.measure or args.scale:
            mode = "scale" if args.scale else "measure"
            code = command([*runtime, mode], output, mode, 250 if args.scale else 180)
            parse_measurements(output, scale=args.scale)
            if code:
                raise ValueError("the measurements returned an error")
        if args.capacity or args.active or args.active_500 or args.extended or series:
            mode = ("capacity" if args.capacity else "idle-scale" if args.idle_scale else "timeline" if args.timeline else
                    "series" if series else "extended" if args.extended else "active-500" if args.active_500 else "active")
            status.update({"maxConnections": args.max_connections, "stackLimitKiB": 512, "measurementMode": mode})
            separate_runtime = runtime[:1]+["-Xss512k"]+runtime[1:]
            if args.capacity:
                codes = []
                for variant in VARIANTS:
                    codes.append(command([*separate_runtime, "capacity", variant, str(args.max_connections)],
                                         output, f"capacity-{variant}", 60))
                status["completedCapacityRows"] = len(validate_capacity(output, args.max_connections))
            elif args.active_500:
                status["rounds"] = args.rounds
                codes = [command([*separate_runtime, mode, str(round_id)], output, f"active-{round_id}", 120)
                         for round_id in range(1, args.rounds + 1)]
                status["completedActiveRows"] = len(validate_active(
                    output, 500, args.rounds, focused_500=True))
            elif args.extended or series:
                status["rounds"] = args.rounds
                codes = [command([*separate_runtime, mode, str(round_id)], output, f"active-{round_id}",
                                 420 if args.timeline else 252, collect_host=timeline_run)
                         for round_id in range(1, args.rounds + 1)]
                status["completedActiveRows"] = len(validate_active(
                    output, args.max_connections, args.rounds, extended=args.extended, series=series, timeline_run=timeline_run,
                    idle_scale=args.idle_scale))
            else:
                status["rounds"] = args.rounds
                codes = []
                for round_id in range(1, args.rounds+1):
                    codes.append(command([*separate_runtime, "active", str(args.max_connections), str(round_id)],
                                         output, f"active-{round_id}", 135))
                status["completedActiveRows"] = len(validate_active(output, args.max_connections, args.rounds))
            if any(codes):
                raise ValueError("workload process did not exit cleanly")
        if (revision() != before or shared.class_inventory(classes) != compiled
                or shared.digest(jars[1]) != status["stdlibSha256"]
                or any(shared.digest(ROOT / name) != digest for name, digest in hashes.items())):
            raise ValueError("source or revision changed during the run")
        status["success"] = True
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as failure:
        status["failure"] = type(failure).__name__
        print("Loopback qualification failed. See the local execution and log files.", file=sys.stderr)
        return 1
    finally:
        write(output / "status.json", status)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
