"""Linux TUN trials against a closed, deterministic SOCKS fixture."""

import argparse
import errno
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import ExitStack, nullcontext, suppress
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
from threading import Barrier, Event
import time


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DEVICE = "labtun0"
CLIENT = "192.0.2.1"
TARGET = "192.0.2.2"
PORT = 18080
MTU = 1280
TIMEOUT = 8
WORKER_FILE_LIMIT = 2**22
VARIANTS = ("upstream", "adapted")
CANDIDATES = ("hev", "go", "rust")
RUST_B_STATUS = "4b2b5062ac0b0486cf8ac78f426426b9b597d4041f419c15bd53557c4063641f"
RUST_B_EVIDENCE = "rust-b-build.json"
FAMILIES = {
    socket.AF_INET: ("IPv4", CLIENT, TARGET, 32, "-4", 1),
    socket.AF_INET6: ("IPv6", "2001:db8::1", "2001:db8::2", 128, "-6", 4),
}
DNS_PORT = 53
ROUNDS = 2
PROVENANCE_LOGS = ("upstream-check.log", "cc-version.log", "make-version.log", "unshare-version.log")
HEV_TREES = {
    "hev-socks5-tunnel": "a032153a6cab0536be81010610cf0019df827d5c",
    "hev-socks5-core": "400b737edafe63061a10cd6e2aa7e75fc78a1723",
    "hev-task-system": "55cbe9db444a405017c6e6017d38c07a84a4113c",
    "lwip": "998010f4f86d1868e37c5854df10a9e69b038c60",
    "yaml": "1240f9f716492989440cb4462a4c8384d50e3bdb",
}
ELF_LIBS = ("bin/libhev-socks5-tunnel.a", "third-part/yaml/bin/libyaml.a",
            "third-part/lwip/bin/liblwip.a", "third-part/hev-task-system/bin/libhev-task-system.a")


def load_script(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


native = load_script("transport_native", HERE / "transport-native.py")
HEV_UDP_VECTORS = [vector for vector in native.udp_vectors() if all(vector)]
PROBE_REQUEST = b"empty-reply-probe"
PROBE_BOUNDARY = b"empty-reply-boundary"
dns_fixture = load_script("dns_fixture", ROOT / "scripts/transport-fixture.py")
# No compressed names in this response, even if a candidate re-encodes DNS.
DNS_VECTORS = [(dns_fixture.QUERY,
                dns_fixture.QUERY[:2] + bytes.fromhex("81830001000000000000") + dns_fixture.QUERY[12:])]


def save(path, value):
    with path.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2)
        stream.write("\n")


def load(path):
    return json.loads(path.read_bytes())


