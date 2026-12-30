"""Research-only HEV CONNECT handoff to the existing C relay and an independent fixture."""

import argparse
import hashlib
from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
import platform
import re
import socket
import struct
import subprocess
import sys
import time


PROFILE = "four-tcp-flows-sixteen-frames"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def save(path, data):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2)
        stream.write("\n")


def fixture_target(receipt, name):
    host = {"IPv4": "127.0.0.1", "IPv6": "::1"}[name]
    require(receipt["profile"] == PROFILE and receipt["family"] == name and receipt["address"] == host,
            "fixture must be the closed loopback endpoint for this series")
    port = receipt["port"]
    require(type(port) is int and 1 <= port <= 65535, "invalid independent fixture port")
    return host, port


def load_fixture(path, name, expected_sha256):
    require(not path.is_symlink() and path.is_file(), "fixture receipt must be an ordinary file")
    raw = path.read_bytes()
    descriptor = {"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    require(descriptor["sha256"] == expected_sha256, "fixture receipt differs from the frozen input")
    return fixture_target(json.loads(raw), name), descriptor


def forward(hev, stream, family, fixture, binary, image, *, sample=False):
    with stream:
        stream.settimeout(hev.TIMEOUT)
        require(stream.getpeername()[0] == "127.0.0.1", "non-loopback HEV ingress")
        start = time.monotonic_ns()
        # The existing handshake only accepts the configured synthetic TUN target.
        hev.handshake(stream, 1, 0, family)
        with socket.create_connection(fixture, timeout=hev.TIMEOUT) as terminal:
            stream.setblocking(True)
            terminal.setblocking(True)
            fds = (stream.fileno(), terminal.fileno())
            args = [str(binary), "tcp", *map(str, fds)]
            with subprocess.Popen(args, pass_fds=fds, stdin=subprocess.DEVNULL) as child:
                stream.close()
                terminal.close()
                try:
                    actual = hev.executed_binary(child.pid, image)
                    observed = hev.native.process_snapshot(child.pid) if sample else None
                    exit_code = child.wait(timeout=hev.TIMEOUT)
                    require(exit_code == 0, "C relay did not reach clean exit")
                finally:
                    if child.poll() is None:
                        child.kill()
                        child.wait(timeout=hev.TIMEOUT)
        return {"executable": actual, "exitCode": exit_code, "elapsedNs": time.monotonic_ns()-start,
                "parentSocketsClosed": stream.fileno() == terminal.fileno() == -1,
                **({"startupSample": observed, "samplePhase": "startup-after-exec"} if sample else {})}


def serve(hev, family, name, args):
    require(platform.system() == "Linux", "C slot requires the isolated Linux worker")
    if not all((args.parent_network, args.attempt, args.fixture_ready, args.fixture_sha256,
                args.binary, args.binary_sha256)):
        raise ValueError("C slot requires the owner attempt, namespace, frozen fixture and frozen binary")
    require(re.fullmatch(r"[0-9a-f]{32}", args.attempt) is not None, "invalid owner attempt ID")
    require(all(re.fullmatch(r"[0-9a-f]{64}", checksum) for checksum in (args.binary_sha256, args.fixture_sha256)),
            "invalid C ELF or fixture digest")
    hev.isolated(args.parent_network, family=family)
    fixture, fixture_receipt = load_fixture(args.fixture_ready, name, args.fixture_sha256)
    binary = args.binary.absolute()
    image = hev.executable_identity(binary)
    require(image["sha256"] == args.binary_sha256, "C ELF differs from the frozen build")
    args.serve.mkdir()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener, ThreadPoolExecutor(max_workers=4) as pool:
        listener.bind(("127.0.0.1", 0))
        listener.listen(4)
        listener.settimeout(hev.TIMEOUT)
        save(args.serve / "slot-ready.json", {"profile": PROFILE, "family": name, "attempt": args.attempt,
                                               "port": listener.getsockname()[1], "executable": image,
                                               "fixtureReceipt": fixture_receipt})
        futures = [pool.submit(forward, hev, listener.accept()[0], family, fixture, binary, image) for _ in range(4)]
        rows = [future.result(timeout=hev.TIMEOUT) for future in futures]
    hev.isolated(args.parent_network, family=family)
    require(load_fixture(args.fixture_ready, name, args.fixture_sha256)[1] == fixture_receipt,
            "fixture receipt changed during the C slot run")
    save(args.serve / "slot.json", {"profile": PROFILE, "family": name, "attempt": args.attempt,
                                    "connections": rows, "fixtureReceipt": fixture_receipt,
                                    "listenerClosed": listener.fileno() == -1})


class ProtocolBytes:
    def __init__(self, value):
        self.input = io.BytesIO(value)
        self.output = bytearray()

    def recv(self, size):
        return self.input.read(size)

    def sendall(self, value):
        self.output.extend(value)


def protocol_controls(hev):
    result = {}
    for family, (name, _, target, _, _, atyp) in hev.FAMILIES.items():
        address = socket.inet_pton(family, target)
        greeting = b"\x05\x01\x00"
        request = bytes((5, 1, 0, atyp)) + address + struct.pack("!H", hev.PORT)
        simulated = ProtocolBytes(greeting + request)
        hev.handshake(simulated, 1, 0, family)
        require(bytes(simulated.output) == bytes.fromhex("0500050000017f0000010000"), "unexpected CONNECT reply")
        for control, packet in {
            "wrong-target": greeting + request[:4] + address[:-1] + bytes([address[-1] ^ 1]) + request[-2:],
            "wrong-port": greeting + request[:-2] + struct.pack("!H", hev.PORT + 1),
            "udp-command": greeting + bytes((5, 3)) + request[2:],
            "truncated": greeting + request[:-1],
        }.items():
            try:
                hev.handshake(ProtocolBytes(packet), 1, 0, family)
            except ValueError:
                result[f"{name}-{control}"] = "rejected"
            else:
                raise ValueError(f"CONNECT control accepted {control}")
        for control, changes in {
            "foreign-fixture": {"address": target}, "foreign-family": {"family": "other"}, "invalid-port": {"port": 0},
        }.items():
            fixture = {"address": "127.0.0.1" if family == socket.AF_INET else "::1", "port": 12000,
                       "profile": PROFILE, "family": name}
            require(fixture_target(fixture, name)[1] == 12000, "valid fixture rejected")
            try:
                fixture_target({**fixture, **changes}, name)
            except ValueError:
                result[f"{name}-{control}"] = "rejected"
            else:
                raise ValueError(f"fixture control accepted {control}")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--self-check", type=Path, help="offline byte protocol controls, no sockets")
    modes.add_argument("--serve", type=Path, help="new evidence directory in the approved isolated worker")
    parser.add_argument("--family", choices=("IPv4", "IPv6"))
    parser.add_argument("--parent-network")
    parser.add_argument("--attempt")
    parser.add_argument("--fixture-ready", type=Path)
    parser.add_argument("--fixture-sha256")
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--binary-sha256")
    args = parser.parse_args()
    sys.path.insert(0, str(args.project.resolve(strict=True) / "scripts/test-lab"))
    import hev_tun as hev
    if args.self_check:
        save(args.self_check, {"scope": "offline-control-bytes", "controls": protocol_controls(hev)})
    else:
        require(args.family in ("IPv4", "IPv6"), "explicit trial family required")
        serve(hev, socket.AF_INET if args.family == "IPv4" else socket.AF_INET6, args.family, args)


if __name__ == "__main__":
    main()
