"""Distinguish a bounded multi-flow lwIP owner using only a synthetic packet fd."""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import time

from hev_tun import HERE, load_script

checksum = load_script("packet_control", HERE / "review-controls/lwip-packet-control.py").checksum
PORT = 18080
SYN, RST, ACK, PUSH = 2, 4, 16, 8
NS_PER_MS = 1_000_000
UDP_IDLE_LIMIT_NS = 3000 * NS_PER_MS  # UDP_IDLE_MS in lwip-direct.c
UDP_KEEPALIVE_PERIOD_NS = 450 * NS_PER_MS
UDP_KEEPALIVE_COUNT = 8  # Observe the same 3.6-second idle window for the other seven associations.


def payload_summary(data):
    return {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


class AssociationFailure(ValueError):
    def __init__(self, check, expected, observed):
        self.facts = {"check": check, "expected": expected, "observed": observed}
        super().__init__(json.dumps(self.facts, sort_keys=True))


def require(condition, check, expected, observed):
    if not condition:
        raise AssociationFailure(check, expected, observed)


class PacketPeer:
    def __init__(self, channel, family):
        self.socket = channel
        self.active = self.completed = None
        self.ipv6 = family == socket.AF_INET6
        self.client = socket.inet_pton(family, "2001:db8::1" if self.ipv6 else "192.0.2.1")
        self.target = socket.inet_pton(family, "2001:db8::2" if self.ipv6 else "192.0.2.2")

    def perform(self, operation, expected, function, *args):
        self.begin(operation, expected)
        result = function(*args)
        self.complete()
        return result

    def begin(self, operation, expected):
        self.active = {"operation": operation, "expected": expected, "startedNs": time.monotonic_ns()}

    def complete(self):
        self.completed = {"operation": self.active["operation"],
                          "elapsedNs": time.monotonic_ns() - self.active["startedNs"]}
        self.active = None

    def pseudo(self, size, protocol):
        if self.ipv6:
            return struct.pack("!I3xB", size, protocol)
        return struct.pack("!BBH", 0, protocol, size)

    def send(self, protocol, data, check_offset):
        check = checksum(self.client + self.target + self.pseudo(len(data), protocol) + data)
        data = data[:check_offset] + struct.pack("!H", check or 65535) + data[check_offset + 2:]
        if self.ipv6:
            header = struct.pack("!IHBB16s16s", 6 << 28, len(data), protocol, 64, self.client, self.target)
        else:
            header = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(data), 1, 0x4000, 64,
                                 protocol, 0, self.client, self.target)
            header = header[:10] + struct.pack("!H", checksum(header)) + header[12:]
        self.perform("submit-synthetic-packet", {"protocol": protocol, "size": len(header) + len(data)},
                     self.socket.send, header + data)

    def udp(self, port, payload, *, target_port=PORT):
        self.send(17, struct.pack("!HHHH", port, target_port, 8 + len(payload), 0) + payload, 6)

    def tcp(self, port, seq, ack, flags, payload=b""):
        self.send(6, struct.pack("!HHIIBBHHH", port, PORT, seq, ack, 5 << 4, flags,
                                 65535, 0, 0) + payload, 16)

    def receive(self, expected=None, *, source_port=PORT):
        self.begin("receive-synthetic-packet", expected if expected is not None else {"family": 6 if self.ipv6 else 4})
        packet = self.socket.recv(4096)
        if self.ipv6:
            size, protocol = struct.unpack_from("!HB", packet, 4)
            require(packet[0] >> 4 == 6 and size == len(packet) - 40, "ipv6-header",
                    [6, len(packet) - 40], [packet[0] >> 4, size])
            source, dest, body = packet[8:24], packet[24:40], packet[40:]
        else:
            size = (packet[0] & 15) * 4
            header_checksum = checksum(packet[:size])
            require(packet[0] >> 4 == 4 and header_checksum == 0, "ipv4-header",
                    [4, 0], [packet[0] >> 4, header_checksum])
            declared = int.from_bytes(packet[2:4], "big")
            require(declared == len(packet), "ipv4-packet-length", len(packet), declared)
            protocol = packet[9]
            source, dest, body = packet[12:16], packet[16:20], packet[size:]
        address_matches = [source == self.target, dest == self.client]
        require(all(address_matches), "packet-addresses", [True, True], address_matches)
        actual_checksum = checksum(source + dest + self.pseudo(len(body), protocol) + body)
        require(actual_checksum == 0, "transport-checksum", 0, actual_checksum)
        actual_source_port = int.from_bytes(body[:2], "big")
        require(actual_source_port == source_port, "source-port", source_port, actual_source_port)
        self.complete()
        return protocol, int.from_bytes(body[2:4], "big"), body

    def tcp_until(self, port, predicate, expected_segment):
        end = time.monotonic() + 4
        while time.monotonic() < end:
            protocol, received, body = self.receive({"port": port, "segment": expected_segment})
            require(protocol == 6, "tcp-protocol", 6, protocol)
            seq, ack, offset, flags = struct.unpack_from("!IIBB", body, 4)
            data = body[(offset >> 4) * 4:]
            if received == port and predicate(flags, data):
                return seq, ack, flags, data
            # The other connection may emit only a delayed ACK here.
            require(flags == ACK and not data, "tcp-unexpected-segment", {"flags": ACK, "size": 0},
                    {"expectedPort": port, "port": received, "flags": flags, "size": len(data)})
        self.begin("receive-expected-tcp-segment", {"port": port, "segment": expected_segment})
        raise TimeoutError("expected TCP packet is missing")