def identity_file(path):
    with path.open("rb") as stream:
        return {"size": os.fstat(stream.fileno()).st_size, "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}


def exact(stream, size):
    data = bytearray()
    while len(data) < size:
        chunk = stream.recv(size - len(data))
        if not chunk:
            raise ValueError("incomplete SOCKS fixture request")
        data.extend(chunk)
    return bytes(data)


def handshake(stream, command, bound_port, fixture_family=socket.AF_INET):
    version, count = exact(stream, 2)
    if version != 5 or 0 not in exact(stream, count):
        raise ValueError("unsupported greeting for the closed SOCKS fixture")
    stream.sendall(b"\x05\x00")
    version, observed, reserved, family = exact(stream, 4)
    if (version, observed, reserved) != (5, command, 0) or family not in (1, 4):
        raise ValueError("unexpected SOCKS fixture command")
    address = exact(stream, 4 if family == 1 else 16)
    port, = struct.unpack("!H", exact(stream, 2))
    _, _, target, _, _, atyp = FAMILIES[fixture_family]
    if command == 1 and (family, address, port) != (atyp, socket.inet_pton(fixture_family, target), PORT):
        raise ValueError("SOCKS target is outside the closed fixture")
    if command == 3 and (any(address) or port):
        raise ValueError("unexpected UDP association destination")
    stream.sendall(b"\x05\x00\x00\x01" + socket.inet_aton("127.0.0.1") + struct.pack("!H", bound_port))


def udp_header(family=socket.AF_INET, port=PORT):
    _, _, target, _, _, atyp = FAMILIES[family]
    return bytes((0, 0, 0, atyp)) + socket.inet_pton(family, target) + struct.pack("!H", port)


def parse_fixture_packet(packet, family=socket.AF_INET, port=PORT):
    header = udp_header(family, port)
    if not packet.startswith(header):
        raise ValueError("unexpected SOCKS UDP header or destination")
    return packet[len(header):]


SERIES_FLOWS = 4
SERIES_STEPS = 16
LONG_STEPS = 256
STALL_NS = 600_000_000
IDLE_SECONDS = 0.5
LONG_WALL_SECONDS = 60
SERIES_PERIOD = 0.125
SERIES_PAYLOAD = bytes(range(251)) * 16


def series_frame(flow, step, reverse=False):
    return bytes((flow, step)) + (SERIES_PAYLOAD[::-1] if reverse else SERIES_PAYLOAD)


def series_expected(reverse=False, steps=SERIES_STEPS):
    return {str(flow): hashlib.sha256(b"".join(
        series_frame(flow, step, reverse) for step in range(steps))).hexdigest()
        for flow in range(SERIES_FLOWS)}


def first_exchange_phase(progress, index, phase, flow=None):
    if progress is not None:
        progress[index] = {"phase": phase, "flow": flow}


def series_server(stream, family=None, timing=None, steps=SERIES_STEPS, stall=None, completed=None, *,
                  first_exchange=None, accept_slot=None):
    with stream:
        stream.settimeout(TIMEOUT)
        if family is not None:
            first_exchange_phase(first_exchange, accept_slot, "socks")
            handshake(stream, 1, 0, family)
        first_exchange_phase(first_exchange, accept_slot, "read-id")
        flow = exact(stream, 1)[0]
        if flow >= SERIES_FLOWS:
            raise SeriesEvidenceError("unexpected sustained TCP flow", "sustained-tcp-flow-id",
                                      expectedRange=[0, SERIES_FLOWS - 1], observed=flow)
        digest = hashlib.sha256()
        progress = []
        if timing is not None:
            timing[str(flow)] = progress
        first_exchange_phase(first_exchange, accept_slot, "read-request", flow)
        for step in range(steps):
            observe_first = step == 0 and first_exchange is not None
            frame = exact(stream, len(SERIES_PAYLOAD) + 2)
            if observe_first:
                first_exchange_phase(first_exchange, accept_slot, "verify-request", flow)
            native.verify_payload(frame, series_frame(flow, step))
            digest.update(frame)
            progress.append(time.monotonic_ns())
            if steps == LONG_STEPS and flow == 0 and step == steps // 2:
                before = time.monotonic_ns()
                time.sleep(STALL_NS / 1e9)
                stall.extend((before, time.monotonic_ns()))
            if observe_first:
                first_exchange_phase(first_exchange, accept_slot, "send-reply", flow)
            stream.sendall(series_frame(flow, step, reverse=True))
            if observe_first:
                first_exchange_phase(first_exchange, accept_slot, "reply-sent", flow)
        if stream.recv(1):
            raise ValueError("extra traffic after sustained flow")
        stream.shutdown(socket.SHUT_WR)
    if completed is not None:
        completed.add(str(flow))
    return str(flow), digest.hexdigest()


def start_series(listener, pool, family=None, timing=None, *, steps=SERIES_STEPS, stall=None, completed=None,
                 first_exchange=None):
    futures = []
    for slot in range(SERIES_FLOWS):
        first_exchange_phase(first_exchange, slot, "await-accept")
        stream, _ = listener.accept()
        first_exchange_phase(first_exchange, slot, "accepted")
        futures.append(pool.submit(series_server, stream, family, timing, steps, stall, completed,
                                   first_exchange=first_exchange, accept_slot=slot))
    return futures


def finish_series(futures, steps=SERIES_STEPS):
    deadline = time.monotonic() + (LONG_WALL_SECONDS if steps == LONG_STEPS else TIMEOUT)
    flows = dict(result.result(timeout=max(0, deadline - time.monotonic())) for result in futures)
    expected = series_expected(steps=steps)
    if flows != expected:
        first = next((name for name in expected if flows.get(name) != expected[name]), None)
        raise SeriesEvidenceError("missing, duplicate or corrupted sustained TCP flow", "sustained-tcp-fixture",
                                  expectedCount=len(expected), observedCount=len(flows),
                                  flow=first, expected=expected.get(first), observed=flows.get(first))
    return flows


def series_accept(listener, family=None, timing=None, *, steps=SERIES_STEPS, stall=None, completed=None):
    with ThreadPoolExecutor(max_workers=SERIES_FLOWS) as pool:
        futures = start_series(listener, pool, family, timing, steps=steps, stall=stall, completed=completed)
        return finish_series(futures, steps)


def series_client(address, *, observe=None, steps=SERIES_STEPS, operations=None, first_exchange=None):
    ready = Barrier(SERIES_FLOWS, action=observe, timeout=TIMEOUT)

    def transfer(flow):
        digest = hashlib.sha256()
        samples = []
        progress = []

        def mark(operation, completed):
            if operations is not None:
                operations[str(flow)] = {"operation": operation, "completedExchanges": completed,
                                         "startedNs": time.monotonic_ns()}

        mark("connect", 0)
        first_exchange_phase(first_exchange, flow, "connect", flow)
        with socket.create_connection(address, timeout=TIMEOUT) as stream:
            mark("submit-flow", 0)
            first_exchange_phase(first_exchange, flow, "send-id", flow)
            stream.sendall(bytes([flow]))
            for step in range(steps):
                observe_first = step == 0 and first_exchange is not None
                if step:
                    time.sleep(SERIES_PERIOD)
                started = time.monotonic_ns()
                mark("submit-frame", step)
                if observe_first:
                    first_exchange_phase(first_exchange, flow, "send-request", flow)
                stream.sendall(series_frame(flow, step))
                mark("verify-reply", step)
                if observe_first:
                    first_exchange_phase(first_exchange, flow, "read-reply", flow)
                reply = exact(stream, len(SERIES_PAYLOAD) + 2)
                if observe_first:
                    first_exchange_phase(first_exchange, flow, "verify-reply", flow)
                native.verify_payload(reply, series_frame(flow, step, reverse=True))
                completed = time.monotonic_ns()
                if observe_first:
                    first_exchange_phase(first_exchange, flow, "reply-verified", flow)
                samples.append(completed - started)
                progress.append(completed)
                digest.update(reply)
                if step == 0:
                    mark("barrier", 1)
                    ready.wait()
                mark("between-frames", step + 1)
            mark("half-close", steps)
            stream.shutdown(socket.SHUT_WR)
            mark("await-eof", steps)
            if stream.recv(1):
                raise ValueError("extra traffic after sustained reply")
        mark("completed", steps)
        return str(flow), {"sha256": digest.hexdigest(), "exchangeNs": samples, "progressNs": progress}

    start = time.monotonic_ns()
    with ThreadPoolExecutor(max_workers=SERIES_FLOWS) as pool:
        flows = dict(pool.map(transfer, range(SERIES_FLOWS)))
    return {"flows": flows, "startedNs": start, "wallNs": time.monotonic_ns() - start}


class SeriesEvidenceError(ValueError):
    def __init__(self, message, check, **evidence):
        super().__init__(message)
        self.check = check
        self.evidence = evidence


def verify_series(server, client, steps=SERIES_STEPS):
    message = "incorrect sustained TCP evidence"
    expected = series_expected(steps=steps)
    if not isinstance(server, dict):
        raise SeriesEvidenceError(message, "sustained-tcp-upstream", expectedFlows=list(expected),
                                  observedType=type(server).__name__)
    if server != expected:
        differing = next((flow for flow in expected if server.get(flow) != expected[flow]), None)
        observed = server.get(differing)
        raise SeriesEvidenceError(message, "sustained-tcp-upstream", flow=differing,
                                  expectedFlows=list(expected), observedFlowCount=len(server),
                                  expected=expected.get(differing),
                                  observed=observed[:64] if isinstance(observed, str) else None)
    if set(client["flows"]) != set(server):
        raise SeriesEvidenceError(message, "sustained-tcp-downstream-flows",
                                  expectedFlows=list(server), observedFlowCount=len(client["flows"]),
                                  missingFlows=[flow for flow in server if flow not in client["flows"]])
    wall = client["wallNs"]
    if type(wall) is not int or wall <= 0:
        raise SeriesEvidenceError(message, "sustained-tcp-wall", expectedMinimumNs=1,
                                  observed=wall if type(wall) is int else None, observedType=type(wall).__name__)
    expected = series_expected(reverse=True, steps=steps)
    message = "incorrect sustained TCP timing or payload"
    for flow, result in client["flows"].items():
        if result["sha256"] != expected[flow]:
            observed = result["sha256"]
            raise SeriesEvidenceError(message, "sustained-tcp-downstream-payload", flow=flow,
                                      expected=expected[flow], observed=observed[:64] if isinstance(observed, str) else None)
        samples = result["exchangeNs"]
        if len(samples) != steps:
            raise SeriesEvidenceError(message, "sustained-tcp-exchange-count", flow=flow,
                                      expectedCount=steps, observedCount=len(samples))
        for index, value in enumerate(samples):
            if type(value) is not int or not 0 < value <= wall:
                raise SeriesEvidenceError(message, "sustained-tcp-exchange-duration", flow=flow, index=index,
                                          expectedRangeNs=[1, wall],
                                          observed=value if type(value) is int else None, observedType=type(value).__name__)


def mixed_evidence(fixture, udp, window):
    record = {"windowNs": window, "fixtureTcpNs": fixture["tcp"], "fixtureUdpNs": fixture["udp"],
              "clientUdpNs": udp}
    if fixture.get("stall"):
        record["fixtureStallNs"] = fixture["stall"]
    return record


class SustainedUdpCoverageError(SeriesEvidenceError):
    def __init__(self, evidence):
        super().__init__("insufficient sustained UDP coverage of TCP progress", "sustained-udp-coverage", **evidence)


def verify_mixed(server, client, evidence, *, steps=SERIES_STEPS):
    try:
        verify_series(server, client, steps)
        window = evidence["windowNs"]
        if not isinstance(window, (list, tuple)) or len(window) != 2 or any(type(mark) is not int for mark in window):
            raise SeriesEvidenceError("invalid mixed window", "mixed-window", expectedCount=2,
                                      observedCount=len(window) if isinstance(window, (list, tuple)) else None)
        start, end = window
        if not 0 <= start < end:
            raise SeriesEvidenceError("invalid mixed window", "mixed-window", observedWindowNs=window)
        tcp_start = client["startedNs"]
        if type(tcp_start) is not int:
            raise SeriesEvidenceError("TCP series is outside the mixed window", "mixed-tcp-window",
                                      expectedWindowNs=window, observedType=type(tcp_start).__name__)
        tcp_end = tcp_start + client["wallNs"]
        if not start <= tcp_start < tcp_end <= end:
            raise SeriesEvidenceError("TCP series is outside the mixed window", "mixed-tcp-window",
                                      expectedWindowNs=window, observedWindowNs=[tcp_start, tcp_end])

        def progress(field, values, count, lower=start, upper=end):
            message = "incomplete or inconsistent mixed timestamps"
            if not isinstance(values, list) or len(values) != count:
                raise SeriesEvidenceError(message, "mixed-timestamp-count", field=field, expectedCount=count,
                                          observedCount=len(values) if isinstance(values, list) else None,
                                          observedType=type(values).__name__)
            previous = None
            for index, value in enumerate(values):
                if type(value) is not int or not lower <= value <= upper or (previous is not None and previous >= value):
                    raise SeriesEvidenceError(message, "mixed-timestamp-order", field=field, index=index,
                                              expectedWindowNs=[lower, upper], precedingNs=previous,
                                              observedNs=value if type(value) is int else None,
                                              observedType=type(value).__name__)
                previous = value
            return values

        count = len(udp_vectors(True, steps))
        fixture_udp = progress("fixtureUdpNs", evidence["fixtureUdpNs"], count)
        spans = evidence["clientUdpNs"]
        if not isinstance(spans, list) or len(spans) != count:
            raise SeriesEvidenceError("incomplete UDP timestamps", "mixed-timestamp-count", field="clientUdpNs",
                                      expectedCount=count, observedCount=len(spans) if isinstance(spans, list) else None)
        for index, span in enumerate(spans):
            if not isinstance(span, (list, tuple)) or len(span) != 2:
                raise SeriesEvidenceError("incomplete UDP timestamps", "mixed-udp-exchange-shape",
                                          field="clientUdpNs", index=index, expectedCount=2,
                                          observedCount=len(span) if isinstance(span, (list, tuple)) else None)
        udp_started = progress("clientUdpNs.begin", [begin for begin, _ in spans], count)
        udp_done = progress("clientUdpNs.done", [done for _, done in spans], count)
        for index, (begin, fixture, done) in enumerate(zip(udp_started, fixture_udp, udp_done, strict=True)):
            previous = udp_done[index - 1] if index else None
            if not begin <= fixture <= done or begin >= done or (previous is not None and previous > begin):
                raise SeriesEvidenceError("contradictory UDP exchange evidence", "mixed-udp-exchange-order",
                                          index=index, submitNs=begin, fixtureNs=fixture, completeNs=done,
                                          precedingCompleteNs=previous)

        fixture_tcp = evidence["fixtureTcpNs"]
        if set(fixture_tcp) != set(client["flows"]):
            raise SeriesEvidenceError("incomplete fixture TCP timing", "mixed-tcp-flow-count",
                                      expectedFlows=list(client["flows"]), observedFlowCount=len(fixture_tcp),
                                      missingFlows=[flow for flow in client["flows"] if flow not in fixture_tcp])
        for flow, facts in client["flows"].items():
            client_tcp = progress(f"client.flows.{flow}.progressNs", facts["progressNs"], steps, tcp_start, tcp_end)
            fixture_flow = progress(f"fixtureTcpNs.{flow}", fixture_tcp[flow], steps, tcp_start, tcp_end)
            starts = [done - duration for done, duration in zip(client_tcp, facts["exchangeNs"], strict=True)]
            for index, (begin, observed, done) in enumerate(zip(starts, fixture_flow, client_tcp, strict=True)):
                previous = client_tcp[index - 1] if index else None
                if not tcp_start <= begin <= observed <= done or (previous is not None and previous > begin):
                    raise SeriesEvidenceError("contradictory TCP exchange evidence", "mixed-tcp-exchange-order",
                                              flow=flow, index=index, submitNs=begin, fixtureNs=observed,
                                              completeNs=done, precedingCompleteNs=previous,
                                              expectedWindowNs=[tcp_start, tcp_end])
            for side, tcp, datagrams in (("client-completion", client_tcp, udp_done),
                                         ("fixture-receive", fixture_flow, fixture_udp)):
                udp_inside = any(tcp[0] < mark < tcp[-1] for mark in datagrams)
                tcp_inside = any(datagrams[0] < mark < datagrams[-1] for mark in tcp)
                if not (udp_inside and tcp_inside):
                    raise SeriesEvidenceError("no interleaved useful TCP and UDP progress", "mixed-interleaving",
                                              side=side, flow=flow, udpInsideTcp=udp_inside, tcpInsideUdp=tcp_inside,
                                              tcpWindowNs=[tcp[0], tcp[-1]], udpWindowNs=[datagrams[0], datagrams[-1]])
        if steps == LONG_STEPS:
            period_ns = int(SERIES_PERIOD * 1e9)
            wall_range = [(steps - 1) * period_ns, LONG_WALL_SECONDS * 1_000_000_000]
            if not wall_range[0] <= client["wallNs"] <= wall_range[1]:
                raise SeriesEvidenceError("long exchange outside the wall budget", "long-wall-budget",
                                          expectedRangeNs=wall_range, observedNs=client["wallNs"])
            # Four quarters of useful TCP progress. Allow up to 16 scheduled batches
            # (2 s) without UDP at either edge or inside the common useful interval.
            max_gap = 16 * period_ns
            useful_duration = wall_range[0] - max_gap
            views = (("client-completion", {flow: item["progressNs"] for flow, item in client["flows"].items()}, udp_done),
                     ("fixture-receive", fixture_tcp, fixture_udp))
            for side, flows, datagrams in views:
                tcp_lower, tcp_upper = max(flow[0] for flow in flows.values()), min(flow[-1] for flow in flows.values())
                lower = max(datagrams[0], tcp_lower)
                upper = min(datagrams[-1], tcp_upper)
                leading, trailing = lower - tcp_lower, tcp_upper - upper
                gap_index = next((index for index, (a, b) in enumerate(zip(datagrams, datagrams[1:]))
                                  if b - a > max_gap), None)
                if max(leading, trailing) > max_gap or gap_index is not None:
                    boundary = {"side": side, "limitNs": max_gap, "leadingGapNs": leading,
                                "trailingGapNs": trailing, "udpCount": count,
                                "tcpWindowOffsetNs": [tcp_lower - start, tcp_upper - start]}
                    if gap_index is not None:
                        # Give both sides of the same exchange, without exporting the full trace.
                        boundary["firstInternalGap"] = {
                            "indices": [gap_index, gap_index + 1],
                            "clientSubmitOffsetsNs": [mark - start for mark in udp_started[gap_index:gap_index + 2]],
                            "fixtureReceiveOffsetsNs": [mark - start for mark in fixture_udp[gap_index:gap_index + 2]],
                            "clientCompleteOffsetsNs": [mark - start for mark in udp_done[gap_index:gap_index + 2]],
                            "durationNs": datagrams[gap_index + 1] - datagrams[gap_index],
                        }
                    raise SustainedUdpCoverageError(boundary)
                if upper - lower < useful_duration:
                    raise SeriesEvidenceError("insufficient duration of common useful TCP and UDP progress",
                                              "long-common-duration", side=side, expectedMinimumNs=useful_duration,
                                              observedNs=upper - lower, commonWindowNs=[lower, upper])
                for flow, marks in flows.items():
                    for index, (begin, done) in enumerate(zip(marks, marks[1:])):
                        if done - begin > max_gap:
                            raise SeriesEvidenceError("long series has a TCP flow progress gap", "long-tcp-gap",
                                                      side=side, flow=flow, index=index, limitNs=max_gap,
                                                      observedNs=done - begin, intervalNs=[begin, done])
                inside = [mark for mark in datagrams if lower < mark < upper]
                for quarter in range(4):
                    low = lower + (upper - lower) * quarter // 4
                    high = lower + (upper - lower) * (quarter + 1) // 4
                    udp_count = sum(low <= stamp < high for stamp in inside)
                    missing = [flow for flow, marks in flows.items() if not any(low <= stamp < high for stamp in marks)]
                    if udp_count < count // 16 or missing:
                        raise SeriesEvidenceError("insufficient useful progress in a long-series quarter",
                                                  "long-quarter-progress", side=side, quarter=quarter + 1,
                                                  expectedMinimumUdp=count // 16, observedUdp=udp_count,
                                                  missingTcpFlows=missing, windowNs=[low, high])
            message = "no correlated directed pause with independent useful progress"
            pause = evidence["fixtureStallNs"]
            if not isinstance(pause, (list, tuple)) or len(pause) != 2 or any(type(item) is not int for item in pause):
                raise SeriesEvidenceError(message, "long-pause-shape", expectedCount=2,
                                          observedCount=len(pause) if isinstance(pause, (list, tuple)) else None)
            pause_start, pause_end = pause
            midpoint = steps // 2
            bounds = [fixture_tcp["0"][midpoint], client["flows"]["0"]["progressNs"][midpoint]]
            udp_in_pause = any(pause_start < stamp < pause_end for stamp in fixture_udp)
            missing = [flow for flow, marks in fixture_tcp.items() if flow != "0"
                       and not any(pause_start < stamp < pause_end for stamp in marks)]
            if (not bounds[0] <= pause_start < pause_end <= bounds[1] or pause_end - pause_start < STALL_NS
                    or not udp_in_pause or missing):
                raise SeriesEvidenceError(message, "long-pause-progress", expectedWindowNs=bounds,
                                          expectedMinimumNs=STALL_NS, observedWindowNs=pause,
                                          observedDurationNs=pause_end - pause_start, udpInPause=udp_in_pause,
                                          missingTcpFlows=missing)
    except (KeyError, TypeError) as error:
        field = error.args[0] if isinstance(error, KeyError) else None
        raise SeriesEvidenceError("incomplete mixed evidence", "mixed-evidence-shape",
                                  field=field if isinstance(field, str) and len(field) <= 64 else None,
                                  problem=type(error).__name__) from error


def paced_udp(steps=SERIES_STEPS):
    for index, pair in enumerate(udp_vectors(True, steps)):
        if index and index % len(HEV_UDP_VECTORS) == 0:
            time.sleep(SERIES_PERIOD)
        yield pair


def direct_series(family, *, mixed=False, observe_udp=None, steps=SERIES_STEPS, progress=None):
    if steps == LONG_STEPS and not mixed:
        raise ValueError("long profile requires mixed traffic")
    cpu = time.process_time_ns()
    fixture = {"tcp": {}, "udp": [], "stall": []}
    completed = set()
    phase = progress if progress is not None else {}
    phase["operation"] = "fixture-launch"
    results, spans = [], []
    try:
        with socket.socket(family) as listener, ExitStack() as lifetime, ThreadPoolExecutor(max_workers=2) as pool:
            listener.bind(("127.0.0.1" if family == socket.AF_INET else "::1", 0))
            listener.settimeout(TIMEOUT)
            listener.listen(SERIES_FLOWS)
            start = time.monotonic_ns()
            server = pool.submit(series_accept, listener, timing=fixture["tcp"], steps=steps,
                                 stall=fixture["stall"], completed=completed)
            address = listener.getsockname()[:2]
            if mixed:
                phase.update(operation="tcp-barrier", lastCompleted="fixture-launch")
                ready = Event()
                tcp = pool.submit(series_client, address, observe=ready.set, steps=steps)
                if not ready.wait(TIMEOUT):
                    if tcp.done():
                        tcp.result()
                    raise ValueError("direct mixed control did not reach TCP barrier")
                phase.update(operation="udp-open", lastCompleted="tcp-barrier")
                front, peer = lifetime.enter_context(native.pair(family, "udp"))
                phase.update(operation="udp-exchanges", lastCompleted="udp-open")
                for request, response in paced_udp(steps):
                    sent = time.monotonic_ns()
                    front.send(request)
                    results.append(native.receive_datagram(peer, request))
                    fixture["udp"].append(time.monotonic_ns())
                    peer.send(response)
                    results.append(native.receive_datagram(front, response))
                    spans.append([sent, time.monotonic_ns()])
                    if observe_udp is not None and len(spans) == 1:
                        observe_udp()
                phase.update(operation="tcp-client-completion", lastCompleted="udp-exchanges")
                client = tcp.result(timeout=TIMEOUT)
                phase.update(operation="udp-queue-check", lastCompleted="tcp-client-completion")
                native.require_udp_quiet(front, peer)
                phase["lastCompleted"] = "udp-queue-check"
            else:
                phase.update(operation="tcp-client-completion", lastCompleted="fixture-launch")
                client = series_client(address, steps=steps)
                phase["lastCompleted"] = "tcp-client-completion"
            phase["operation"] = "tcp-fixture-completion"
            upstream = server.result(timeout=TIMEOUT)
            result = {"upstream": upstream, "downstream": client}
            phase["lastCompleted"] = "tcp-fixture-completion"
            if steps == LONG_STEPS:
                phase["operation"] = "tcp-reconnect"
                resumed = pool.submit(restart_fixture, listener)
                client_reconnect = restart_client(address)
                fixture_reconnect = resumed.result(timeout=TIMEOUT)
                verify_restart(fixture_reconnect, client_reconnect)
                result["reconnect"] = {"fixtureRequests": fixture_reconnect, "client": client_reconnect}
                phase["lastCompleted"] = "tcp-reconnect"
            phase["operation"] = "verify-mixed" if mixed else "verify-tcp"
            if mixed:
                result.update(mixed=mixed_evidence(fixture, spans, [start, time.monotonic_ns()]), datagrams=results)
                verify_mixed(upstream, client, result["mixed"], steps=steps)
            else:
                verify_series(upstream, client, steps)
    except (OSError, EOFError, ValueError, KeyboardInterrupt):
        verified = {flow: len(frames) for flow, frames in fixture["tcp"].items()}
        phase["progress"] = {"fixtureTcpFlowsRegistered": len(verified), "fixtureTcpRequestsVerified": verified,
                             "fixtureTcpFlowsCompleted": len(completed), "fixtureTcpCompletedFlowIds": sorted(completed),
                             "expectedTcpFlows": SERIES_FLOWS, "expectedTcpRequestsPerFlow": steps}
        if mixed:
            phase["progress"].update(fixtureUdpReceived=len(fixture["udp"]), clientUdpVerified=len(spans),
                                     expectedUdpCount=len(HEV_UDP_VECTORS) * steps)
        raise
    if steps == LONG_STEPS:
        result["fixtureCpuNs"] = time.process_time_ns() - cpu
    return result


def udp_vectors(series, steps=SERIES_STEPS):
    return HEV_UDP_VECTORS * steps if series else HEV_UDP_VECTORS


def direct_control(family=socket.AF_INET, *, dns=False, series=False, steps=SERIES_STEPS):
    label = FAMILIES[family][0]
    with native.pair(family, "tcp") as peers:
        tcp = native.tcp_exchange(*peers)
    result = {f"{label}-tcp": tcp}
    for protocol, vectors in ([("udp", udp_vectors(series, steps)), ("dns", DNS_VECTORS)] if dns else [("udp", udp_vectors(series, steps))]):
        with native.pair(family, "udp") as peers:
            result[f"{label}-{protocol}"] = native.udp_exchange(*peers, vectors=vectors)
            native.require_udp_quiet(*peers)
    return result


def probe_empty_reply(udp):
    if udp.send(PROBE_REQUEST) != len(PROBE_REQUEST):
        raise ValueError("partial empty-reply probe submission")
    received = udp.recv(65535)
    if received == b"":
        return {"forwarded": True, "boundary": native.receive_datagram(udp, PROBE_BOUNDARY)}
    return {"forwarded": False, "boundary": native.verify_payload(received, PROBE_BOUNDARY)}


def restart_fixture(listener, family=None):
    observed = []
    for step in (0, 1):
        stream, _ = listener.accept()
        with stream:
            stream.settimeout(TIMEOUT)
            if family is not None:
                handshake(stream, 1, 0, family)
            request, reply = series_frame(0, step), series_frame(0, step, reverse=True)
            observed.append(native.verify_payload(exact(stream, len(request)), request))
            stream.sendall(reply)
            # Ensure the peer has validated the useful reply before closing either way.
            if exact(stream, 1) != b"q":
                raise ValueError("fault fixture did not receive confirmation of useful data")
            if step == 0:
                linger = struct.pack("HH" if os.name == "nt" else "ii", 1, 0)
                stream.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
            else:
                stream.shutdown(socket.SHUT_WR)
    return observed


def restart_client(address):
    observations = []
    reply_hashes = []
    for step in (0, 1):
        with socket.create_connection(address, timeout=TIMEOUT) as stream:
            request, reply = series_frame(0, step), series_frame(0, step, reverse=True)
            stream.sendall(request)
            reply_hashes.append(native.verify_payload(exact(stream, len(reply)), reply))
            stream.sendall(b"q")
            try:
                if stream.recv(1):
                    raise ValueError("extra payload after fixture closure")
                terminal = "eof"
            except ConnectionResetError:
                terminal = "reset"
            observations.append(terminal)
    return {"replies": reply_hashes, "terminal": observations}


def verify_restart(requests, client):
    expected = [native.verify_payload(series_frame(0, step), series_frame(0, step)) for step in (0, 1)]
    replies = [native.verify_payload(series_frame(0, step, reverse=True), series_frame(0, step, reverse=True))
               for step in (0, 1)]
    message = "incomplete useful transfer, fault observation or application reconnect"
    for field, values, wanted in (("fixtureRequests", requests, expected), ("client.replies", client["replies"], replies)):
        if values != wanted:
            index = next((index for index, (seen, expect) in enumerate(zip(values, wanted)) if seen != expect), None)
            observed = values[index] if index is not None else None
            raise SeriesEvidenceError(message, "reconnect-payload", field=field, index=index,
                                      expectedCount=len(wanted), observedCount=len(values),
                                      expected=wanted[index] if index is not None else None,
                                      observed={key: observed.get(key) for key in ("bytes", "sha256")}
                                      if isinstance(observed, dict) else None)
    terminal = client["terminal"]
    if len(terminal) != 2 or terminal[0] not in ("eof", "reset") or terminal[1] != "eof":
        raise SeriesEvidenceError(message, "reconnect-terminal", expected=[["eof", "reset"], ["eof"]],
                                  observedCount=len(terminal),
                                  observed=[state if state in ("eof", "reset") else "unrecognized" for state in terminal[:2]])


def profile_vectors(diagnostic, series, steps, *, dns):
    if diagnostic in {"tcp", "tcp-deferred-eof", "tcp-server-first-eof"}:
        return ()
    if diagnostic == "udp":
        return ((PORT, udp_vectors(False, steps)[:1]),)
    if diagnostic == "dns":
        return ((DNS_PORT, DNS_VECTORS),)
    vectors = ((PORT, udp_vectors(series, steps)),)
    return vectors + ((DNS_PORT, DNS_VECTORS),) if dns else vectors


def dns_observe(events, event, *, index=None, payload=None):
    if events is None:
        return
    record = {"event": event, "atNs": time.monotonic_ns()}
    if index is not None:
        record["messageIndex"] = index
    if payload is not None:
        record.update(size=len(payload), sha256=hashlib.sha256(payload).hexdigest())
    # One association and a fixed vector list. Keep a hard bound even if called incorrectly.
    if len(events) < 3 + 4 * len(DNS_VECTORS):
        events.append(record)


def failure_detail(error, stage):
    if isinstance(error, TimeoutError) or isinstance(error.__cause__, TimeoutError):
        return f"deadline expired at {stage}"
    return (str(error).strip() or f"{type(error).__name__} at {stage}")[:512]


def server_first_tcp(stream, *, fixture, trace):
    side = "fixture" if fixture else "client"
    sent = "fixture-to-client" if fixture else "client-to-fixture"
    received = "client-to-fixture" if fixture else "fixture-to-client"
    request, reply = native.TCP_PAYLOADS

    def write(payload):
        trace_event(trace, "tcp-send-and-half-close", side=side, flow=0, direction=sent)
        native.write_then_close(stream, payload)
        trace_event(trace, "tcp-write-half-closed", side=side, flow=0, direction=sent)

    def read(payload):
        trace_event(trace, "tcp-read-and-eof", side=side, flow=0, direction=received)
        try:
            result = native.drain_stream(stream, payload)
        except (OSError, ValueError) as error:
            trace_event(trace, "tcp-read-and-eof", side=side, flow=0, direction=received, error=error)
            raise
        trace_event(trace, "tcp-read-eof-verified", side=side, flow=0, direction=received,
                    tcpTerminal="eof", payload=result)
        return result

    if fixture:
        write(reply)
        return read(request)
    result = read(reply)
    write(request)
    return result


def serve(listener, lifetime, family=socket.AF_INET, *, dns=False, probe=True, series=False, timing=None, steps=SERIES_STEPS,
          diagnostic=None, trace=None, before_stop=None, dns_events=None, comparison=None, first_exchange=None):
    upstream_tcp = None
    if diagnostic not in {"udp", "dns"}:
        trace_event(trace, "tcp-accept", side="fixture", flow=0)
        tcp, _ = listener.accept()
        with tcp:
            tcp.settimeout(TIMEOUT)
            trace_event(trace, "tcp-socks-handshake", side="fixture", flow=0)
            handshake(tcp, 1, 0, family)
            if diagnostic == "tcp-server-first-eof":
                upstream_tcp = server_first_tcp(tcp, fixture=True, trace=trace)
            else:
                deferred = diagnostic == "tcp-deferred-eof"
                operation = "tcp-read-request" if deferred else "tcp-read-and-eof"
                trace_event(trace, operation, side="fixture", flow=0, direction="client-to-fixture")
                upstream_tcp = native.drain_stream(tcp, native.TCP_PAYLOADS[0], require_eof=not deferred)
                trace_event(trace, operation, side="fixture", flow=0,
                            payload=upstream_tcp, tcpTerminal="unconfirmed" if deferred else "eof")
                native.write_then_close(tcp, native.TCP_PAYLOADS[1])
                if deferred:
                    native.drain_stream(tcp, b"")
                    trace_event(trace, "tcp-request-eof", side="fixture", flow=0, tcpTerminal="eof")

    with ThreadPoolExecutor(max_workers=SERIES_FLOWS) as pool:
        observations = [upstream_tcp]
        pending = None
        if series:
            tcp_timing = timing["tcp"] if timing is not None else None
            if comparison is None:
                pending = start_series(listener, pool, family, tcp_timing,
                                       steps=steps, stall=timing.get("stall") if timing is not None else None,
                                       first_exchange=first_exchange)
            else:
                pending = comparison.start_series(listener, pool, family, tcp_timing)
        sessions = []
        for port, vectors in profile_vectors(diagnostic, series, steps, dns=dns):
            protocol = "dns" if port == DNS_PORT else "udp"
            observations_dns = dns_events if port == DNS_PORT else None
            dns_observe(observations_dns, "fixture-awaiting-association")
            trace_event(trace, protocol + "-association-accept", side="fixture", flow=0)
            control, _ = listener.accept()
            dns_observe(observations_dns, "fixture-association-accepted")
            lifetime.enter_context(control)
            datagrams = lifetime.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
            control.settimeout(TIMEOUT)
            datagrams.settimeout(TIMEOUT)
            datagrams.bind(("127.0.0.1", 0))
            framing = comparison.framing(lifetime, family, port) if comparison is not None else None
            trace_event(trace, protocol + "-socks-handshake", side="fixture", flow=0)
            handshake(control, 3, datagrams.getsockname()[1], family)
            dns_observe(observations_dns, "fixture-association-ready")
            upstream = []
            endpoint = None
            for index, (request, response) in enumerate(vectors):
                trace_event(trace, protocol + "-receive", side="fixture", flow=0, index=index,
                            direction="client-to-fixture")
                packet, sender = datagrams.recvfrom(65535)
                if sender[0] != "127.0.0.1" or (endpoint is not None and sender != endpoint):
                    raise ValueError("unexpected source for the closed UDP association")
                endpoint = sender
                payload = parse_fixture_packet(packet, family, port)
                if framing is not None:
                    payload = framing.transfer(payload)
                dns_observe(observations_dns, "fixture-request-read", index=index, payload=payload)
                upstream.append(native.verify_payload(payload, request))
                if timing is not None and port == PORT:
                    timing["udp"].append(time.monotonic_ns())
                reply = framing.transfer(response, reverse=True) if framing is not None else response
                datagrams.sendto(udp_header(family, port) + reply, endpoint)
                dns_observe(observations_dns, "fixture-reply-submitted", index=index, payload=response)
            if probe and port == PORT:
                packet, sender = datagrams.recvfrom(65535)
                if sender != endpoint or parse_fixture_packet(packet, family, port) != PROBE_REQUEST:
                    raise ValueError("unexpected empty-reply probe")
                for reply in (b"", PROBE_BOUNDARY):
                    wire = framing.transfer(reply, reverse=True) if framing is not None else reply
                    datagrams.sendto(udp_header(family, port) + wire, endpoint)
            if framing is not None:
                framing.finish()
            sessions.append((control, datagrams, upstream))
        if pending is not None:
            observations.append(finish_series(pending, steps))
        if steps == LONG_STEPS:
            timing["reconnect"] = restart_fixture(listener, family)
        if before_stop is not None:
            before_stop.set_result((observations, sessions))
        for control, _, _ in sessions:
            if control.recv(1):
                raise ValueError("unexpected traffic on UDP association control socket")
        return ((*observations, *(upstream for _, _, upstream in sessions)),
                tuple(datagrams for _, datagrams, _ in sessions))


def finish_udp(served, clients):
    observations, associations = served.result(timeout=TIMEOUT)
    native.require_udp_quiet(*clients, *associations)
    return observations


def ns_identity():
    info = Path("/proc/self/ns/net").stat()
    return f"{info.st_dev}:{info.st_ino}"


def ip(*args):
    return subprocess.check_output(["ip", *args], stderr=subprocess.STDOUT, timeout=5)


class IsolationError(ValueError):
    """The worker cannot attest an isolated trial."""


def isolated(parent, *, family=None):
    mapping = Path("/proc/self/uid_map").read_text(encoding="ascii").split()
    if (not parent or os.geteuid() != 0 or len(mapping) != 3 or mapping[0] != "0"
            or mapping[1] == "0" or mapping[2] != "1" or ns_identity() == parent):
        raise IsolationError("an independent user and network namespace is required")
    expected = {"lo", DEVICE} if family else {"lo"}
    if {name for _, name in socket.if_nameindex()} != expected:
        raise IsolationError("unexpected interfaces in the test namespace")
    for candidate_family, (_, _, target, prefix, flag, _) in FAMILIES.items():
        routes = json.loads(ip("-j", flag, "route", "show", "table", "main"))
        check_main_routes(routes, target, prefix, flag, active=candidate_family == family)


def check_main_routes(routes, target, prefix, flag, *, active):
    if any(route.get("dev") != DEVICE or "gateway" in route or "via" in route
           or "nexthops" in route or route.get("dst") == "default" for route in routes):
        raise IsolationError(f"unsafe {flag} main routes in the test namespace")
    if active:
        valid = len(routes) == 1 and routes[0].get("dst") in {target, f"{target}/{prefix}"}
    else:
        valid = not routes
    if not valid:
        raise ValueError(f"unexpected {flag} main routes in the test namespace")


def route_command(args, trace, *, check=True):
    command = ["ip", *args]
    try:
        process = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=5)
    except (OSError, subprocess.SubprocessError) as error:
        detail = {"command": command, "error": type(error).__name__}
        for stream in ("stdout", "stderr"):
            data = getattr(error, stream, None)
            detail[stream] = data.decode(errors="replace") if isinstance(data, bytes) else data
        trace.append(detail)
        if check:
            raise
        return
    trace.append({"command": command, "exitCode": process.returncode,
                  "stdout": process.stdout, "stderr": process.stderr})
    if check:
        process.check_returncode()


