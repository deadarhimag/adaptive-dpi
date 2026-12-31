"""Direct loopback and native inherited-FD controls, with no external destinations."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import select
import socket
import subprocess
import sys
import tempfile
from threading import Barrier
import time


HERE = Path(__file__).resolve().parent
TIMEOUT_SECONDS = 5
TCP_PAYLOADS = (bytes(range(256)) * 510 + b"client-tail", bytes(range(255, -1, -1)) * 380 + b"server-tail")
UDP_SIZES = (3, 3, 0, 1200)
UDP_QUIET_SECONDS = 0.1


@contextmanager
def pair(family, protocol):
    host = "::1" if family == socket.AF_INET6 else "127.0.0.1"
    datagram = protocol == "udp"
    kind = socket.SOCK_DGRAM if datagram else socket.SOCK_STREAM
    with socket.socket(family, kind) as left, socket.socket(family, kind) as right:
        for endpoint in (left, right):
            endpoint.settimeout(TIMEOUT_SECONDS)
            endpoint.bind((host, 0))
        if datagram:
            left.connect(right.getsockname())
            right.connect(left.getsockname())
            yield left, right
        else:
            right.listen(1)
            left.connect(right.getsockname())
            peer, _ = right.accept()
            with peer:
                peer.settimeout(TIMEOUT_SECONDS)
                yield left, peer


class PayloadMismatch(ValueError):
    def __init__(self, actual, expected, message="fixture payload mismatch", **details):
        super().__init__(message)
        self.evidence = {
            "actual": {"bytes": len(actual), "sha256": sha256(actual).hexdigest()},
            "expected": {"bytes": len(expected), "sha256": sha256(expected).hexdigest()},
            **details,
        }


def verify_payload(actual, expected):
    if actual != expected:
        raise PayloadMismatch(actual, expected)
    return {"bytes": len(actual), "sha256": sha256(actual).hexdigest()}


def drain_stream(peer, expected, *, require_eof=True):
    received = bytearray()
    try:
        while len(received) < len(expected):
            chunk = peer.recv(min(32768, len(expected) - len(received)))
            if not chunk:
                break
            received.extend(chunk)
        if received != expected:
            raise PayloadMismatch(received, expected,
                                  tcpTerminal="earlyEOF" if len(received) < len(expected) else "mismatch")
        extra = peer.recv(1) if require_eof else b""
    except TimeoutError as error:
        # Keep the byte count without treating a timeout as an observed EOF.
        error.evidence = PayloadMismatch(received, expected,
                                         tcpTerminal="unconfirmed",
                                         waitingFor="payload" if len(received) < len(expected) else "eof").evidence
        raise
    if extra:
        raise PayloadMismatch(received + extra, expected, "expected EOF after the exact fixture bytes",
                              tcpTerminal="extraData")
    return verify_payload(received, expected)


def write_then_close(peer, payload):
    peer.sendall(payload)
    peer.shutdown(socket.SHUT_WR)


def tcp_exchange(client, server, *, vectors=TCP_PAYLOADS):
    results = []
    with ThreadPoolExecutor(max_workers=1) as writer:
        for (source, sink), payload in zip(((client, server), (server, client)), vectors, strict=True):
            written = writer.submit(write_then_close, source, payload)
            results.append(drain_stream(sink, payload))
            written.result(timeout=TIMEOUT_SECONDS)
    return results


def receive_datagram(sink, expected):
    try:
        received = sink.recv(65535)
    except TimeoutError as error:
        missing = ValueError("expected UDP datagram did not arrive")
        missing.evidence = {"expected": verify_payload(expected, expected),
                            "observed": {"status": "no-datagram-before-deadline"}}
        raise missing from error
    return verify_payload(received, expected)


def require_udp_quiet(*peers):
    # A readable UDP socket includes zero-length datagrams. No EOF applies here.
    # All fixture senders have finished and the relay, if used, has exited.
    if select.select(peers, (), (), UDP_QUIET_SECONDS)[0]:
        raise ValueError("unexpected UDP datagram after the fixture sequence")


def udp_vectors():
    return [tuple(bytes((tag + offset) & 255 for offset in range(size)) for tag in (index, index + 17))
            for index, size in enumerate(UDP_SIZES)]


def udp_exchange(client, server, *, vectors=None):
    if vectors is None:
        vectors = udp_vectors()
    results = []
    directions = ((client, server), (server, client))
    for payloads in vectors:
        for (source, sink), payload in zip(directions, payloads, strict=True):
            size = len(payload)
            if source.send(payload) != size:
                raise ValueError("fixture datagram was partially submitted")
            results.append(receive_datagram(sink, payload))
    return results


def udp_associations(family, count, binary=None):
    """Match distinct association payloads while all bounded pairs are live."""
    if not 2 <= count <= 8:
        raise ValueError("UDP association batch requires 2 to 8 peers")
    with ExitStack() as lifetime:
        associations = []
        children = []
        for _ in range(count):
            if binary is None:
                associations.append(lifetime.enter_context(pair(family, "udp")))
            else:
                left, right, child = lifetime.enter_context(relay_process(binary, family, "udp", 4))
                associations.append((left, right))
                children.append(child)
        results = [{"association": index, "payloads": []} for index in range(count)]
        for round_id in range(2):
            for direction in (0, 1):
                payloads = [bytes((index, direction, round_id)) * 16 for index in range(count)]
                for index, peers in enumerate(associations):
                    if peers[direction].send(payloads[index]) != len(payloads[index]):
                        raise ValueError("partial UDP datagram")
                for index in reversed(range(count)):
                    observed = receive_datagram(associations[index][1 - direction], payloads[index])
                    results[index]["payloads"].append(observed)
        for child in children:
            if child.wait(timeout=TIMEOUT_SECONDS) != 0:
                raise ValueError("UDP association relay failed to finish")
        require_udp_quiet(*(peer for association in associations for peer in association))
        return results


@contextmanager
def relay_process(binary, family, protocol, count=1, *, stderr=None):
    with pair(family, protocol) as (client, front), pair(family, protocol) as (server, back):
        # The worker sees blocking sockets, while the fixture peers have deadlines.
        front.setblocking(True)
        back.setblocking(True)
        descriptors = (front.fileno(), back.fileno())
        command = [str(binary), protocol, *map(str, descriptors)]
        if protocol == "udp":
            command.append(str(count))
        with subprocess.Popen(command, pass_fds=descriptors, stdin=subprocess.DEVNULL, stderr=stderr) as process:
            front.close()
            back.close()
            try:
                yield client, server, process
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=TIMEOUT_SECONDS)


def cases(binary=None, *, families=(socket.AF_INET, socket.AF_INET6)):
    results = {}
    for family in families:
        name = "IPv6" if family == socket.AF_INET6 else "IPv4"
        for protocol, exercise in (("tcp", tcp_exchange), ("udp", udp_exchange)):
            if binary is None:
                with pair(family, protocol) as peers:
                    observed = exercise(*peers)
                    if protocol == "udp":
                        require_udp_quiet(*peers)
            else:
                with relay_process(binary, family, protocol, len(UDP_SIZES) * 2) as (client, server, process):
                    observed = exercise(client, server)
                    if process.wait(timeout=TIMEOUT_SECONDS) != 0:
                        raise ValueError("native transport did not complete normally")
                    if protocol == "udp":
                        require_udp_quiet(client, server)
            results[f"{name}-{protocol}"] = observed
    return results


def compile_relay(compiler, source, executable, *, sanitize=False):
    flags = ["-O1", "-g", "-fsanitize=address,undefined",
             "-fno-sanitize-recover=all", "-fno-omit-frame-pointer"] if sanitize else []
    subprocess.run([compiler, "-std=c11", *flags, "-Wall", "-Wextra", "-Werror", "-pthread",
                    str(source), "-o", str(executable)], check=True, timeout=60)


OVERSIZED_EXIT = 3
OVERSIZED_STDERR = b"fixture: oversized UDP datagram\n"


def require_oversized_rejection(exit_code, stderr):
    if exit_code != OVERSIZED_EXIT or stderr != OVERSIZED_STDERR:
        if stderr:
            print(stderr[:4096].decode("utf-8", errors="replace"), file=sys.stderr, end="")
        raise ValueError(f"unconfirmed oversized UDP rejection (exit {exit_code})")


def oversized_control(executable):
    with tempfile.TemporaryFile() as diagnostic:
        with relay_process(executable, socket.AF_INET, "udp", 1, stderr=diagnostic) as (client, server, process):
            client.send(b"x" * 16385)
            code = process.wait(timeout=TIMEOUT_SECONDS)
            diagnostic.seek(0)
            require_oversized_rejection(code, diagnostic.read(4096))
            require_udp_quiet(client, server)


def run_native(compiler="cc", *, sanitize=False):
    if platform.system() != "Linux":
        raise ValueError("native inherited-FD execution requires Linux")
    with tempfile.TemporaryDirectory(prefix="adpi-native-") as temporary:
        executable = Path(temporary) / "native-relay"
        compile_relay(compiler, HERE / "native-relay.c", executable, sanitize=sanitize)
        direct, native = cases(), cases(executable)
        if direct != native:
            raise ValueError("direct and native payload evidence differs")
        oversized_control(executable)
        return {"direct": direct, "native": native, "oversizedDatagramRejected": True,
                "udpQuietWindowMs": round(UDP_QUIET_SECONDS * 1000)}


def process_snapshot(pid):
    path = Path("/proc") / str(pid)
    values = {}
    for line in (path / "status").read_text(encoding="ascii", errors="replace").splitlines():
        name, _, value = line.partition(":")
        if name in {"VmRSS", "Threads"}:
            values[name] = int(value.split()[0])
    return {"rssKiB": values["VmRSS"], "threads": values["Threads"], "fds": len(list((path / "fd").iterdir()))}


def cpu_snapshot(linux):
    observed = {"fixture": time.process_time_ns()}
    if linux:
        from resource import RUSAGE_CHILDREN, getrusage
        children = getrusage(RUSAGE_CHILDREN)
        observed["relayChildren"] = round((children.ru_utime + children.ru_stime) * 1_000_000_000)
    return observed


def observed_resources(pid):
    proc = Path("/proc") / str(pid)
    descriptors = {}
    for entry in sorted((proc / "fd").iterdir()):
        try:
            descriptors[entry.name] = os.readlink(entry)
        except FileNotFoundError:
            # The directory listing can include its own already closed FD.
            continue
    return {"atNs": time.monotonic_ns(), "fds": descriptors,
            "threads": sorted(entry.name for entry in (proc / "task").iterdir())}


def observe_stop(pid, before, before_identities):
    after = process_snapshot(pid)
    identities = observed_resources(pid)
    initial = {"after": after, "afterIdentities": identities}
    baseline_threads = before_identities["threads"]
    if (after["threads"] <= len(identities["threads"])
            or before["threads"] != len(baseline_threads)
            or identities["threads"] != baseline_threads
            or after["fds"] != before["fds"]
            or identities["fds"] != before_identities["fds"]):
        return initial

    # /proc/status и /proc/task читаются последовательно. Только при избытке
    # в счётчике и исходном наборе TID сразу сверяем ещё одну пару наблюдений.
    try:
        confirmed = process_snapshot(pid)
        confirmed_identities = observed_resources(pid)
    except (OSError, KeyError, ValueError) as error:
        return {**initial, "afterConfirmationError": type(error).__name__}
    return {"after": confirmed, "afterIdentities": confirmed_identities, "afterInitial": initial}


def tcp_batch(family, count, binary=None):
    """Open every pair first, then run the same bounded exchange on each pair."""
    if not 1 <= count <= 8:
        raise ValueError("TCP batch requires 1 to 8 pairs")
    linux = platform.system() == "Linux"
    processes = []
    endpoints = []
    cpu_begin = cpu_snapshot(linux)
    parent = os.getpid()
    before = process_snapshot(parent) if linux else None
    before_identities = observed_resources(parent) if linux else None
    released = 0

    def mark_release():
        nonlocal released
        released = time.monotonic_ns()

    ready = Barrier(count + 1, action=mark_release)

    def work(index, client, server):
        ready.wait(timeout=TIMEOUT_SECONDS)
        started = time.monotonic_ns()
        vectors = tuple(payload[:-1] + bytes([index]) for payload in TCP_PAYLOADS)
        payloads = tcp_exchange(client, server, vectors=vectors)
        return {"pair": index, "directions": payloads, "wallNs": time.monotonic_ns() - started}

    with ExitStack() as lifetime:
        for _ in range(count):
            if binary is None:
                endpoints.append(lifetime.enter_context(pair(family, "tcp")))
            else:
                client, server, child = lifetime.enter_context(relay_process(binary, family, "tcp"))
                endpoints.append((client, server))
                processes.append(child)
        opened = ({"fixture": process_snapshot(parent), "relays": [process_snapshot(proc.pid) for proc in processes]}
                  if linux else None)
        with ThreadPoolExecutor(max_workers=count) as pool:
            futures = [pool.submit(work, index, *sockets) for index, sockets in enumerate(endpoints)]
            ready.wait(timeout=TIMEOUT_SECONDS)
            observations = [future.result() for future in futures]
            elapsed = time.monotonic_ns() - released
        child_exits = [{"pid": proc.pid, "exitCode": proc.wait(timeout=TIMEOUT_SECONDS)} for proc in processes]
    stop = (observe_stop(parent, before, before_identities) if linux
            else {"after": None, "afterIdentities": None})
    cpu_end = cpu_snapshot(linux)
    return {"connections": count, "payloadBytes": count * sum(map(len, TCP_PAYLOADS)),
            "exchangeWallNs": elapsed, "connectionsEvidence": observations,
            "cpuNs": {key: value - cpu_begin[key] for key, value in cpu_end.items()},
            "resources": {"before": before, "openBeforeTraffic": opened, "beforeIdentities": before_identities,
                          **stop, "childExits": child_exits}}


def tcp_series(count, direct_only, *, rounds=1, observe=None):
    if not direct_only and platform.system() != "Linux":
        raise ValueError("native TCP batch requires Linux")
    if not 1 <= rounds <= 16:
        raise ValueError("TCP series requires 1 to 16 rounds")
    series = {}
    with tempfile.TemporaryDirectory(prefix="adpi-tcp-batch-") as temporary:
        binary = Path(temporary) / "native-relay"
        if not direct_only:
            compile_relay("cc", HERE / "native-relay.c", binary)
        for label, family in (("IPv4", socket.AF_INET), ("IPv6", socket.AF_INET6)):
            samples = []
            for index in range(rounds):
                modes = [("direct", None)] if direct_only else [("direct", None), ("native", binary)]
                if index % 2:
                    modes.reverse()
                result = {}
                order = [mode for mode, _ in modes]
                for mode, candidate in modes:
                    batch = result[mode] = tcp_batch(family, count, candidate)
                    resources = batch["resources"]
                    before, after = resources["before"], resources["after"]
                    mismatches = []
                    if before is not None:
                        before_identities = resources["beforeIdentities"]
                        after_identities = resources["afterIdentities"]
                        if before["fds"] != after["fds"] or before_identities["fds"] != after_identities["fds"]:
                            mismatches.append("fds")
                        before_threads = before_identities["threads"]
                        after_threads = after_identities["threads"]
                        if (before["threads"] != len(before_threads)
                                or after["threads"] != len(after_threads)
                                or before_threads != after_threads):
                            mismatches.append("threads")
                    primary = {"family": label, "round": index + 1, "mode": mode, "order": order,
                               "mismatches": mismatches, "batch": batch}
                    if observe is not None:
                        observe(primary)
                    if mismatches or any(child["exitCode"] != 0 for child in resources["childExits"]):
                        raise ValueError("TCP batch did not release its fixture resources: " + json.dumps(primary))
                if not direct_only:
                    for left, right in zip(result["direct"]["connectionsEvidence"],
                                           result["native"]["connectionsEvidence"], strict=True):
                        if left["directions"] != right["directions"]:
                            raise ValueError("TCP batch payload evidence differs")
                if rounds > 1:
                    result["order"] = [mode for mode, _ in modes]
                samples.append(result)
            series[label] = samples[0] if rounds == 1 else samples
    return {"environment": {"os": platform.system(), "abi": platform.machine(),
                            "python": platform.python_version()}, "families": series}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--direct-only", action="store_true")
    parser.add_argument("--tcp-pairs", type=int, choices=range(1, 9))
    parser.add_argument("--tcp-rounds", type=int, choices=range(1, 17), default=1)
    parser.add_argument("--sanitize", action="store_true", help="Linux correctness run with ASan and UBSan")
    args = parser.parse_args()
    if args.sanitize and (args.direct_only or args.tcp_pairs is not None):
        parser.error("--sanitize is only for the native TCP/UDP correctness run")
    if args.tcp_rounds > 1 and args.tcp_pairs is None:
        parser.error("--tcp-rounds requires --tcp-pairs")
    if args.tcp_pairs is not None:
        def record(row):
            print(json.dumps(row), file=sys.stderr, flush=True)
        print(json.dumps(tcp_series(args.tcp_pairs, args.direct_only, rounds=args.tcp_rounds, observe=record),
                         indent=2))
        return
    evidence = ({"direct": cases(), "udpQuietWindowMs": round(UDP_QUIET_SECONDS * 1000)}
                if args.direct_only else run_native(sanitize=args.sanitize))
    if args.sanitize:
        evidence["sanitizers"] = ["address", "undefined"]
    print(json.dumps(evidence, indent=2))


if __name__ == "__main__":
    main()