def open_tcp(wire, port, accepting):
    wire.tcp(port, 1000, 0, SYN)
    seq, ack, _, _ = wire.tcp_until(port, lambda flags, _: flags == SYN | ACK, "SYN+ACK")
    require(ack == 1001, "tcp-syn-ack", 1001, ack)
    peer_seq = (seq + 1) & 0xFFFFFFFF
    wire.tcp(port, ack, peer_seq, ACK)
    if not accepting:
        wire.tcp_until(port, lambda flags, _: bool(flags & RST), "RST")
    return peer_seq


def receive_exact(peer, expected, *, wire=None):
    received = bytearray()
    while len(received) < len(expected):
        remaining = len(expected) - len(received)
        if wire is not None:
            wire.begin("read-tcp-fixture-payload", payload_summary(expected))
            wire.active["observed"] = {"receivedSoFar": payload_summary(received), "remaining": remaining}
        fragment = peer.recv(remaining)
        if wire is not None:
            wire.complete()
        require(bool(fragment), "tcp-premature-eof", payload_summary(expected), payload_summary(received))
        received.extend(fragment)
    require(received == expected, "tcp-request-payload", payload_summary(expected), payload_summary(received))


def exercise_tcp(wire, listener, child):
    with ExitStack() as lifetime:
        bound = []
        for port in (41000, 41001):
            seq = open_tcp(wire, port, True)
            peer = lifetime.enter_context(wire.perform("accept-tcp-fixture", {"port": port}, listener.accept)[0])
            peer.settimeout(4)
            body = bytes([port % 256]) * 32
            wire.tcp(port, 1001, seq, ACK | PUSH, body)
            receive_exact(peer, body, wire=wire)
            bound.append((port, seq, peer))
        open_tcp(wire, 41002, False)
        code = child.poll()
        require(code is None, "tcp-quota-neighbor-process", None, code)
        retired, survivor = bound
        wire.tcp(retired[0], 1033, retired[1], ACK | RST)
        tail = wire.perform("await-retired-tcp-eof", {"size": 0}, retired[2].recv, 1)
        require(tail == b"", "tcp-retired-eof", 0, len(tail))
        seq = open_tcp(wire, 41003, True)
        with wire.perform("accept-replacement-tcp", {"port": 41003}, listener.accept)[0] as replacement:
            replacement.settimeout(4)
            wire.tcp(41003, 1001, seq, ACK | PUSH, b"new")
            receive_exact(replacement, b"new", wire=wire)
            wire.tcp(41003, 1004, seq, ACK | RST)
            tail = wire.perform("await-replacement-tcp-eof", {"size": 0}, replacement.recv, 1)
            require(tail == b"", "tcp-replacement-eof", 0, len(tail))
        port, seq, peer = survivor
        wire.perform("submit-neighbor-tcp-payload", payload_summary(b"neighbor"), peer.sendall, b"neighbor")
        received_seq, ack, flags, payload = wire.tcp_until(port, lambda _, data: bool(data), "neighbor payload")
        require(not flags & RST and payload == b"neighbor" and received_seq == seq and ack == 1033,
                "tcp-neighbor-response", {"requiredRst": False, "seq": seq, "ack": 1033,
                                          "payload": payload_summary(b"neighbor")},
                {"requiredRst": bool(flags & RST), "seq": received_seq, "ack": ack,
                 "payload": payload_summary(payload)})
        wire.tcp(port, 1033, (seq + len(payload)) & 0xFFFFFFFF, ACK | RST)
        tail = wire.perform("await-neighbor-tcp-eof", {"size": 0}, peer.recv, 1)
        require(tail == b"", "tcp-neighbor-eof", 0, len(tail))