def route_snapshot(path, observation, stage, *, command=None):
    if path is None:
        return
    events = observation.setdefault("routeStages", [])
    event = {"stage": stage, "namespace": ns_identity(), "commands": []}
    events.append(event)
    try:
        if command:
            route_command(command, event["commands"])
    finally:
        route_command(("-j", "link", "show"), event["commands"], check=False)
        for flag in ("-4", "-6"):
            for args in (("address", "show"), ("route", "show", "table", "all"), ("rule", "show")):
                route_command(("-j", flag, *args), event["commands"], check=False)
        save(path, observation)


def open_tun(parent, lifetime, family=socket.AF_INET, *, packet_information=False, diagnostic=None,
             ownership=None, trial_identity=None):
    import fcntl  # Linux only

    isolated(parent)
    observation = {"parentNamespace": parent, "family": FAMILIES[family][0], "trial": trial_identity}
    route_snapshot(diagnostic, observation, "before")
    fd = os.open("/dev/net/tun", os.O_RDWR | os.O_CLOEXEC)
    lifetime.callback(os.close, fd)
    if ownership is not None:
        ownership["fd"] = fd
    flags = 0x0001 if packet_information else 0x1001  # IFF_TUN, optionally IFF_NO_PI.
    fcntl.ioctl(fd, 0x400454ca, struct.pack("16sH22x", DEVICE.encode(), flags))
    if ownership is not None:
        ownership["interfaceCreated"] = True
    route_snapshot(diagnostic, observation, "created")
    _, client, target, prefix, flag, _ = FAMILIES[family]
    address_args = ["nodad", "noprefixroute"] if family == socket.AF_INET6 else []
    steps = (
        ("addrgenmode", ("link", "set", "dev", DEVICE, "addrgenmode", "none")),
        ("address", (flag, "address", "add", f"{client}/{prefix}", "dev", DEVICE, *address_args)),
        ("up", ("link", "set", "dev", DEVICE, "mtu", str(MTU), "up")),
        ("route", (flag, "route", "add", f"{target}/{prefix}", "dev", DEVICE, "src", client)),
    )
    for stage, args in steps:
        if diagnostic is None:
            ip(*args)
        else:
            route_snapshot(diagnostic, observation, stage, command=args)
    isolated(parent, family=family)
    return fd


def released_tun_snapshot(diagnostic):
    if diagnostic.is_file():
        route_snapshot(diagnostic, load(diagnostic), "after-release")


def configuration(port):
    return (f"tunnel:\n  mtu: {MTU}\n  icmp: off\n"
            "  offload:\n    tso: false\n    uso: false\n    jumbo: false\n"
            "socks5:\n  address: 127.0.0.1\n"
            f"  port: {port}\n  udp: udp\n  pipeline: false\n  tcp-fastopen: false\n"
            "misc:\n  connect-timeout: 2000\n  tcp-read-write-timeout: 4000\n"
            "  udp-read-write-timeout: 4000\n  log-file: stderr\n  log-level: warn\n")


