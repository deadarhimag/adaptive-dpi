"""Compare synthetic loopback UDP with one extra local framing hop."""
import argparse
from contextlib import ExitStack
from copy import deepcopy
import json
import os
from pathlib import Path
import platform
import socket
import struct
import threading
import time

import hev_tun as hev


FAMILIES = {"IPv4": socket.AF_INET, "IPv6": socket.AF_INET6}
COUNTS = (2, 8)
ROUNDS = 2
ROW_CONTROLS = ("same-size", "drop", "duplicate", "reorder", "release", "extra")
CONTROL_NAMES = frozenset((*ROW_CONTROLS, "truncated-frame", "extra-empty-datagram"))


def planned():
    for family in FAMILIES:
        for count in COUNTS:
            for index in range(ROUNDS):
                arms = ("udp", "framed") if index == 0 else ("framed", "udp")
                yield from ((family, count, index + 1, arm) for arm in arms)


def vectors(index):
    # Keep the existing vector sizes and assign distinct byte patterns per association.
    return ([[bytes((value + index) & 255 for value in payload) for payload in pair]
             for pair in hev.native.udp_vectors()] + list(hev.DNS_VECTORS))


def frame_header(family, port):
    host = "::1" if family == socket.AF_INET6 else "127.0.0.1"
    endpoint = bytes((4 if family == socket.AF_INET6 else 1,)) + socket.inet_pton(family, host)
    return bytes((len(endpoint) + 5,)) + endpoint + struct.pack("!H", port)


def decode_frame(stream, header):
    size, = struct.unpack("!H", hev.exact(stream, 2))
    if size > max(hev.native.UDP_SIZES) or hev.exact(stream, len(header)) != header:
        raise ValueError("unexpected loopback frame size or endpoint")
    return hev.exact(stream, size)


def send_frame(source, sink, header, payload):
    source.sendall(struct.pack("!H", len(payload)) + header + payload)
    return decode_frame(sink, header)


def sample():
    linux = platform.system() == "Linux"
    resources = hev.native.process_snapshot(os.getpid()) if linux else None
    return {"cpuNs": time.process_time_ns(), "pythonThreads": threading.active_count(), "process": resources}


def window(family_name, count, round_number, arm):
    family = FAMILIES[family_name]
    before = sample()
    managed = []
    with ExitStack() as lifetime:
        paths = []
        for index in range(count):
            udp = lifetime.enter_context(hev.native.pair(family, "udp"))
            framed = lifetime.enter_context(hev.native.pair(family, "tcp")) if arm == "framed" else ()
            managed.extend((*udp, *framed))
            paths.append((udp, framed, vectors(index)))
        active = sample()
        started = time.monotonic_ns()
        operations = []
        for step in range(len(vectors(0))):
            for association, ((bridge, fixture), framed, payloads) in enumerate(paths):
                request, response = payloads[step]
                header = frame_header(family, fixture.getsockname()[1])
                begin = time.monotonic_ns()
                sent = send_frame(*framed, header, request) if framed else request
                if bridge.send(sent) != len(request):
                    raise ValueError("incomplete UDP request submission")
                observed_request = hev.native.receive_datagram(fixture, request)
                if fixture.send(response) != len(response):
                    raise ValueError("incomplete UDP response submission")
                received = bridge.recv(65535)
                if framed:
                    received = send_frame(*framed[::-1], header, received)
                operations.append({"association": association, "step": step,
                                   "request": observed_request,
                                   "response": hev.native.verify_payload(received, response),
                                   "rttNs": time.monotonic_ns() - begin})
        wall = time.monotonic_ns() - started
        exchange_cpu = time.process_time_ns() - active["cpuNs"]
        hev.native.require_udp_quiet(*(endpoint for udp, _, _ in paths for endpoint in udp))
        for _, framed, _ in paths:
            if framed:
                for endpoint in framed:
                    endpoint.shutdown(socket.SHUT_WR)
                if any(endpoint.recv(1) != b"" for endpoint in framed):
                    raise ValueError("unexpected bytes after framed datagram sequence")
    after = sample()
    return {"family": family_name, "associations": count, "round": round_number, "arm": arm,
            "wallNs": wall, "exchangeCpuNs": exchange_cpu, "operations": operations,
            "socketEndpoints": len(managed), "closedEndpoints": sum(peer.fileno() == -1 for peer in managed),
            "quiet": True, "before": before, "active": active, "after": after}