def udp_idle_gap(minimum_ns, maximum_ns):
    if minimum_ns >= UDP_IDLE_LIMIT_NS:
        return "at-or-above-limit"
    # The driver floors clock samples to milliseconds before taking the difference.
    if maximum_ns <= UDP_IDLE_LIMIT_NS - NS_PER_MS:
        return "below-limit"
    return "overlaps-limit"


def exercise_udp(wire, fixture, child):
    def exchange(port, marker):
        wire.udp(port, marker)
        data, peer = wire.perform("read-udp-fixture-request", {"port": port, **payload_summary(marker)},
                                  fixture.recvfrom, 1024)
        require(data == marker, "udp-request-payload", payload_summary(marker), payload_summary(data))
        wire.perform("submit-udp-fixture-reply", {"port": port, **payload_summary(marker[::-1])},
                     fixture.sendto, marker[::-1], peer)
        protocol, received, body = wire.receive({"port": port, "protocol": 17, **payload_summary(marker[::-1])})
        require(protocol == 17 and received == port and body[8:] == marker[::-1], "udp-response",
                {"protocol": 17, "port": port, "payload": payload_summary(marker[::-1])},
                {"protocol": protocol, "port": received, "payload": payload_summary(body[8:])})
        return peer

    baseline = len(list((Path("/proc") / str(child.pid) / "fd").iterdir()))
    peers = {port: exchange(port, bytes([port % 256]) + b"open") for port in range(42000, 42008)}
    distinct = len(set(peers.values()))
    require(distinct == 8, "udp-distinct-associations", 8, distinct)
    for port in reversed(peers):
        same = exchange(port, bytes([port % 256]) + b"return") == peers[port]
        require(same, "udp-reused-association", {"port": port, "same": True}, {"port": port, "same": same})
    wire.udp(42008, b"overflow")
    # A reply for an existing association proves the fixture observed past the overflow boundary.
    previous_submitted = time.monotonic_ns()
    previous_peer = exchange(42000, b"still-live")
    previous_completed = time.monotonic_ns()
    same = previous_peer == peers[42000]
    code = child.poll() if same else None
    require(same and code is None, "udp-overflow-neighbor", {"same": True, "exitCode": None},
            {"same": same, "exitCode": code})
    peak = len(list((Path("/proc") / str(child.pid) / "fd").iterdir()))
    require(peak - baseline == 8, "udp-peak-fds", 8, {"delta": peak - baseline, "baseline": baseline, "peak": peak})
    keepalive_start = previous_completed
    for tick in range(1, UDP_KEEPALIVE_COUNT + 1):
        due = keepalive_start + tick * UDP_KEEPALIVE_PERIOD_NS
        remaining = due - time.monotonic_ns()
        if remaining > 0:
            time.sleep(remaining / 1_000_000_000)
        submitted = time.monotonic_ns()
        peer = exchange(42000, b"keep-one-live")
        completed = time.monotonic_ns()
        same = peer == peers[42000]
        # Successful loopback request and response bound when the adapter processed each packet.
        minimum = submitted - previous_completed
        maximum = completed - previous_submitted
        gap = udp_idle_gap(minimum, maximum)
        if gap != "below-limit" or not same:
            if gap == "below-limit":
                check = "udp-idle-neighbor"
                expected = {"sameAssociation": True}
            else:
                check = "udp-idle-neighbor-cadence"
                expected = {"inboundGap": "below-limit"}
            wire.begin(f"validate-{check}", expected)
            require(False, check, expected, {
                "sameAssociation": same, "iteration": tick, "sameAddress": peer[0] == previous_peer[0],
                "samePort": peer[1] == previous_peer[1], "minInboundGapNs": minimum, "maxInboundGapNs": maximum,
                "idleLimitNs": UDP_IDLE_LIMIT_NS, "inboundGap": gap,
            })
        previous_submitted, previous_completed, previous_peer = submitted, completed, peer
    reclaimed = len(list((Path("/proc") / str(child.pid) / "fd").iterdir()))
    require(reclaimed == baseline + 1, "udp-reclaimed-fds", 1,
            {"delta": reclaimed - baseline, "baseline": baseline, "afterIdle": reclaimed})
    exchange(42008, b"admitted-after-idle")
    return {"udpPeakOwned": peak - baseline, "udpOwnedAfterIdle": reclaimed - baseline,
            "overflowRejected": True, "neighborPreserved": True, "capacityReused": True}