def driver_command(candidate, executable, fd, reader, port, config, family):
    proxy = f"socks5://127.0.0.1:{port}"
    if candidate == "go":
        return [str(executable), "--device", f"fd://{fd}", "--proxy", proxy,
                "--mtu", str(MTU), "--loglevel", "warn"], (fd,)
    if candidate == "rust":
        return [str(executable), str(fd), str(reader), str(port), str(MTU), FAMILIES[family][0]], (fd, reader)
    if candidate not in VARIANTS:
        raise ValueError("unknown test candidate")
    config.write_text(configuration(port), encoding="utf-8")
    return [str(executable), str(config), str(fd), str(reader)], (fd, reader)


class DriverExited(ValueError):
    """Candidate exited before the fixture requested Stop."""


def driver_ready(child, *, wait=False):
    if wait:
        try:
            child.wait(timeout=0.25)
        except subprocess.TimeoutExpired:
            return
    if (code := child.poll()) is not None:
        raise DriverExited(f"candidate exited before useful transfer or requested Stop (exit {code})")


def trace_event(path, stage, *, error=None, **facts):
    if path is None:
        return
    entry = {"stage": stage, "atNs": time.monotonic_ns(), **facts}
    if error is not None:
        entry.update(problem=type(error).__name__, detail=failure_detail(error, stage),
                     payload=getattr(error, "evidence", None))
    with path.open("a", encoding="utf-8") as log:
        log.write(json.dumps(entry) + "\n")


def finalize_driver(child, log_path, lifecycle_path, lifecycle):
    lifecycle["forcedExit"] = child.poll() is None
    try:
        if lifecycle["forcedExit"]:
            child.kill()
            child.wait(timeout=TIMEOUT)
    except (OSError, subprocess.SubprocessError) as cleanup_error:
        lifecycle["driverCleanupProblem"] = type(cleanup_error).__name__
        if "problem" not in lifecycle:
            raise
    finally:
        lifecycle["exitCode"] = child.returncode
        try:
            lifecycle["driverLog"] = identity_file(log_path)
            if lifecycle["driverLog"]["size"] >= WORKER_FILE_LIMIT:
                lifecycle["driverLogObservation"] = "file-limit-reached"
        except OSError as diagnostic_error:
            lifecycle["diagnosticProblem"] = type(diagnostic_error).__name__
            if "problem" not in lifecycle and "driverCleanupProblem" not in lifecycle:
                raise
        finally:
            try:
                save(lifecycle_path, lifecycle)
            except OSError as write_error:
                if "problem" not in lifecycle:
                    raise
                print(f"driver lifecycle write failed ({type(write_error).__name__}); "
                      f"primary {lifecycle['problem']} at {lifecycle.get('stage')}", file=sys.stderr, flush=True)


def go_cli_control(command, inherited, directory, label):
    legacy = ["-mtu" if item == "--mtu" else item for item in command]
    for kind, argv in (("current", command), ("legacy", legacy)):
        process = subprocess.run([*argv, "--version"], pass_fds=inherited, cwd=directory,
                                 capture_output=True, timeout=5)
        save(directory / f"{label}-cli-{kind}.json", {"command": [*argv, "--version"],
             "exitCode": process.returncode, "stdout": process.stdout.decode(errors="replace")[:16384],
             "stderr": process.stderr.decode(errors="replace")[:16384]})
        if kind == "current" and process.returncode:
            raise DriverExited("pinned Go CLI rejected the exact launch arguments")
        if kind == "legacy" and (not process.returncode or b"unknown shorthand flag" not in process.stderr
                                or b"-mtu" not in process.stderr):
            raise ValueError("Go CLI accepted or misclassified the historical incompatible argument")


def tun_format(fd, family, *, requested_pi):
    import fcntl
    device, flags = struct.unpack("16sH22x", fcntl.ioctl(fd, 0x800454d2, bytes(40)))  # TUNGETIFF
    return {"device": device.rstrip(b"\x00").decode("ascii"), "flags": flags,
            "requestedPacketInformation": requested_pi, "observedFrameFormat": None,
            "family": FAMILIES[family][0]}


def go_stop_observation(child, fd):
    fields = {"State", "Threads", "SigBlk", "SigIgn", "SigCgt", "SigPnd", "ShdPnd"}
    process = Path("/proc") / str(child.pid)
    result = {"exitCode": child.poll(), "parentFd": fd}
    try:
        info = os.fstat(fd)
        result["parentFdIdentity"] = [info.st_dev, info.st_ino, info.st_rdev]
        result["childFd"] = os.readlink(process / "fd" / str(fd))
    except OSError as error:
        result["fdObservationError"] = type(error).__name__
    try:
        status = (process / "status").read_text(encoding="ascii").splitlines()
        result["status"] = {key: value.strip() for key, _, value in
                            (line.partition(":") for line in status) if key in fields}
        tasks = sorted((process / "task").iterdir(), key=lambda path: int(path.name))
        result["tasks"] = [{"tid": int(task.name), "wait": (task / "wchan").read_text().strip()}
                           for task in tasks[:64]]
        result["tasksTruncated"] = len(tasks) > 64
    except OSError as error:
        result["observationError"] = type(error).__name__
    return result


def stop_driver(candidate, child, writer):
    driver_ready(child)
    if candidate == "go":
        handle = os.pidfd_open(child.pid)
        try:
            signal.pidfd_send_signal(handle, signal.SIGINT)
        finally:
            os.close(handle)
        return {"method": "pidfd", "signal": "SIGINT", "result": 0}
    stop = {"method": "pipe", "bytesWritten": os.write(writer, b"q")}
    if stop["bytesWritten"] != 1:
        raise ValueError("candidate Stop was not submitted")
    return stop


class MixedCompletionWaitExpired(TimeoutError):
    def __init__(self, started, observed):
        super().__init__("mixed TCP client result not ready at the join deadline")
        self.evidence = {"waitStartedNs": started, "observedAtNs": observed, "timeoutSeconds": TIMEOUT}


def wait_for_mixed_client(client):
    started = time.monotonic_ns()
    if wait((client,), timeout=TIMEOUT).not_done:
        raise MixedCompletionWaitExpired(started, time.monotonic_ns())
    return client.result()