def verify(rows, *, require_process):
    if len(rows) != len(list(planned())):
        raise ValueError("incomplete matched UDP comparison")
    for row, (family, count, index, arm) in zip(rows, planned(), strict=True):
        if (row["family"], row["associations"], row["round"], row["arm"]) != (family, count, index, arm):
            raise ValueError("UDP comparison boundary or order changed")
        expected = []
        for step in range(len(vectors(0))):
            for association in range(count):
                request, response = vectors(association)[step]
                expected.append({"association": association, "step": step,
                                 "request": hev.native.verify_payload(request, request),
                                 "response": hev.native.verify_payload(response, response)})
        operations = [{key: value for key, value in operation.items() if key != "rttNs"}
                      for operation in row["operations"]]
        wall = row["wallNs"]
        if (operations != expected or type(wall) is not int or wall <= 0
                or type(row["exchangeCpuNs"]) is not int or row["exchangeCpuNs"] < 0
                or any(type(operation.get("rttNs")) is not int or not 0 < operation["rttNs"] <= wall
                       for operation in row["operations"])
                or sum(operation["rttNs"] for operation in row["operations"]) > wall):
            raise ValueError("UDP bytes, boundaries, or timing evidence changed")
        endpoints = count * (4 if arm == "framed" else 2)
        if (row["socketEndpoints"] != endpoints or row["closedEndpoints"] != endpoints
                or row["quiet"] is not True or row["before"]["pythonThreads"] != row["after"]["pythonThreads"]):
            raise ValueError("UDP release or quiet boundary not confirmed")
        phases = [row[phase] for phase in ("before", "active", "after")]
        cpu = [phase.get("cpuNs") for phase in phases]
        # The exchange counter starts at the active sample and ends before the after sample.
        if (any(type(value) is not int or value < 0 for value in cpu)
                or not cpu[0] <= cpu[1] <= cpu[2]
                or row["exchangeCpuNs"] > cpu[2] - cpu[1]):
            raise ValueError("contradictory process CPU evidence")

        before, active, after = (phase.get("process") for phase in phases)
        resources = (before, active, after)
        if require_process or any(value is not None for value in resources):
            if (any(not isinstance(value, dict) for value in resources)
                    or any(type(value.get(key)) is not int or value[key] < 1
                           for value in resources for key in ("rssKiB", "threads", "fds"))
                    or any(before[key] != after[key] for key in ("fds", "threads"))):
                raise ValueError("incomplete or contradictory process resource evidence")


def verify_report(report):
    schema = report.get("schema")
    if type(schema) is not int or schema not in (1, 2) or report.get("boundary") != (
            "loopback-udp-with-optional-framing-hop"):
        raise ValueError("unexpected UDP report scope")
    system = report.get("platform")
    if schema == 2 and (not isinstance(system, str) or not system.strip()):
        raise ValueError("missing UDP measurement platform")
    results = report.get("negativeControls")
    if (not isinstance(results, dict) or results.keys() != CONTROL_NAMES
            or any(not isinstance(value, str) or not value.strip() for value in results.values())):
        raise ValueError("incomplete UDP negative controls")
    # Legacy reports have no declared platform. Resource-free legacy evidence is ambiguous.
    verify(report["windows"], require_process=schema == 1 or system == "Linux")


def controls(rows, *, require_process):
    def mutate(name):
        altered = deepcopy(rows)
        row = altered[0]
        if name == "same-size":
            row["operations"][0]["response"]["sha256"] = "0" * 64
        elif name == "drop":
            row["operations"].pop()
        elif name == "duplicate":
            row["operations"].append(row["operations"][0])
        elif name == "reorder":
            row["operations"][0], row["operations"][1] = row["operations"][1], row["operations"][0]
        elif name == "release":
            row["closedEndpoints"] -= 1
        else:
            row["quiet"] = False
        verify(altered, require_process=require_process)

    results = {}
    for name in ROW_CONTROLS:
        try:
            mutate(name)
        except ValueError as error:
            results[name] = str(error)
        else:
            raise ValueError("UDP verification accepted " + name)
    with hev.native.pair(socket.AF_INET, "tcp") as (writer, reader):
        header = frame_header(socket.AF_INET, 12345)
        writer.sendall(b"\x00\x03" + header + b"ab")
        writer.shutdown(socket.SHUT_WR)
        try:
            decode_frame(reader, header)
        except ValueError as error:
            results["truncated-frame"] = str(error)
        else:
            raise ValueError("truncated UDP frame was accepted")
    with hev.native.pair(socket.AF_INET, "udp") as (writer, reader):
        writer.send(b"")
        try:
            hev.native.require_udp_quiet(reader)
        except ValueError as error:
            results["extra-empty-datagram"] = str(error)
        else:
            raise ValueError("extra empty datagram was accepted")
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path)
    mode.add_argument("--verify", type=Path)
    args = parser.parse_args()
    if args.verify:
        verify_report(hev.load(args.verify))
        return
    rows = [window(*settings) for settings in planned()]
    system = platform.system()
    report = {"schema": 2, "platform": system, "boundary": "loopback-udp-with-optional-framing-hop",
              "windows": rows, "negativeControls": controls(rows, require_process=system == "Linux")}
    verify_report(report)
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