def compare(executable, family, *, failure=None):
    label = 6 if family == socket.AF_INET6 else 4
    if failure is not None:
        failure.update(operation="prepare-association-fixture", expected={"family": label})
    reader, writer = os.pipe()
    left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
    with left, right, os.fdopen(reader, "rb") as control, os.fdopen(writer, "wb", buffering=0) as stop, \
            socket.socket(type=socket.SOCK_DGRAM) as fixture, socket.socket() as listener:
        left.settimeout(4)
        for peer in (fixture, listener):
            peer.bind(("127.0.0.1", 0))
            peer.settimeout(4)
        listener.listen(3)
        wire = PacketPeer(left, family)
        command = [str(executable), str(right.fileno()), str(control.fileno()),
                   str(listener.getsockname()[1]), str(fixture.getsockname()[1]), str(label)]
        if failure is not None:
            failure["operation"] = "launch-fixture-driver"
        child = subprocess.Popen(command, pass_fds=(right.fileno(), control.fileno()), stdout=subprocess.PIPE)
        try:
            stage = "tcp-associations"
            wire.begin("exercise-tcp-associations", {"condition": "quota, replacement and neighbor checks complete"})
            exercise_tcp(wire, listener, child)
            stage = "udp-associations"
            wire.begin("exercise-udp-associations", {"condition": "quota, reclaim and reuse checks complete"})
            udp = exercise_udp(wire, fixture, child)
            stage = "stop"
            wire.perform("submit-stop", {"size": 1}, stop.write, b"q")
            wire.begin("await-stop-receipt", {"exitCode": 0, "receipt": "stop and resource release markers"})
            receipt = child.communicate(timeout=4)[0].decode("ascii").strip()
            wire.complete()
            require(child.returncode == 0, "stop-exit", 0, child.returncode)
            valid = receipt.startswith("stopObserved=1 netifRemoved=1 externalFdRetained=1 timerTicks=")
            require(valid, "stop-receipt-prefix", True, {"match": valid, "size": len(receipt)})
        except (OSError, ValueError, struct.error, subprocess.SubprocessError, KeyboardInterrupt) as error:
            current = wire.active or {"operation": "validate-" + stage, "expected": "fixture condition satisfied"}
            facts = {"family": label, "stage": stage, "problem": type(error).__name__,
                     "detail": f"{type(error).__name__} during {current['operation']}",
                     "observed": {"status": "unavailable"}, **current, **getattr(error, "facts", {}),
                     "lastCompleted": wire.completed, "exitCodeBeforeCleanup": child.poll()}
            if child.poll() is None:
                try:
                    child.kill()
                    child.communicate(timeout=4)
                except (OSError, subprocess.SubprocessError) as cleanup_error:
                    facts["cleanupProblem"] = type(cleanup_error).__name__
            if failure is not None:
                failure.update(facts)
            raise
        finally:
            try:
                child.stdout.close()
            except OSError as cleanup_error:
                if failure is None or "problem" not in failure:
                    raise
                failure["outputCloseProblem"] = type(cleanup_error).__name__
    return {"family": label, "tcpPeak": 2, "tcpOverflowRejected": True, "tcpResetReleased": True,
            "tcpReplacementAndNeighbor": True, **udp, "cleanup": receipt}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    args = parser.parse_args()
    for family in (socket.AF_INET, socket.AF_INET6):
        print(json.dumps(compare(args.executable.resolve(), family)), flush=True)