def trial(directory, label, executable, fd, family, parent, candidate, trial_binding, *, series=False,
          steps=SERIES_STEPS, diagnostic=None, approved_image=None, comparison=None):
    name, _, target, _, _, _ = FAMILIES[family]
    if comparison is not None:
        comparison.begin()
    probe = candidate in VARIANTS
    inherited_tun = os.fstat(fd)
    lifecycle_path = directory / f"{label}-lifecycle.json"
    lifecycle = {"trial": trial_binding, "binary": executable_identity(executable)}
    if approved_image is not None and lifecycle["binary"] != approved_image:
        raise ValueError("staged Rust A/B image changed")
    trace = directory / f"{label}-trace.jsonl" if diagnostic else None
    if diagnostic:
        trace_event(trace, "tun-acquired", trial=trial_binding, format=tun_format(fd, family, requested_pi=(candidate == "rust")))
    with ExitStack() as lifetime, ExitStack() as fixture_lifetime:
        listener = lifetime.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
        log = lifetime.enter_context((directory / f"{label}-driver.log").open("xb"))
        listener.settimeout(TIMEOUT)
        listener.bind(("127.0.0.1", 0))
        listener.listen(max(3, SERIES_FLOWS))
        reader, writer = os.pipe()
        read_end = lifetime.enter_context(os.fdopen(reader, "rb"))
        lifetime.callback(os.close, writer)
        command, inherited = driver_command(candidate, executable, fd, reader, listener.getsockname()[1],
                                            directory / f"{label}.yml", family)
        lifecycle.update(command=command, stage="launch")
        save(lifecycle_path, lifecycle)
        if diagnostic == "startup" and candidate == "go":
            go_cli_control(command, inherited, directory, label)
        environment = None
        if candidate == "rust":
            environment = {**os.environ, "ADPI_RUST_DIAGNOSTIC": "1" if diagnostic else "0"}
        started = time.monotonic_ns()
        with subprocess.Popen(command, pass_fds=inherited, cwd=directory, env=environment,
                              stdout=log, stderr=subprocess.STDOUT) as child:
            read_end.close()
            try:
                driver_ready(child, wait=True)
            except DriverExited:
                lifecycle.update(exitCode=child.returncode, problem="DriverExited", earlyExit=True,
                                 classification="driver_startup_exit", driverLog=identity_file(directory / f"{label}-driver.log"))
                save(lifecycle_path, lifecycle)
                raise
            lifecycle["startupObservationNs"] = time.monotonic_ns() - started
            started = time.monotonic_ns()
            if diagnostic == "startup":
                try:
                    lifecycle["stage"] = "stop"
                    if candidate == "go":
                        lifecycle["beforeStop"] = go_stop_observation(child, fd)
                    lifecycle["stop"] = stop_driver(candidate, child, writer)
                    if child.wait(timeout=TIMEOUT) != 0:
                        raise ValueError("candidate did not stop normally")
                except (OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as error:
                    lifecycle.update(problem=type(error).__name__, detail=failure_detail(error, "stop"),
                                     exitCodeBeforeCleanup=child.poll())
                    if isinstance(error, subprocess.TimeoutExpired):
                        lifecycle["classification"] = "stop_timeout"
                    raise
                finally:
                    if candidate == "go" and child.poll() is None:
                        lifecycle["beforeForcedExit"] = go_stop_observation(child, fd)
                    finalize_driver(child, directory / f"{label}-driver.log", lifecycle_path, lifecycle)
                lifecycle.update(externalFdRetained=os.path.samestat(inherited_tun, os.fstat(fd)))
                if not lifecycle["externalFdRetained"]:
                    raise ValueError("candidate changed the borrowed descriptor")
                return {"diagnostic": diagnostic, "liveBeforeStop": True}, lifecycle
            with ThreadPoolExecutor(max_workers=2) as proxy:
                fixture = {"tcp": {}, "udp": [], "stall": []} if series else None
                extended = steps == LONG_STEPS
                cpu_before = native.cpu_snapshot(True) if extended else None
                middle = None
                before_stop = Future() if diagnostic and candidate == "go" else None
                dns_events = []
                observe_first_exchange = (candidate == "go" and series and steps == SERIES_STEPS
                                          and diagnostic is None and comparison is None)
                # Each task replaces only its own slot. Serialize a snapshot on the existing failure path.
                fixture_first = client_first = None
                if observe_first_exchange:
                    fixture_first = [{"phase": "not-started", "flow": None}] * SERIES_FLOWS
                    client_first = [{"phase": "not-started", "flow": index} for index in range(SERIES_FLOWS)]
                served = proxy.submit(serve, listener, fixture_lifetime, family, dns=True,
                                      probe=probe, series=series, timing=fixture, steps=steps,
                                      diagnostic=diagnostic, trace=trace, before_stop=before_stop,
                                      dns_events=dns_events, comparison=comparison, first_exchange=fixture_first)
                fixture_failure = []

                def observe_fixture(future):
                    if (error := future.exception()) is not None:
                        fixture_failure.append((time.monotonic_ns(), error))
                        if before_stop is not None and not before_stop.done():
                            before_stop.set_exception(error)
                        trace_event(trace, "fixture-future", error=error)

                served.add_done_callback(observe_fixture)
                stage = "tcp-connect"
                last_completed = "launch-observation"
                attached = time.monotonic_ns()
                datagram_progress = {}
                tcp_operations = {}
                try:
                    isolated(parent, family=family)
                    if candidate == "go" or approved_image is not None:
                        stage = "executed-binary"
                        lifecycle["executedBinary"] = executed_binary(child.pid, lifecycle["binary"])
                        stage = "tcp-connect"
                    downstream_tcp = None
                    if diagnostic not in {"udp", "dns"}:
                        with socket.create_connection((target, PORT), timeout=TIMEOUT) as tcp:
                            deferred = diagnostic == "tcp-deferred-eof"
                            server_first = diagnostic == "tcp-server-first-eof"
                            stage = ("tcp-server-first-eof" if server_first else
                                     "tcp-send-request" if deferred else "tcp-send-and-half-close")
                            trace_event(trace, stage, flow=0, direction="client-to-fixture")
                            if server_first:
                                downstream_tcp = server_first_tcp(tcp, fixture=False, trace=trace)
                            elif deferred:
                                tcp.sendall(native.TCP_PAYLOADS[0])
                                stage = "tcp-read-reply"
                                downstream_tcp = native.drain_stream(tcp, native.TCP_PAYLOADS[1], require_eof=False)
                                trace_event(trace, stage, flow=0, direction="fixture-to-client",
                                            tcpTerminal="unconfirmed", payload=downstream_tcp)
                                stage = "tcp-deferred-half-close"
                                tcp.shutdown(socket.SHUT_WR)
                                trace_event(trace, stage, flow=0, direction="client-to-fixture")
                                stage = "tcp-reply-eof"
                                native.drain_stream(tcp, b"")
                            else:
                                native.write_then_close(tcp, native.TCP_PAYLOADS[0])
                                stage = "tcp-read-and-eof"
                                downstream_tcp = native.drain_stream(tcp, native.TCP_PAYLOADS[1])
                            trace_event(trace, stage, side="client", flow=0, direction="fixture-to-client",
                                        tcpTerminal="eof", payload=downstream_tcp)
                            last_completed = stage
                    series_sample, spans = [], []
                    mix_start = time.monotonic_ns()
                    if series:
                        stage = "mixed-tcp-barrier"
                        tcp_ready = Event()

                        def observe():
                            series_sample.append(native.process_snapshot(child.pid))
                            tcp_ready.set()

                        client_tcp = proxy.submit(series_client, (target, PORT), observe=observe, steps=steps,
                                                  operations=tcp_operations, first_exchange=client_first)
                        if not tcp_ready.wait(TIMEOUT):
                            if client_tcp.done():
                                client_tcp.result()
                            raise ValueError("mixed TCP peers did not reach the barrier")
                    downstream = []
                    clients = []
                    empty_reply = None
                    for port, vectors in profile_vectors(diagnostic, series, steps, dns=True):
                        stage = "dns" if port == DNS_PORT else "udp"
                        index, response = 0, vectors[0][1]
                        datagram_progress[stage] = {"expected": len(vectors), "submitted": 0, "verified": 0}
                        udp = lifetime.enter_context(socket.socket(family, socket.SOCK_DGRAM))
                        clients.append(udp)
                        udp.settimeout(TIMEOUT)
                        udp.connect((target, port))
                        replies = []
                        mixed_udp = series and port == PORT
                        for index, (request, response) in enumerate(paced_udp(steps) if mixed_udp else vectors):
                            stage = "dns" if port == DNS_PORT else "udp"
                            trace_event(trace, stage, flow=0, index=index, direction="client-to-fixture")
                            sent = time.monotonic_ns()
                            if udp.send(request) != len(request):
                                raise ValueError("partial UDP fixture submission")
                            datagram_progress[stage]["submitted"] += 1
                            if stage == "dns":
                                dns_observe(dns_events, "client-request-submitted", index=index, payload=request)
                            replies.append(native.receive_datagram(udp, response))
                            datagram_progress[stage]["verified"] += 1
                            if stage == "dns":
                                dns_observe(dns_events, "client-reply-verified", index=index, payload=response)
                            trace_event(trace, stage, flow=0, index=index, direction="fixture-to-client",
                                        payload=replies[-1])
                            if mixed_udp:
                                spans.append([sent, time.monotonic_ns()])
                                if extended and index == len(vectors) // 2:
                                    middle = native.process_snapshot(child.pid)
                        last_completed = stage
                        if probe and port == PORT:
                            stage = "empty-udp-reply-control"
                            empty_reply = probe_empty_reply(udp)
                            last_completed = stage
                        downstream.append(replies)
                    if series:
                        stage = "mixed-tcp-completion"
                        client_series = wait_for_mixed_client(client_tcp)
                    mix_end = time.monotonic_ns()
                    if extended:
                        stage = "tcp-reconnect"
                        reconnect = restart_client((target, PORT))
                        last_completed = stage
                        stage = "idle-before-stop"
                        time.sleep(IDLE_SECONDS)
                    stage = "pre-stop-resource-sample"
                    running = native.process_snapshot(child.pid)
                    isolated(parent, family=family)
                    if before_stop is not None:
                        stage = "fixture-before-stop"
                        observations, associations = before_stop.result(timeout=TIMEOUT)
                        if clients:
                            native.require_udp_quiet(*clients, *(datagrams for _, datagrams, _ in associations))
                        save(directory / f"{label}-transfer.json", {
                            "trial": trial_binding, "diagnostic": diagnostic,
                            "tcp": [observations[0], downstream_tcp],
                            "tcpMixed": [observations[1], client_series] if series else None,
                            "upstream": [payloads for _, _, payloads in associations],
                            "downstream": downstream, "udpQueuesChecked": len(clients) * 2,
                        })
                        lifecycle["beforeStop"] = go_stop_observation(child, fd)
                    if diagnostic in {"tcp-deferred-eof", "tcp-server-first-eof"}:
                        stage = "fixture-before-stop"
                        finish_udp(served, ())
                        last_completed = "fixture-request-eof"
                    stage = "stop"
                    stop = stop_driver(candidate, child, writer)
                    lifecycle.update(stop=stop, runningSample=running)
                    save(lifecycle_path, lifecycle)
                    exit_code = child.wait(timeout=TIMEOUT)
                    lifecycle["exitCode"] = exit_code
                    save(lifecycle_path, lifecycle)
                    if exit_code != 0:
                        raise ValueError("candidate did not stop normally")
                    stage = "fixture-future"
                    upstream_tcp, *upstream = finish_udp(served, clients)
                    if extended:
                        cpu_after = native.cpu_snapshot(True)
                        lifecycle["longSamples"] = {
                            "middle": middle, "idleBeforeStop": running,
                            "cpuNsThroughExit": {name: cpu_after[name] - cpu_before[name] for name in cpu_after},
                        }
                except IsolationError:
                    raise
                except (OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as error:
                    failed_at = time.monotonic_ns()
                    code = child.poll()
                    observed = fixture_failure[0] if fixture_failure else None
                    primary = observed[1] if observed and observed[0] <= failed_at else error
                    early_exit = code is not None and stage not in {"stop", "fixture-future"}
                    timeout = isinstance(primary, TimeoutError) or isinstance(primary.__cause__, TimeoutError)
                    classification = ("driver_exit" if early_exit else
                                      "stop_timeout" if stage == "stop" and isinstance(error, subprocess.TimeoutExpired)
                                      else "mixed_completion_wait_timeout" if isinstance(primary, MixedCompletionWaitExpired)
                                      else "transport_timeout" if timeout and code is None else "fixture_failure")
                    lifecycle.update(stage=stage, problem=type(primary).__name__, detail=failure_detail(primary, stage),
                                     firstReportedBy="fixture" if observed and observed[0] <= failed_at else "trial",
                                     clientDetail=failure_detail(error, stage),
                                     classification=classification,
                                     payload=getattr(primary, "evidence", None), clientProblem=type(error).__name__,
                                     exitCodeBeforeCleanup=code,
                                     earlyExit=early_exit)
                    lifecycle.update(lastCompleted=last_completed, elapsedNs=failed_at - attached,
                                     datagramProgress=datagram_progress)
                    try:
                        trace_event(trace, stage, error=error, direction="fixture-to-client",
                                    tcpTerminal="unconfirmed" if stage.startswith("tcp") else None)
                    except OSError as diagnostic_error:
                        lifecycle["diagnosticProblem"] = type(diagnostic_error).__name__
                    if isinstance(error, MixedCompletionWaitExpired):
                        lifecycle["clientWait"] = error.evidence
                    if series and stage in {"mixed-tcp-barrier", "mixed-tcp-completion"}:
                        lifecycle["mixedTcpProgress"] = {
                            "expectedExchangesPerFlow": steps, "expectedFlows": SERIES_FLOWS,
                            "client": dict(tcp_operations),
                            "fixtureVerifiedPerFlow": {flow: len(marks) for flow, marks in fixture["tcp"].copy().items()},
                            "observedAtNs": failed_at,
                        }
                        if observe_first_exchange:
                            lifecycle["mixedTcpProgress"]["firstExchange"] = {
                                "fixtureByAcceptSlot": fixture_first.copy(),
                                "clientByFlow": client_first.copy(),
                            }
                    if stage in {"udp", "dns"}:
                        lifecycle.update(flow=0, messageIndex=index, direction="fixture-to-client")
                    if stage == "dns":
                        lifecycle["dnsObservations"] = dns_events[:]
                        lifecycle["dnsExpectedReply"] = {"size": len(response),
                                                        "sha256": hashlib.sha256(response).hexdigest()}
                    save(lifecycle_path, lifecycle)
                    if isinstance(error, KeyboardInterrupt):
                        raise
                    if lifecycle["earlyExit"]:
                        raise DriverExited(f"candidate exited during {stage} (exit {code})") from None
                    if primary is not error:
                        raise primary from error
                    raise
                finally:
                    if before_stop is not None and child.poll() is None:
                        lifecycle["beforeForcedExit"] = go_stop_observation(child, fd)
                    finalize_driver(child, directory / f"{label}-driver.log", lifecycle_path, lifecycle)
    if not os.path.samestat(inherited_tun, os.fstat(fd)):
        raise ValueError("parent's TUN descriptor identity changed")
    if diagnostic and diagnostic != "mixed":
        lifecycle.update(externalFdRetained=True, udpQueuesChecked=len(clients) * 2)
        return {"diagnostic": diagnostic, "tcp": [upstream_tcp, downstream_tcp],
                "upstream": upstream, "downstream": downstream}, lifecycle
    result = {f"{name}-tcp": [upstream_tcp, downstream_tcp],
              "externalFdRetained": True, "exitCode": exit_code, "runningSample": running,
              "wallNs": time.monotonic_ns() - started, "zeroLengthUdpReply": empty_reply}
    driver_log = directory / f"{label}-driver.log"
    result["driverLog"] = identity_file(driver_log)
    if series:
        upstream_series = upstream.pop(0)
    for protocol, left, right in zip(("udp", "dns"), upstream, downstream, strict=True):
        result[f"{name}-{protocol}"] = [item for pair in zip(left, right, strict=True) for item in pair]
    if probe:
        result.update(driver_facts(driver_log))
    if series:
        timing = mixed_evidence(fixture, spans, [mix_start, mix_end])
        verify_mixed(upstream_series, client_series, timing, steps=steps)
        result["series"] = {"upstream": upstream_series, "downstream": client_series,
                            "mixed": timing, "activeSample": series_sample[0]}
        if steps == LONG_STEPS:
            verify_restart(fixture["reconnect"], reconnect)
            result["reconnect"] = {"fixtureRequests": fixture["reconnect"], "client": reconnect}
    lifecycle.update(externalFdRetained=True, udpQueuesChecked=len(clients) * 2,
                     driverLog=result["driverLog"])
    if comparison is not None:
        result["comparison"] = comparison.result()
    return result, lifecycle


def driver_facts(path):
    facts = path.read_text(encoding="utf-8", errors="replace")
    marker = re.search(r"^stopObserved=1 externalFdRetained=1 diagnostics=(\d+) maxRssKiB=(\d+)$", facts, re.M)
    if not marker:
        raise ValueError("missing resource or TUN ownership evidence")
    return {"externalFdRetained": True, "diagnostics": int(marker[1]), "maxRssKiB": int(marker[2])}


def trial_labels(variants):
    return [(candidate, family, f"{candidate}-{FAMILIES[family][0]}-{index + 1}")
            for index in range(ROUNDS) for family in FAMILIES for candidate in variants]


def worker_budget(variants, steps):
    if steps != LONG_STEPS:
        return 240
    # One direct control per family, then every scheduled candidate trial.
    # Each window gets the mixed-series limit plus one operation deadline each
    # for preparation/reconnect and release. Keep a separate namespace reserve.
    windows = len(FAMILIES) + len(trial_labels(variants))
    return windows * (LONG_WALL_SECONDS + 2 * TIMEOUT) + 2 * TIMEOUT


def binding(identity, candidate, family, label):
    return {"run": identity, "candidate": candidate, "family": FAMILIES[family][0],
            "round": int(label.rsplit("-", 1)[1])}


def failure_context(error, operation):
    facts = {"problem": type(error).__name__, "detail": failure_detail(error, operation)}
    if isinstance(error, SeriesEvidenceError):
        facts["oracle"] = {"check": error.check, **error.evidence}
    elif getattr(error, "evidence", None) is not None:
        facts["observation"] = error.evidence
    return facts


def direct_profiles(series):
    return ("direct", "direct-series") if series else ("direct",)


def direct_controls(directory, identity, *, series, steps):
    for profile in direct_profiles(series):
        completed = {}
        for family, (name, *_) in FAMILIES.items():
            phase = {"operation": "short-exchange" if profile == "direct" else "series-exchange", "lastCompleted": None}
            start = time.monotonic_ns()
            facts = {"identity": identity, "family": name, "component": "direct-control",
                     "stage": profile, "startedNs": start}
            status = directory / f"{profile}-{name}-status.json"
            print(f"{profile} {name} started", flush=True)
            save(status, {**facts, "outcome": "running", **phase})
            try:
                if profile == "direct":
                    completed.update(direct_control(family, dns=True))
                else:
                    completed[name] = direct_series(family, mixed=True, steps=steps, progress=phase)
                phase.update(operation="persist-result", lastCompleted="verified-exchange")
                # The previous family remains available if the next attempt is interrupted.
                temporary = directory / f"{profile}.json.tmp"
                save(temporary, completed)
                temporary.replace(directory / f"{profile}.json")
            except (OSError, EOFError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as error:
                failure = {**facts, **phase, "outcome": "interrupted" if isinstance(error, KeyboardInterrupt) else "failed",
                           "elapsedNs": time.monotonic_ns() - start, **failure_context(error, phase["operation"])}
                try:
                    save(status, failure)
                except OSError as write_error:
                    failure["diagnosticProblem"] = type(write_error).__name__
                    print(json.dumps(failure), file=sys.stderr, flush=True)
                    raise error from write_error
                print(json.dumps(failure), file=sys.stderr, flush=True)
                if isinstance(error, (KeyboardInterrupt, IsolationError)) or phase["operation"] == "persist-result":
                    raise
                return status
            save(status, {**facts, "outcome": "passed", "lastCompleted": "persist-result",
                          "elapsedNs": time.monotonic_ns() - start})
            print(f"{profile} {name} passed", flush=True)
    return None


def direct_resources(parent):
    isolated(parent)
    return {"fdCount": len(os.listdir("/proc/self/fd")), "threadCount": len(os.listdir("/proc/self/task")),
            "childCount": sum(path.name.isdecimal() and path.name != "1" for path in Path("/proc").iterdir())}


def direct_resources_released(before, after):
    return (set(before) == {"fdCount", "threadCount", "childCount"} and before == after
            and all(type(value) is int for sample in (before, after) for value in sample.values())
            and before["fdCount"] > 0 and before["threadCount"] == 1 and before["childCount"] == 0)


def worker(directory, parent, build_root, variants, identity, *, series=False, steps=SERIES_STEPS,
           only_routes=False, diagnostic_mode=None, approved_image=None, comparison_factory=None):
    import resource

    if os.getpid() != 1:
        raise IsolationError("expected namespace init")
    try:
        isolated(parent)
        resource.setrlimit(resource.RLIMIT_FSIZE, (WORKER_FILE_LIMIT, WORKER_FILE_LIMIT))
        ip("link", "set", "dev", "lo", "up")
        isolated(parent)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"namespace preparation: {error}", file=sys.stderr)
        return 2
    if not only_routes and not diagnostic_mode:
        before = direct_resources(parent)
        failure = direct_controls(directory, identity, series=series, steps=steps)
        if failure is not None:
            after = direct_resources(parent)
            if not direct_resources_released(before, after):
                raise ValueError("direct control resource release is unconfirmed")
            save(directory / "worker-cleanup.json", {"identity": identity, "exitCode": 3, "released": [],
                 "directFailure": {"status": failure.name, "record": identity_file(failure),
                                   "before": before, "after": after}})
            return 3
    elif only_routes:
        variants = ("route",)
    exit_code = 0
    released = []
    for candidate, family, label in trial_labels(variants):
        isolated(parent)
        before = len(os.listdir("/proc/self/fd"))
        trial_binding = binding(identity, candidate, family, label)
        print(f"{label} started", flush=True)
        diagnostic = directory / f"{label}-routes.json"
        ownership = {"fd": None, "interfaceCreated": False}
        record = None
        stage = "preparation"
        try:
            with ExitStack() as lifetime:
                try:
                    fd = open_tun(parent, lifetime, family, packet_information=candidate == "rust",
                                  diagnostic=diagnostic, ownership=ownership, trial_identity=trial_binding)
                    stage = "execution"
                    if only_routes:
                        record, lifecycle = {}, {}
                    else:
                        path = build_root / candidate / "driver"
                        record, lifecycle = trial(directory, label, path, fd, family, parent, candidate,
                                                  trial_binding, series=series, steps=steps, diagnostic=diagnostic_mode,
                                                  approved_image=approved_image,
                                                  comparison=comparison_factory() if comparison_factory else None)
                except IsolationError:
                    raise
                except (OSError, ValueError, subprocess.SubprocessError) as error:
                    failure_path = directory / f"{label}-lifecycle.json"
                    problem = {"trial": trial_binding, "stage": stage, **failure_context(error, stage)}
                    try:
                        problem["lifecycle"] = identity_file(failure_path) if failure_path.is_file() else None
                    except OSError as read_error:
                        problem.update(lifecycle=None, diagnosticProblem=type(read_error).__name__)
                    print(json.dumps(problem), file=sys.stderr, flush=True)
                    save(directory / f"{label}-status.json", problem)
                    exit_code = 2 if stage == "preparation" else 3
        finally:
            released_tun_snapshot(diagnostic)
        fd = ownership["fd"]
        if fd is not None:
            try:
                os.fstat(fd)
            except OSError as error:
                if error.errno != errno.EBADF:
                    raise
            else:
                raise ValueError("parent TUN FD is still open")
        isolated(parent)
        interfaces = sorted(name for _, name in socket.if_nameindex())
        after = len(os.listdir("/proc/self/fd"))
        children = [path for path in Path("/proc").iterdir() if path.name.isdecimal() and path.name != "1"]
        if after != before or children:
            raise ValueError("trial left descriptors or child processes open in the worker")
        cleanup = {"interfaces": interfaces, "tunFdClosed": fd is not None, "fdsBefore": before, "fdsAfter": after}
        outcome = "passed" if record is not None else "preparation_error" if stage == "preparation" else "failed"
        released.append({"trial": trial_binding, **cleanup, "tunFd": fd, "interfaceCreated": ownership["interfaceCreated"],
                         "childCount": len(children), "outcome": outcome,
                         "routes": identity_file(diagnostic) if diagnostic.is_file() else None,
                         "failure": identity_file(directory / f"{label}-status.json") if record is None else None})
        if record is not None:
            lifecycle_path = directory / f"{label}-lifecycle.json"
            save(lifecycle_path, {**lifecycle, "cleanup": cleanup})
            save(directory / f"{label}.json", {**record, "tunRemoved": True, "trial": trial_binding,
                                             "lifecycle": identity_file(lifecycle_path)})
            if comparison_factory is not None:
                released[-1]["comparisonResult"] = identity_file(directory / f"{label}.json")
            print(f"{label} passed; trial resources released", flush=True)
        if exit_code == 2:
            break
    isolated(parent)
    save(directory / "worker-cleanup.json", {"identity": identity, "exitCode": exit_code, "released": released})
    return exit_code


def checked(command, cwd, path, *, timeout, environment=None, wait_record=None):
    with path.open("xb") as log:
        log.write((json.dumps(command) + "\n").encode())
        log.flush()
        publisher = None
        if wait_record is not None:
            with suppress(OSError):
                publisher = load_script("build_observation", ROOT / "scripts/build_observation.py")
        started = time.monotonic_ns() if publisher is not None else None
        problem = None
        try:
            completed = subprocess.run(command, cwd=cwd, env=environment, stdout=log, stderr=subprocess.STDOUT,
                                       check=True, timeout=timeout)
        except BaseException as error:
            problem = error
            raise
        finally:
            if publisher is not None:
                finished = time.monotonic_ns()
                publisher.publish(wait_record, {
                    "startedNs": started, "finishedNs": finished, "timeoutSeconds": timeout,
                    "outcome": "exited" if problem is None else type(problem).__name__,
                    "timedOut": isinstance(problem, subprocess.TimeoutExpired),
                    "exitCode": (completed.returncode if problem is None else problem.returncode
                                 if isinstance(problem, subprocess.CalledProcessError) else None),
                })


def builds(output, workspace):
    prepare = load_script("prepare_hev", ROOT / "scripts/prepare-hev.py")
    checked([sys.executable, "-B", str(ROOT / "scripts/prepare-hev.py"), "--check"], ROOT,
            output / "upstream-check.log", timeout=30)
    pins = {}
    for relative, (name, revision) in prepare.COMPONENTS.items():
        pins[name] = {"commit": revision, "tree": prepare.git(prepare.HEV / relative, "rev-parse", "HEAD^{tree}"),
                      "license": identity_file(prepare.HEV / relative / "LICENSE")}
    environment = {key: value for key, value in os.environ.items()
                   if key not in {"MAKEFLAGS", "MAKEOVERRIDES", "CFLAGS", "CPPFLAGS", "LFLAGS", "CROSS_PREFIX"}}
    for command in ("cc", "make", "unshare"):
        checked([command, "--version"], ROOT, output / f"{command}-version.log", timeout=10)
    save(output / "hev-inputs.json", {"components": pins,
                                    "logs": {name: identity_file(output / name) for name in PROVENANCE_LOGS}})
    verify_upstream(output)
    for label in VARIANTS:
        source = workspace / label
        shutil.copytree(prepare.HEV, source, ignore=shutil.ignore_patterns(".git"))
        header = ROOT / "vpn/src/main/hev"
        if label == "adapted":
            for generated, original in (("hev-socks5-tunnel-atomic.c", "hev-socks5-tunnel.c"),
                                        ("hev-tunnel-linux-diagnostic.c", "hev-tunnel-linux.c")):
                shutil.copyfile(prepare.CACHE / generated, source / "src" / original)
            shutil.copyfile(header / "transport-diagnostics.h", source / "src/transport-diagnostics.h")
        make_log = output / f"{label}-make.log"
        link_log = output / f"{label}-link.log"
        checked(["make", "-j2", "V=1", "CC=cc", "PP=cc -E", "REV_ID=" + prepare.REVISION[:7], "static"],
                source, make_log, timeout=240, environment=environment)
        executable = output / f"{label}-driver"
        checked(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-pthread", "-I", str(source / "src"),
                 "-I", str(header), str(HERE / "hev-tun-driver.c"), *ELF_LIBS, "-o", str(executable)],
                source, link_log, timeout=30, environment=environment)
        save(output / f"{label}-build.json", {"binary": executable_identity(executable),
                                             "make": identity_file(make_log), "link": identity_file(link_log)})
        stage_driver(executable, source)


def verify_upstream(output):
    prepare = load_script("prepare_hev", ROOT / "scripts/prepare-hev.py")
    provenance = load(output / "hev-inputs.json")
    pins = provenance["components"]
    expected = {name: revision for name, revision in prepare.COMPONENTS.values()}
    if ({name: info["commit"] for name, info in pins.items()} != expected
            or {name: info["tree"] for name, info in pins.items()} != HEV_TREES
            or any(not re.fullmatch("[0-9a-f]{64}", info["license"]["sha256"]) for info in pins.values())):
        raise ValueError("upstream evidence differs from the HEV pins")
    logs = {name: identity_file(output / name) for name in PROVENANCE_LOGS}
    if provenance["logs"] != logs or any(row["size"] <= 0 for row in logs.values()):
        raise ValueError("upstream evidence differs from the tool and source logs")


def candidate_inputs(candidate):
    name = os.environ.get("ADPI_LAB_INPUTS")
    if not name or not Path(name).is_absolute():
        raise ValueError("ADPI_LAB_INPUTS must name a local absolute input manifest")
    manifest = Path(name)
    if manifest.stat().st_size > 16384:
        raise ValueError("candidate input manifest too large")
    entry = load(manifest)[candidate]
    required = {"checkout", "cache"}
    if candidate == "rust":
        required |= {"ipstack", "lock", "lockSha256"}
    if set(entry) != required or not all(isinstance(value, str) for value in entry.values()):
        raise ValueError("invalid candidate input fields")
    if any(not Path(entry[key]).is_absolute() for key in required - {"lockSha256"}):
        raise ValueError("candidate inputs must be local absolute paths")
    if not (Path(entry["checkout"]) / ".git").exists() or not Path(entry["cache"]).is_dir():
        raise ValueError("candidate checkout or dependency cache absent")
    if candidate == "rust" and (
            not (Path(entry["ipstack"]) / ".git").exists() or not Path(entry["lock"]).is_file()
            or not re.fullmatch("[0-9a-f]{64}", entry["lockSha256"])):
        raise ValueError("Rust requires the ipstack checkout and an approved Cargo.lock SHA-256")
    return entry


def build_candidate(output, workspace, candidate, *, observe_wait=False):
    entry = candidate_inputs(candidate)
    command = [sys.executable, "-B", str(HERE / "transport_upstream.py"), candidate,
               "--checkout", entry["checkout"], "--build-cache", entry["cache"],
               "--output", str(output / "candidate-build")]
    if candidate == "go":
        command.append("--go-stop-variant")
    if candidate == "rust":
        command.extend(["--ipstack-checkout", entry["ipstack"], "--lock", entry["lock"],
                        "--lock-sha256", entry["lockSha256"], "--lab-driver"])
    wait_record = output / "candidate-build-wait.json" if observe_wait else None
    checked(command, ROOT, output / "candidate-build.log", timeout=1200, wait_record=wait_record)
    binary = verify_candidate_build(output, candidate)
    directory = workspace / candidate
    directory.mkdir()
    expected = executable_identity(binary)
    stage_driver(binary, directory)
    if executable_identity(directory / "driver") != expected:
        raise ValueError("candidate binary changed during staging")


def stage_driver(binary, directory):
    driver = directory / "driver"
    shutil.copyfile(binary, driver)
    driver.chmod(0o700)


def executable_identity(path):
    if path.is_symlink() or not path.is_file() or (os.name == "posix" and not os.access(path, os.X_OK)):
        raise ValueError("missing executable candidate binary")
    facts = identity_file(path)
    with path.open("rb") as stream:
        header = stream.read(64)
        if len(header) != 64 or header[:7] != b"\x7fELF\x02\x01\x01":
            raise ValueError("candidate binary must be Linux x86-64 ELF")
        kind, machine, version, entry, offset, _, _, size, stride, count, *_ = struct.unpack_from(
            "<HHIQQQIHHHHHH", header, 16)
        if (kind not in (2, 3) or machine != 62 or version != 1 or size != 64 or not entry
                or offset < size or stride != 56 or not 1 <= count <= 128
                or offset + stride * count > facts["size"]):
            raise ValueError("invalid candidate ELF program header")
        stream.seek(offset)
        for _ in range(count):
            segment, flags, start, address, _, length, memory, _ = struct.unpack("<IIQQQQQQ", stream.read(stride))
            if (segment == 1 and flags & 1 and 0 < length <= memory and start + length <= facts["size"]
                    and address <= entry < address + length):
                return facts
    raise ValueError("candidate ELF has no file-backed executable entry point")


def executed_binary(pid, expected):
    actual = identity_file(Path(f"/proc/{pid}/exe"))
    if actual != expected:
        raise ValueError("executed candidate binary differs from staged binary")
    return actual


def verify_candidate_build(output, candidate, *, rust_ab=None, approved_status=None):
    upstream = load_script("transport_upstream", HERE / "transport_upstream.py")
    directory = output / "candidate-build"
    status_path = directory / "status.json"
    if rust_ab is not None and (candidate != "rust" or rust_ab not in upstream.RUST_AB
                                or output.is_symlink() or directory.is_symlink() or status_path.is_symlink()):
        raise ValueError("invalid Rust A/B build scope")
    raw_status = status_path.read_bytes()
    if rust_ab is not None and hashlib.sha256(raw_status).hexdigest() != approved_status:
        raise ValueError("Rust A/B primary build status digest differs")
    status = json.loads(raw_status, object_pairs_hook=upstream.unique_json_object)
    pins = load(HERE / "transport-upstream-pins.json")
    names = ("rust", "ipstack") if candidate == "rust" else ("go",)
    for name in names:
        source = load(directory / f"{name}-source.json")
        pin = pins[name]
        if rust_ab == "B" and name == "ipstack":
            pin = upstream.fixed_ipstack_pin(pin)
        if (source["commit"], source["tree"], source["inputs"]) != (pin["revision"], pin["tree"], pin["inputs"]):
            raise ValueError("candidate source evidence differs from its pins")
    binary = directory / ("tun2socks" if candidate == "go" else "tun2proxy-bin")
    facts = executable_identity(binary)
    if (status["candidate"] != candidate or status["outcome"] != "built" or status.get("problem") is not None
            or status["binary"] != binary.name or status["binarySha256"] != facts["sha256"]
            or status["binarySize"] != facts["size"] or facts["size"] <= 0):
        raise ValueError("candidate build evidence differs from its binary")
    if candidate == "rust" and status.get("labDriverSha256") != identity_file(HERE / "tun2proxy-fixture.rs")["sha256"]:
        raise ValueError("Rust fixture entry point differs from the tracked source")
    if rust_ab is not None:
        if (status.get("lockSha256"), facts["sha256"], facts["size"]) != upstream.RUST_AB[rust_ab]:
            raise ValueError("Rust A/B lock or ELF does not match the reviewed pair")
        manifest = directory / "effective-Cargo.toml"
        if rust_ab == "B":
            status_binding = status.get("effectiveManifest")
            if (not manifest.is_file() or manifest.is_symlink() or status_binding != identity_file(manifest)
                    or status_binding["sha256"] != upstream.RUST_AB_FIXED_MANIFEST_SHA):
                raise ValueError("Rust A/B effective manifest proof is missing or different")
    upstream.verify_build_records(directory, candidate, status, require_go_stop=candidate == "go", rust_ab=rust_ab)
    with (output / "candidate-build.log").open(encoding="utf-8") as log:
        command = json.loads(log.readline())
    if (not isinstance(command, list) or len(command) < 10 or not all(isinstance(part, str) for part in command)
            or Path(command[2]).name != "transport_upstream.py" or command[3] != candidate
            or "--build-cache" not in command or "--output" not in command
            or Path(command[command.index("--output") + 1]).name != directory.name):
        raise ValueError("missing or inconsistent candidate builder invocation")
    if candidate == "go" and command.count("--go-stop-variant") != 1:
        raise ValueError("Go builder invocation does not select the approved Stop variant")
    if candidate == "rust" and ("--lab-driver" not in command or "--lock-sha256" not in command
                                or command[command.index("--lock-sha256") + 1] != status["lockSha256"]):
        raise ValueError("Rust builder invocation differs from the approved Cargo.lock")
    if candidate == "rust" and command.count("--rust-ab-fixed") != int(rust_ab == "B"):
        raise ValueError("Rust builder invocation differs from the approved variant")
    if rust_ab is not None and identity_file(status_path)["sha256"] != approved_status:
        raise ValueError("Rust A/B build status changed during admission")
    return binary


def rust_b_approval(build_output, identity, profile):
    if (profile not in ("tun", "stability", "quic") or not isinstance(identity, dict)
            or not isinstance(identity.get("checkpointAttempt"), str)
            or not identity["checkpointAttempt"]):
        raise ValueError("Rust B requires an explicit research profile and distinct attempt")
    binary = verify_candidate_build(build_output, "rust", rust_ab="B", approved_status=RUST_B_STATUS)
    upstream = load_script("transport_upstream", HERE / "transport_upstream.py")
    _, digest, size = upstream.RUST_AB["B"]
    return binary, {"variant": "B", "buildStatusSha256": RUST_B_STATUS, "binary": {"sha256": digest, "size": size},
                    "identity": identity, "profile": profile}


def stage_rust_b(output, workspace, build_output, identity, profile):
    binary, approval = rust_b_approval(build_output, identity, profile)
    directory = workspace / "rust"
    directory.mkdir()
    stage_driver(binary, directory)
    if executable_identity(directory / "driver") != approval["binary"]:
        raise ValueError("Rust B image changed during staging")
    save(output / RUST_B_EVIDENCE, approval)
    return approval


def verify_rust_b_binding(output, approval):
    if load(output / RUST_B_EVIDENCE) != approval:
        raise ValueError("Rust B evidence differs in build, attempt or profile")
    return approval["binary"]


def verify_rust_ab_trials(output, identity, approval):
    if load(output / "diagnostic-binary.json") != approval:
        raise ValueError("Rust A/B result does not match the approved build")
    released = load(output / "worker-cleanup.json")["released"]
    payloads = [native.verify_payload(vector, vector) for vector in native.TCP_PAYLOADS]
    # The fixture records EOF only after reading an exact request. It sends its reply after that.
    for index, (candidate, family, label) in enumerate(trial_labels(("rust",))):
        result = load(output / f"{label}.json")
        life_path = output / f"{label}-lifecycle.json"
        life = load(life_path)
        trial = binding(identity, candidate, family, label)
        trace = [json.loads(row) for row in (output / f"{label}-trace.jsonl").read_text(encoding="utf-8").splitlines()]
        eofs = [row for row in trace if row.get("stage") == "tcp-read-and-eof" and row.get("tcpTerminal") == "eof"]
        cleanup = {key: released[index][key] for key in ("interfaces", "tunFdClosed", "fdsBefore", "fdsAfter")}
        if (len(trace) == 0 or trace[0].get("trial") != trial
                or result.get("trial") != trial or life.get("trial") != trial or result.get("diagnostic") != "tcp"
                or result.get("lifecycle") != identity_file(life_path) or result.get("tcp") != payloads
                or result.get("tunRemoved") is not True or life.get("binary") != approval["binary"]
                or life.get("executedBinary") != approval["binary"]
                or life.get("stop") != {"method": "pipe", "bytesWritten": 1}
                or life.get("exitCode") != 0 or life.get("forcedExit") is not False
                or life.get("externalFdRetained") is not True or life.get("cleanup") != cleanup
                or life.get("driverLog") != identity_file(output / f"{label}-driver.log")
                or [event.get("side") for event in eofs] != ["fixture", "client"]
                or [event.get("payload") for event in eofs] != payloads
                or not all(type(event.get("atNs")) is int for event in eofs)
                or eofs[0]["atNs"] >= eofs[1]["atNs"] or released[index]["outcome"] != "passed"):
            raise ValueError(f"{label}: Rust A/B bytes, EOF, image or lifecycle evidence differs")


def expected_results(*, series=False, steps=SERIES_STEPS):
    result = {}
    for family, (name, *_rest) in FAMILIES.items():
        result[f"{name}-tcp"] = [native.verify_payload(data, data) for data in native.TCP_PAYLOADS]
        for protocol, vectors in (("udp", udp_vectors(series, steps)), ("dns", DNS_VECTORS)):
            result[f"{name}-{protocol}"] = [native.verify_payload(data, data) for pair in vectors for data in pair]
    return result


def verify_hev_builds(output):
    verify_upstream(output)
    binaries = {}
    for label in VARIANTS:
        built = load(output / f"{label}-build.json")
        binary = output / f"{label}-driver"
        binaries[label] = executable_identity(binary)
        if (built["make"] != identity_file(output / f"{label}-make.log")
                or built["link"] != identity_file(output / f"{label}-link.log")
                or min(built["make"]["size"], built["link"]["size"]) <= 0
                or built["binary"] != binaries[label]):
            raise ValueError("HEV build evidence differs from logs")
    return binaries


def verify_trials(output, variants=VARIANTS, *, identity, series=False, steps=SERIES_STEPS, rust_b=None):
    if rust_b is not None:
        if variants != ("rust",) or not series:
            raise ValueError("unexpected Rust B trial scope")
        binaries = {"rust": verify_rust_b_binding(output, rust_b)}
    elif variants and set(variants) <= set(VARIANTS):
        binaries = verify_hev_builds(output)
    else:
        candidate, = variants
        binaries = {candidate: identity_file(verify_candidate_build(output, candidate))}
    expected = expected_results(series=series, steps=steps)
    if load(output / "direct.json") != expected_results():
        raise ValueError("direct control differs from fixed fixture vectors")
    if series:
        direct = load(output / "direct-series.json")
        if set(direct) != {item[0] for item in FAMILIES.values()}:
            raise ValueError("missing direct sustained TCP family")
        for name, value in direct.items():
            verify_mixed(value["upstream"], value["downstream"], value["mixed"], steps=steps)
            if steps == LONG_STEPS and (type(value["fixtureCpuNs"]) is not int or value["fixtureCpuNs"] < 0):
                raise ValueError("missing direct fixture CPU")
            if steps == LONG_STEPS:
                verify_restart(value["reconnect"]["fixtureRequests"], value["reconnect"]["client"])
            if value["datagrams"] != expected[f"{name}-udp"]:
                raise ValueError("direct mixed UDP payload or count differs")
    for candidate, family, label in trial_labels(variants):
        result = load(output / f"{label}.json")
        driver_log = output / f"{label}-driver.log"
        name = FAMILIES[family][0]
        life_path = output / f"{label}-lifecycle.json"
        life = load(life_path)
        trial_binding = binding(identity, candidate, family, label)
        stop = ({"method": "pidfd", "signal": "SIGINT", "result": 0} if candidate == "go"
                else {"method": "pipe", "bytesWritten": 1})
        cleanup = life["cleanup"]
        if (result.get("trial") != trial_binding or life.get("trial") != trial_binding
                or life.get("binary") != binaries[candidate]
                or (candidate == "go" or rust_b is not None)
                and life.get("executedBinary") != binaries[candidate]
                or rust_b is not None and life.get("forcedExit") is not False
                or result.get("lifecycle") != identity_file(life_path)
                or life.get("stop") != stop or life.get("exitCode") != 0
                or life.get("externalFdRetained") is not True or life.get("udpQueuesChecked") != 4
                or life.get("runningSample") != result.get("runningSample")
                or life.get("driverLog") != result.get("driverLog")
                or cleanup.get("interfaces") != ["lo"] or cleanup.get("tunFdClosed") is not True
                or type(cleanup.get("fdsBefore")) is not int or cleanup["fdsBefore"] < 1
                or cleanup.get("fdsAfter") != cleanup["fdsBefore"]):
            raise ValueError("missing or contradictory trial lifecycle evidence")
        if (result.get("exitCode") != 0 or result.get("tunRemoved") is not True
                or result.get("externalFdRetained") is not True
                or result.get("driverLog") != identity_file(driver_log)
                or any(result.get(key) != value for key, value in expected.items() if key.startswith(name + "-"))
                or type(result.get("wallNs")) is not int or result["wallNs"] <= 0):
            raise ValueError("trial differs in bytes, datagram count or resource ownership")
        if series:
            sustained = result["series"]
            verify_mixed(sustained["upstream"], sustained["downstream"], sustained["mixed"], steps=steps)
            if steps == LONG_STEPS:
                verify_restart(result["reconnect"]["fixtureRequests"], result["reconnect"]["client"])
                resources = life["longSamples"]
                if resources["idleBeforeStop"] != result["runningSample"]:
                    raise ValueError("idle resource sample does not match Stop boundary")
                middle = resources["middle"]
                cpu = resources["cpuNsThroughExit"]
                if (set(middle) != {"rssKiB", "threads", "fds"}
                        or any(type(value) is not int or value < 1 for value in middle.values())
                        or set(cpu) != {"fixture", "relayChildren"}
                        or any(type(value) is not int or value < 0 for value in cpu.values())):
                    raise ValueError("missing long-series resource observations")
            if (set(sustained["activeSample"]) != {"rssKiB", "threads", "fds"}
                    or any(type(value) is not int or value < 1 for value in sustained["activeSample"].values())):
                raise ValueError("missing comparable active sample")
        sample = result["runningSample"]
        if set(sample) != {"rssKiB", "threads", "fds"} or any(type(value) is not int or value < 1 for value in sample.values()):
            raise ValueError("invalid candidate resource sample")
        empty = result["zeroLengthUdpReply"]
        if candidate in VARIANTS:
            if (type(empty.get("forwarded")) is not bool
                    or empty.get("boundary") != native.verify_payload(PROBE_BOUNDARY, PROBE_BOUNDARY)
                    or any(result.get(key) != value for key, value in driver_facts(driver_log).items())):
                raise ValueError("missing or invalid HEV driver or zero-length evidence")
        elif empty is not None:
            raise ValueError("unexpected zero-length evidence")
        elif candidate == "rust" and b"stopObserved=1\n" not in driver_log.read_bytes().splitlines(keepends=True):
            raise ValueError("missing Rust cancellation acknowledgement")


def verify_direct_failure(output, identity, failure, *, series):
    seen_failure = False
    for profile in direct_profiles(series):
        keys = set()
        for family, *_ in FAMILIES.values():
            path = output / f"{profile}-{family}-status.json"
            if seen_failure:
                if os.path.lexists(path):
                    raise ValueError("direct control continued after failure")
                continue
            facts = load(path)
            failed = path.name == failure["status"]
            if (facts["identity"] != identity or facts["family"] != family or facts["stage"] != profile
                    or facts["component"] != "direct-control"
                    or facts["outcome"] != ("failed" if failed else "passed")):
                raise ValueError("contradictory direct control status")
            if failed:
                if (failure["record"] != identity_file(path) or not facts["problem"]
                        or not facts["operation"] or facts["operation"] == "persist-result"
                        or type(facts["elapsedNs"]) is not int or facts["elapsedNs"] < 0):
                    raise ValueError("missing or changed direct control failure")
                seen_failure = True
            elif profile == "direct":
                keys.update(f"{family}-{protocol}" for protocol in ("tcp", "udp", "dns"))
            else:
                keys.add(family)
        path = output / f"{profile}.json"
        if ((set(load(path)) != keys if keys else os.path.lexists(path))
                or os.path.lexists(output / f"{profile}.json.tmp")):
            raise ValueError("contradictory direct control results")
    if not seen_failure:
        raise ValueError("cleanup omits the direct control failure")


def verify_worker_cleanup(output, identity, variants, *, series=False, direct=True):
    facts = load(output / "worker-cleanup.json")
    rows = facts["released"]
    planned = trial_labels(variants)
    expected = [binding(identity, candidate, family, label) for candidate, family, label in planned]
    code = facts["exitCode"]
    if facts["identity"] != identity or type(code) is not int or code not in (0, 2, 3):
        raise ValueError("foreign or invalid namespace cleanup")
    if "directFailure" in facts:
        failure = facts["directFailure"]
        if (not direct or variants == ("route",) or code != 3 or rows != []
                or not direct_resources_released(failure["before"], failure["after"])):
            raise ValueError("direct control resource release is unconfirmed")
        verify_direct_failure(output, identity, failure, series=series)
    outcomes = [row["outcome"] for row in rows]
    if "directFailure" not in facts and (
            not rows or [row["trial"] for row in rows] != expected[:len(rows)]
            or any(outcome not in {"passed", "failed", "preparation_error"} for outcome in outcomes)
            or (code == 2 and (outcomes[-1] != "preparation_error" or outcomes.count("preparation_error") != 1))
            or (code != 2 and (len(rows) != len(planned) or "preparation_error" in outcomes
                              or ("failed" in outcomes) != (code == 3)))):
        raise ValueError("foreign, incomplete or contradictory namespace cleanup")
    for (_, _, label), row in zip(planned, rows):
        if (row["interfaces"] != ["lo"] or type(row["tunFdClosed"]) is not bool
                or (row["tunFd"] is not None and (type(row["tunFd"]) is not int or row["tunFd"] < 0))
                or row["tunFdClosed"] != (row["tunFd"] is not None)
                or type(row["interfaceCreated"]) is not bool
                or row["interfaceCreated"] and not row["tunFdClosed"]
                or row["outcome"] != "preparation_error" and not row["interfaceCreated"]
                or type(row["childCount"]) is not int or row["childCount"] != 0
                or type(row["fdsBefore"]) is not int or row["fdsBefore"] < 1
                or type(row["fdsAfter"]) is not int or row["fdsAfter"] != row["fdsBefore"]):
            raise ValueError("namespace still owns a trial resource")
        diagnostic = output / f"{label}-routes.json"
        if row["routes"] != (identity_file(diagnostic) if diagnostic.is_file() else None):
            raise ValueError("route diagnostics changed")
        if variants == ("route",) and row["outcome"] == "passed":
            trace = load(diagnostic)
            stages = trace["routeStages"]
            if (trace["trial"] != row["trial"] or [step["stage"] for step in stages] !=
                    ["before", "created", "addrgenmode", "address", "up", "route", "after-release"]
                    or any(len(step["commands"]) != (7 if step["stage"] in
                           {"before", "created", "after-release"} else 8) for step in stages)
                    or not all(command.get("exitCode") == 0 for step in stages for command in step["commands"])):
                raise ValueError("incomplete route-only diagnostic")
        if row["outcome"] == "passed":
            if row["failure"] is not None:
                raise ValueError("contradictory successful trial cleanup")
        else:
            failure = output / f"{label}-status.json"
            stage = "preparation" if row["outcome"] == "preparation_error" else "execution"
            facts = load(failure)
            if (row["failure"] != identity_file(failure) or facts["trial"] != row["trial"]
                    or facts["stage"] != stage):
                raise ValueError("contradictory failed trial cleanup")
            if "lifecycle" in facts:
                path = output / f"{label}-lifecycle.json"
                if facts["lifecycle"] != (identity_file(path) if path.is_file() else None):
                    raise ValueError("failure lifecycle evidence changed")
    if any(os.path.lexists(output / f"{label}{suffix}")
           for _, _, label in planned[len(rows):]
           for suffix in (".json", "-routes.json", "-status.json", "-lifecycle.json", "-driver.log")):
        raise ValueError("cleanup omits an attempted trial")
    return code


def verify_cleanup(output, identity, variants, *, verify_release=None, series=False, direct=True):
    if verify_release is None:
        verify_release = lambda: verify_worker_cleanup(output, identity, variants, series=series, direct=direct)
    receipt = load(output / "owner-cleanup.json")
    status = load(output / "status.json")
    if receipt["identity"] != identity or status["identity"] != identity or receipt["outcome"] != status["outcome"]:
        raise ValueError("owner cleanup belongs to another execution")
    if receipt["state"] == "not_started":
        if (status["outcome"] != "preparation_error" or receipt["workerExit"] is not None
                or receipt["workerRecord"] is not None or (output / "worker-cleanup.json").exists()):
            raise ValueError("contradictory not-started cleanup")
    elif receipt["state"] == "released":
        if (receipt["workerRecord"] != identity_file(output / "worker-cleanup.json")
                or type(receipt["workerExit"]) is not int or receipt["workerExit"] != verify_release()
                or status["outcome"] not in ("passed", "failed", "preparation_error")
                or receipt["workerExit"] in (2, 3) and status["outcome"] != (
                    "preparation_error" if receipt["workerExit"] == 2 else "failed")):
            raise ValueError("recorded release does not match the namespace outcome")
    else:
        raise ValueError("cleanup is unconfirmed")


def run(output, identity, candidate, *, series=False, steps=SERIES_STEPS,
        only_routes=False, diagnostic_mode=None, go_stop_executable=None, rust_diagnostic_build=None,
        rust_ab_build=None, rust_b_build=None):
    if rust_b_build is not None and (
            candidate != "rust" or not series or steps not in (SERIES_STEPS, LONG_STEPS)
            or any((only_routes, diagnostic_mode, go_stop_executable, rust_diagnostic_build, rust_ab_build))):
        raise ValueError("Rust B requires the standard short or long research workload")
    variants = ("route",) if only_routes else VARIANTS if candidate == "hev" else (candidate,)

    approval = None
    profile = "stability" if steps == LONG_STEPS else "tun"
    if rust_ab_build is not None and (candidate != "rust" or diagnostic_mode != "tcp" or only_routes or series
                                     or rust_diagnostic_build is not None or not identity.get("checkpointAttempt")):
        raise ValueError("Rust A/B requires standalone TCP and a distinct attempt identity")

    def prepare(workspace):
        nonlocal approval
        if not only_routes:
            if candidate == "hev":
                builds(output, workspace)
            elif rust_b_build is not None:
                approval = stage_rust_b(output, workspace, rust_b_build, identity, profile)
            elif rust_ab_build is not None:
                variant, build_output, status_sha = rust_ab_build
                binary = verify_candidate_build(Path(build_output), "rust", rust_ab=variant, approved_status=status_sha)
                directory = workspace / candidate
                directory.mkdir()
                stage_driver(binary, directory)
                image = executable_identity(directory / "driver")
                upstream = load_script("transport_upstream", HERE / "transport_upstream.py")
                if (image["sha256"], image["size"]) != upstream.RUST_AB[variant][1:]:
                    raise ValueError("Rust A/B image changed during staging")
                approval = {"variant": variant, "buildStatusSha256": status_sha, "binary": image, "identity": identity}
                save(output / "diagnostic-binary.json", approval)
            elif rust_diagnostic_build is not None:
                build_output, approved_sha = rust_diagnostic_build
                binary = verify_candidate_build(Path(build_output), "rust")
                expected = executable_identity(binary)
                if expected["sha256"] != approved_sha:
                    raise ValueError("unexpected Rust diagnostic binary digest")
                directory = workspace / candidate
                directory.mkdir()
                stage_driver(binary, directory)
                if executable_identity(directory / "driver") != expected:
                    raise ValueError("Rust diagnostic binary changed during staging")
                save(output / "diagnostic-binary.json", {
                    "variant": "rust-reused-build", "binary": expected,
                    "buildStatus": identity_file(binary.parent / "status.json"),
                })
            elif go_stop_executable is None:
                build_candidate(output, workspace, candidate)
            else:
                path, approved_sha = go_stop_executable
                path = Path(path)
                expected = executable_identity(path)
                if expected["sha256"] != approved_sha:
                    raise ValueError("unexpected Go Stop diagnostic binary digest")
                directory = workspace / candidate
                directory.mkdir()
                stage_driver(path, directory)
                if executable_identity(directory / "driver") != expected:
                    raise ValueError("Go Stop diagnostic binary changed during staging")
                save(output / "diagnostic-binary.json", {
                    "variant": "go-stop-stages", "binary": expected,
                    "patch": identity_file(HERE / "review-controls/go-stop-stages.patch"),
                })
        return [sys.executable, "-B", __file__, "--worker", str(output), "--parent-net", ns_identity(),
                "--build-root", str(workspace), "--candidate", candidate, "--identity", json.dumps(identity),
                *(["--series"] if series and not diagnostic_mode else []), *(["--long"] if steps == LONG_STEPS else []),
                *(["--route-only"] if only_routes else []),
                *(["--diagnostic", diagnostic_mode] if diagnostic_mode else []),
                *(["--rust-ab-image", json.dumps(approval["binary"])] if approval else [])]

    return run_owned(output, identity, prepare, lambda: verify_worker_cleanup(
        output, identity, variants, series=series, direct=not (only_routes or diagnostic_mode)),
                     lambda: verify_rust_ab_trials(output, identity, approval) if rust_ab_build else
                     None if only_routes or diagnostic_mode else verify_trials(output, variants, identity=identity,
                                                                    series=series, steps=steps, rust_b=approval),
                     timeout=worker_budget(variants, steps))


def save_owner_cleanup(output, identity, cleanup, outcome, worker_exit):
    fields = Path("/proc/self/stat").read_text(encoding="ascii").rsplit(")", 1)[1].split()
    receipt = {"identity": identity, "pid": os.getpid(), "startTick": int(fields[19]),
               "boot": Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip(),
               "state": cleanup, "outcome": outcome, "workerExit": worker_exit,
               "workerRecord": identity_file(output / "worker-cleanup.json") if cleanup == "released" else None}
    temporary = output / ".owner-cleanup.json.tmp"
    save(temporary, receipt)
    temporary.replace(output / "owner-cleanup.json")


def run_owned(output, identity, prepare, verify_release, verify_result, *, timeout, preserve_failure=None):
    output.mkdir()
    outcome = "preparation_error"
    problem = None
    worker_timeout = False
    interrupted = None
    cleanup_problem = None
    stage = "preparation"
    cleanup, worker_exit = "not_started", None
    try:
        if platform.system() != "Linux" or platform.machine() != "x86_64" or os.geteuid() == 0:
            raise ValueError("ordinary Linux amd64 parent required")
        with tempfile.TemporaryDirectory(prefix="hev-work-", dir=output) as temporary:
            workspace = Path(temporary)
            with preserve_failure(workspace) if preserve_failure else nullcontext():
                command = ["unshare", "--user", "--map-root-user", "--net", "--pid", "--fork", "--kill-child",
                           "--mount-proc", "--", *prepare(workspace)]
                with (output / "isolated-worker.log").open("xb") as log:
                    cleanup = None
                    stage = "launch"
                    try:
                        namespace = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT)
                    except OSError:
                        cleanup = "not_started"
                        raise
                    # This owner supplies both deadlines. Popen.__exit__ would wait again without one.
                    outcome, stage = "failed", "worker"
                    try:
                        worker_exit = namespace.wait(timeout=timeout)
                    except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
                        worker_timeout = isinstance(error, subprocess.TimeoutExpired)
                        problem = "WorkerTimeout" if worker_timeout else "KeyboardInterrupt"
                        try:
                            namespace.kill()
                        except (OSError, KeyboardInterrupt) as cleanup_error:
                            cleanup_problem = f"emergency termination failed: {type(cleanup_error).__name__}"
                        try:
                            namespace.wait(timeout=TIMEOUT)
                        except (OSError, subprocess.SubprocessError, KeyboardInterrupt) as cleanup_error:
                            if cleanup_problem is None:
                                cleanup_problem = f"emergency wait failed: {type(cleanup_error).__name__}"
                        raise
                if worker_exit == 3:
                    problem = "isolated scenario failed"
                elif worker_exit != 0:
                    outcome = "preparation_error"
                    stage = "worker_setup" if worker_exit == 2 else "namespace"
                    problem = "isolated worker launch or setup failed"
                if worker_exit in (0, 2, 3):
                    try:
                        if not (output / "worker-cleanup.json").is_file():
                            raise ValueError("namespace release is unconfirmed")
                        if verify_release() != worker_exit:
                            raise ValueError("namespace exit and cleanup proof disagree")
                    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError,
                            subprocess.SubprocessError) as error:
                        cleanup_problem = str(error) if type(error) is ValueError else type(error).__name__
                    else:
                        cleanup = "released"
                if problem is not None:
                    raise ValueError(problem)
                stage = "verification"
                if cleanup != "released":
                    raise ValueError("namespace release is unconfirmed")
                verify_result()
        outcome = "passed"
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        if isinstance(error, subprocess.TimeoutExpired):
            cleanup = None
        if problem is None:
            problem = str(error) if type(error) is ValueError else type(error).__name__
    except KeyboardInterrupt as error:
        interrupted = error
        outcome, problem = "failed", problem or "KeyboardInterrupt"
        cleanup = None
    status = {"identity": identity, "outcome": outcome, "problem": problem}
    if outcome != "passed":
        status["stage"] = stage
        if worker_exit is not None:
            status["workerExit"] = worker_exit
        if cleanup_problem is not None:
            status["cleanupProblem"] = cleanup_problem
    if worker_timeout:
        status["workerTimeoutSeconds"] = timeout
    save(output / "status.json", status)
    if interrupted is not None:
        raise interrupted
    if cleanup is not None and platform.system() == "Linux" and "checkpointAttempt" in identity:
        # Write only after the isolated worker is reaped and the temporary workspace has closed.
        save_owner_cleanup(output, identity, cleanup, outcome, worker_exit)
    return 0 if outcome == "passed" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--output", type=Path)
    modes.add_argument("--worker", type=Path)
    modes.add_argument("--verify", type=Path)
    modes.add_argument("--verify-cleanup", type=Path)
    modes.add_argument("--verify-rust-ab", type=Path, help="replay standalone Rust TCP A/B evidence offline")
    modes.add_argument("--check-rust-ab-build", action="store_true", help="verify a retained A/B build offline")
    modes.add_argument("--check-inputs", action="store_true")
    parser.add_argument("--identity", type=json.loads)
    parser.add_argument("--parent-net")
    parser.add_argument("--series", action="store_true")
    parser.add_argument("--long", action="store_true", help="256 exchanges with one directed response pause")
    parser.add_argument("--build-root", type=Path)
    parser.add_argument("--candidate", choices=CANDIDATES, default="hev")
    parser.add_argument("--route-only", action="store_true", help="diagnose TUN preparation without traffic")
    parser.add_argument("--diagnostic", choices=("startup", "tcp", "tcp-deferred-eof", "tcp-server-first-eof",
                                                 "udp", "dns", "mixed"))
    parser.add_argument("--go-stop-executable", nargs=2, metavar=("ELF", "SHA256"),
                        help="explicitly distinct, instrumented Go diagnostic binary")
    parser.add_argument("--rust-diagnostic-build", nargs=2, metavar=("BUILD_RUN", "ELF_SHA256"),
                        help="reuse the verified Rust build from another standalone diagnostic")
    parser.add_argument("--rust-ab-build", nargs=3, metavar=("A_OR_B", "BUILD_RUN", "STATUS_SHA256"),
                        help="standalone TCP research with the separately reviewed A/B pair")
    parser.add_argument("--rust-b-build", type=Path, help="retained approved B build for separate research")
    parser.add_argument("--rust-ab-image", type=json.loads, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.rust_b_build and not (
            (args.output or args.verify) and args.candidate == "rust" and args.series
            and not any((args.diagnostic, args.route_only, args.rust_ab_build, args.rust_diagnostic_build))):
        parser.error("--rust-b-build requires the Rust short or long research workload")
    if args.rust_ab_build and not (
            args.candidate == "rust" and not args.rust_diagnostic_build and not args.series and not args.long
            and not args.route_only and (args.check_rust_ab_build and not args.diagnostic or
                (args.output or args.verify_rust_ab) and args.diagnostic == "tcp"
                and isinstance(args.identity, dict) and args.identity.get("checkpointAttempt"))):
        parser.error("--rust-ab-build requires an offline build check or standalone Rust TCP with attempt identity")
    if (args.check_rust_ab_build or args.verify_rust_ab) and not args.rust_ab_build:
        parser.error("Rust A/B verification requires approved build inputs")
    if args.rust_ab_image is not None and not (
            args.worker and args.candidate == "rust" and not args.route_only
            and (args.diagnostic == "tcp" or args.series and not args.diagnostic)):
        parser.error("--rust-ab-image is an internal Rust research worker argument")
    if args.rust_diagnostic_build and not (
            args.output and args.candidate == "rust"
            and args.diagnostic in {"tcp", "tcp-deferred-eof", "tcp-server-first-eof"}):
        parser.error("--rust-diagnostic-build requires standalone Rust TCP --output")
    if args.go_stop_executable and not (args.output and args.candidate == "go" and args.diagnostic):
        parser.error("--go-stop-executable requires standalone Go --output and --diagnostic")
    if args.diagnostic:
        if args.diagnostic in {"tcp-deferred-eof", "tcp-server-first-eof"} and args.candidate != "rust":
            parser.error("ordered TCP EOF modes are separate Rust diagnostics")
        if args.candidate not in {"go", "rust"} or args.route_only or args.series or args.long or args.verify or args.check_inputs:
            parser.error("diagnostic requires a standalone upstream candidate run")
        args.series = args.diagnostic == "mixed"
    if args.route_only and (args.series or args.verify or args.check_inputs or args.candidate != "hev"):
        parser.error("--route-only is a preparation diagnostic")
    if args.long and not args.series:
        parser.error("--long requires --series")
    steps = LONG_STEPS if args.long else SERIES_STEPS
    variants = ("route",) if args.route_only else VARIANTS if args.candidate == "hev" else (args.candidate,)
    if args.check_rust_ab_build or args.verify_rust_ab:
        variant, build_output, status_sha = args.rust_ab_build
        try:
            binary = verify_candidate_build(Path(build_output), "rust", rust_ab=variant, approved_status=status_sha)
            image = executable_identity(binary)
            if args.verify_rust_ab:
                evidence = args.verify_rust_ab
                verify_cleanup(evidence, args.identity, ("rust",), direct=False)
                if load(evidence / "status.json") != {"identity": args.identity, "outcome": "passed", "problem": None}:
                    raise ValueError("Rust A/B trial did not produce an accepted result")
                verify_rust_ab_trials(evidence, args.identity, {
                    "variant": variant, "buildStatusSha256": status_sha, "binary": image, "identity": args.identity})
            print(json.dumps({"variant": variant, "binary": image, "buildStatusSha256": status_sha}))
        except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
            reason = str(error) if type(error) is ValueError else type(error).__name__
            print(f"Rust A/B evidence rejected: {reason}", file=sys.stderr)
            return 1
        return 0
    if args.check_inputs:
        if args.candidate == "hev":
            parser.error("--check-inputs expects the go or rust candidate")
        try:
            candidate_inputs(args.candidate)
        except (OSError, ValueError, KeyError, TypeError):
            return 1
        print("candidate input locations available")
        return 0
    if args.worker:
        if not isinstance(args.identity, dict):
            parser.error("worker requires runner identity")
        try:
            return worker(args.worker, args.parent_net, args.build_root, variants, args.identity,
                          series=args.series, steps=steps, only_routes=args.route_only,
                          diagnostic_mode=args.diagnostic, approved_image=args.rust_ab_image)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            print(f"HEV fixture error: {type(error).__name__}: {error}", file=sys.stderr)
            return 3
    if not isinstance(args.identity, dict):
        parser.error("expected runner identity")
    if args.verify_cleanup:
        try:
            verify_cleanup(args.verify_cleanup, args.identity, variants, series=args.series,
                           direct=not (args.route_only or args.diagnostic))
        except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
            print(f"candidate cleanup rejected: {type(error).__name__}", file=sys.stderr)
            return 1
        return 0
    if args.verify:
        try:
            if load(args.verify / "status.json") != {"identity": args.identity, "outcome": "passed", "problem": None}:
                raise ValueError("the functional result does not match the requested run")
            approval = None
            if args.rust_b_build:
                _, approval = rust_b_approval(args.rust_b_build, args.identity,
                                              "stability" if args.long else "tun")
                verify_cleanup(args.verify, args.identity, variants, series=args.series)
            verify_trials(args.verify, variants, identity=args.identity, series=args.series, steps=steps,
                          rust_b=approval)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as error:
            reason = str(error) if type(error) is ValueError else type(error).__name__
            print(f"candidate evidence rejected: {reason}", file=sys.stderr)
            return 1
        return 0
    return run(args.output.resolve(), args.identity, args.candidate, series=args.series, steps=steps,
               only_routes=args.route_only, diagnostic_mode=args.diagnostic,
               go_stop_executable=args.go_stop_executable, rust_diagnostic_build=args.rust_diagnostic_build,
               rust_ab_build=args.rust_ab_build, rust_b_build=args.rust_b_build)


if __name__ == "__main__":
    sys.exit(main())
