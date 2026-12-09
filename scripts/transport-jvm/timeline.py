"""Clock correlation and bounded host observations for the local timeline fixture."""

import ctypes
from pathlib import Path
import subprocess
import sys
import time

SECOND = 1_000_000_000
CLOCK_TOLERANCE = 250_000_000
MAX_HOST_SAMPLE_INTERVAL = 3 * SECOND


def cpu_reader():
    if sys.platform == "win32":
        from ctypes.wintypes import FILETIME

        read = ctypes.WinDLL("kernel32", use_last_error=True).GetSystemTimes
        read.argtypes = [ctypes.POINTER(FILETIME)] * 3
        read.restype = ctypes.c_int

        def windows_cpu():
            counts = [FILETIME() for _ in range(3)]
            if not read(*(ctypes.byref(value) for value in counts)):
                raise OSError("host CPU sample failed")
            idle, kernel, user = ((v.dwHighDateTime << 32) | v.dwLowDateTime for v in counts)
            return idle, kernel + user  # The Windows kernel count includes idle time.

        return windows_cpu

    if sys.platform.startswith("linux"):
        def linux_cpu():
            with Path("/proc/stat").open(encoding="ascii") as file:
                counters = list(map(int, file.readline().split()[1:9]))
            return counters[3] + counters[4], sum(counters)

        return linux_cpu
    raise OSError("aggregate CPU counters are unavailable on this host")


def sampled_process(args, samples, *, cwd, stdout, stderr, timeout, env):
    read_cpu = cpu_reader()
    deadline = time.monotonic() + timeout

    def sample():
        before = time.monotonic_ns()
        utc = time.time_ns()
        idle, total = read_cpu()
        after = time.monotonic_ns()
        samples.append([utc, before, idle, total, after - before])

    sample()
    with subprocess.Popen(args, cwd=cwd, stdout=stdout, stderr=stderr, env=env) as child:
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(args, timeout)
                try:
                    code = child.wait(timeout=min(1, remaining))
                    sample()
                    return code
                except subprocess.TimeoutExpired:
                    sample()
        except (OSError, ValueError, subprocess.TimeoutExpired):
            if child.poll() is None:
                child.kill()
            child.wait()
            raise


def counters(values):
    return (type(values) is list and len(values) == 3
            and all(value is None or type(value) is int and value >= 0 for value in values))


def verify_timeline(row, proof):
    trace = proof["timeline"]
    if (type(trace) is not dict or trace.keys() != {"utcStart", "utcEnd", "before", "waves"}
            or any(type(trace[key]) is not int or trace[key] <= 0 for key in ("utcStart", "utcEnd"))
            or not counters(trace["before"])
            or type(trace["waves"]) is not list or len(trace["waves"]) != len(row["waveSizes"])):
        raise ValueError("invalid timeline")
    previous_end = cursor = 0
    previous_counters = trace["before"]
    results = []
    expected_pace = row["paceMs"] * 1_000_000
    for count, wave in zip(row["waveSizes"], trace["waves"]):
        if (type(wave) is not list or len(wave) != 5 or any(type(n) is not int for n in wave[:2])
                or not previous_end <= wave[0] < wave[1] <= row["wallNanos"]
                or previous_end and wave[0] - previous_end + 2_000_000 < expected_pace
                or not counters(wave[2:])):
            raise ValueError("invalid wave timing or counters")
        samples = row["samplesNanos"][cursor:cursor + count]
        maximum = max(samples)
        if maximum > wave[1] - wave[0]:
            raise ValueError("round trip exceeds its wave")
        changes = []
        for before, after in zip(previous_counters, wave[2:]):
            if (before is None) != (after is None) or before is not None and after < before:
                raise ValueError("inconsistent JVM timeline counters")
            changes.append(None if before is None else after - before)
        overhead = wave[0] - previous_end - expected_pace if previous_end else wave[0]
        results.append({"utcStart": trace["utcStart"] + wave[0], "utcEnd": trace["utcStart"] + wave[1],
                        "maxRttNanos": maximum, "atLeast25ms": sum(n >= 25_000_000 for n in samples),
                        "intervalOverheadNanos": overhead, "jvmCounterDelta": changes})
        cursor += count
        previous_end = wave[1]
        previous_counters = wave[2:]
    return results


def host_intervals(samples):
    if type(samples) is not list or len(samples) < 2 or len(samples) > 500:
        raise ValueError("invalid host sample count")
    for value in samples:
        if (type(value) is not list or len(value) != 5 or any(type(n) is not int or n < 0 for n in value)
                or value[2] > value[3]):
            raise ValueError("invalid host sample")
    intervals = []
    for earlier, later in zip(samples, samples[1:]):
        utc = later[0] - earlier[0]
        monotonic = later[1] - earlier[1]
        idle, total = (later[i] - earlier[i] for i in (2, 3))
        suitable = (0 < utc and 0 < monotonic <= MAX_HOST_SAMPLE_INTERVAL and abs(utc - monotonic) <= CLOCK_TOLERANCE
                    and max(earlier[4], later[4]) <= CLOCK_TOLERANCE and 0 <= idle <= total and total > 0)
        intervals.append((earlier[0], later[0], 100 * (total - idle) / total if suitable else None))
    return intervals


def qualify(row, proof, intervals, waves):
    trace = proof["timeline"]
    start, end = trace["utcStart"], trace["utcEnd"]
    idle_scale = proof.get("idleScale")
    idle_start = idle_scale["idleUtcStart"] if idle_scale else start - proof["idle"]["wallNanos"]
    idle_end = idle_scale["idleUtcEnd"] if idle_scale else start
    reasons = []
    if abs(idle_end - idle_start - proof["idle"]["wallNanos"]) > CLOCK_TOLERANCE:
        reasons.append("idle-clock-drift")
    if abs(end - start - row["wallNanos"]) > CLOCK_TOLERANCE:
        reasons.append("jvm-clock-drift")
    in_scope = [item for item in intervals if min(item[:2]) < end and max(item[:2]) > idle_start]
    if (not in_scope or in_scope[0][0] > idle_start or in_scope[-1][1] < end
            or any(item[2] is None for item in in_scope)):
        reasons.append("host-coverage-gap")
    for wave in waves:
        overlap = [cpu for begin, finish, cpu in in_scope
                   if cpu is not None and begin < wave["utcEnd"] and finish > wave["utcStart"]]
        wave["overlappingHostCpuMaxPercent"] = max(overlap, default=None)

    def host_phase(before, after):
        values = [cpu for begin, finish, cpu in in_scope if cpu is not None and begin < after and finish > before]
        return {"intervals": len(values), "maxPercent": max(values, default=None),
                "atLeast85Percent": sum(cpu >= 85 for cpu in values)}

    return {"round": row["round"], "variant": row["variant"], "usable": not reasons,
            "exclusionReasons": reasons, "hostIdle": host_phase(idle_start, idle_end),
            "hostActive": host_phase(start, end), "waves": waves}
