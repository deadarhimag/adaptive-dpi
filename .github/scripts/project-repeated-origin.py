"""Read one #45 private slot only for a framed, same-session Extended counter failure."""
import argparse
import importlib.util
from pathlib import Path
import re
import selectors
import subprocess
import time

CHECKER = Path(__file__).with_name("verify-extended-transport-results.py")
SPEC = importlib.util.spec_from_file_location("extended_checker", CHECKER)
VERIFIER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(VERIFIER)
METHOD = "repeatedSessionsCarryTcpUdpAndDnsWithoutAccumulatingResources"
TIMEOUT = "kotlinx.coroutines.TimeoutCancellationException: Timed out waiting for 8000 ms"
MARKER = "org.adaptivedpi.android.FinalCounterPayloadEvidence"
FINAL = re.compile(
    rf"\tSuppressed: {re.escape(MARKER)}: sent=(below|equal|above) received=(below|equal|above)"
)
LIMIT = 256 * 1024
MAX_REPLY = 10  # One byte beyond the longest valid reply, including its LF.


def bounded(path, limit):
    with path.open("rb") as stream:
        result = stream.read(limit + 1)
    if len(result) > limit:
        raise ValueError("input beyond bound")
    return result


def direct_final(trace):
    outer = trace.partition("\nCaused by: ")[0].splitlines()
    if not outer or outer[0] != TIMEOUT or trace.count(MARKER) != 1:
        return None
    matches = [hit.groups() for row in outer if (hit := FINAL.fullmatch(row))]
    return matches[0] if len(matches) == 1 else None


def anchored(instrumentation, filtered_log):
    text = bounded(instrumentation, LIMIT).decode("utf-8")
    if re.search(r"::|##\[|[\x00-\x08\x0b-\x1f\x7f]", text):
        return False
    marker = bounded(filtered_log, 1024).decode("ascii")
    completed, _ = VERIFIER.read_protocol(text)
    if [name for name, status in completed.items() if status == -2] != [METHOD]:
        return False
    if any(status not in (0, -2) for status in completed.values()):
        return False
    if VERIFIER.marker_stage(marker, METHOD) != "verifyCounters":
        return False
    if " counterSnapshot=baseline-session " not in VERIFIER.counter_comparisons(marker):
        return False
    frame = VERIFIER.framed_failure(text, completed, METHOD)
    if frame is None:
        return False
    final = direct_final(frame["trace"])
    return final is not None and final == direct_final(frame["summary_trace"])


def read_slot(adb, serial, slot, seconds=4):
    # shell -T uses no PTY and preserves shell-v2 status and LF. The on-device
    # cap and the host cap are independent; messages on stderr are discarded.
    command = [adb, "-s", serial, "shell", "-T", "run-as", "org.adaptivedpi.android",
               "head", "-c", str(MAX_REPLY), "files/repeated-origin-" + slot]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as child:
        deadline = time.monotonic() + seconds
        output = bytearray()
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(child.stdout, selectors.EVENT_READ)
                while len(output) < MAX_REPLY:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not selector.select(remaining):
                        return None
                    chunk = child.stdout.read1(MAX_REPLY - len(output))
                    if not chunk:
                        break
                    output.extend(chunk)
            remaining = deadline - time.monotonic()
            if len(output) == MAX_REPLY or remaining <= 0 or child.wait(timeout=remaining) != 0:
                return None
            return bytes(output)
        except subprocess.TimeoutExpired:
            return None
        finally:
            if child.poll() is None:
                child.kill()


def outcome(instrumentation, filtered_log, adb, serial, slot, reader=read_slot):
    if re.fullmatch(r"[a-f0-9]{32}", slot) is None:
        return None
    try:
        if not anchored(instrumentation, filtered_log):
            return None
        payload = reader(adb, serial, slot)
        if payload == b"complete\n":
            return "complete"
        if payload == b"unknown\n":
            return "unknown"
    except (OSError, ValueError):
        pass
    return None


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("instrumentation", type=Path)
    parser.add_argument("filtered_log", type=Path)
    parser.add_argument("adb")
    parser.add_argument("serial")
    parser.add_argument("slot")
    args = parser.parse_args()
    projected = outcome(args.instrumentation, args.filtered_log, args.adb, args.serial, args.slot)
    if projected is not None:
        print(projected)
