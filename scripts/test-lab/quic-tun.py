"""Run the same real QUIC streams through an explicitly authorized isolated Linux TUN."""
import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from importlib.metadata import version
import os
from pathlib import Path
import platform
import select
import socket
import subprocess
import sys
import tempfile
import time
from threading import Event

import hev_tun as hev


quic = hev.load_script("quic_loopback", hev.HERE / "quic-loopback.py")


def relay_packets(listener, family, server, finished, progress):
    with listener.accept()[0] as control, socket.socket(type=socket.SOCK_DGRAM) as incoming, \
            socket.socket(type=socket.SOCK_DGRAM) as outgoing:
        control.settimeout(hev.TIMEOUT)
        incoming.bind(("127.0.0.1", 0))
        progress["stage"] = "association-handshake"
        hev.handshake(control, 3, incoming.getsockname()[1], family)
        outgoing.connect(("127.0.0.1", server))
        client = None
        counts = [0, 0]
        progress["stage"] = "relay"
        while not finished.is_set():
            readable, _, _ = select.select([incoming, outgoing], [], [], 0.1)
            for channel in readable:
                if channel is incoming:
                    packet, source = incoming.recvfrom(65535)
                    if source[0] != "127.0.0.1" or (client and source != client):
                        raise ValueError("unexpected QUIC association identity")
                    client = source
                    useful = hev.parse_fixture_packet(packet, family)
                    outgoing.send(useful)
                    counts[0] += 1
                    progress["requestsSubmitted"] = counts[0]
                else:
                    if client is None:
                        raise ValueError("unassociated QUIC response")
                    incoming.sendto(hev.udp_header(family) + outgoing.recv(65535), client)
                    counts[1] += 1
                    progress["responsesSubmitted"] = counts[1]
        if not all(counts):
            raise ValueError("no bidirectional QUIC datagrams passed the relay")
        return counts


def exercise(output, workspace, parent, candidate, family, certificate, key, *, approved_image=None):
    if approved_image is not None and (
            candidate != "rust" or hev.executable_identity(workspace / "rust/driver") != approved_image):
        raise ValueError("staged Rust B image changed")
    started = time.monotonic_ns()
    lifecycle_path = output / "driver-lifecycle.json"
    lifecycle = {"stage": "open-tun", "candidate": candidate,
                 "family": hev.FAMILIES[family][0], "trial": output.name}
    hev.save(lifecycle_path, lifecycle)
    before = len(os.listdir("/proc/self/fd"))
    with ExitStack() as lifetime:
        diagnostic = output / "routes.json"
        lifetime.callback(hev.released_tun_snapshot, diagnostic)
        fd = hev.open_tun(parent, lifetime, family, packet_information=candidate == "rust",
                          diagnostic=diagnostic, trial_identity={"trial": output.name, "candidate": candidate})
        lifecycle.update(stage="prepare-fixture", descriptorsBefore=before)
        hev.save(lifecycle_path, lifecycle)
        keep = os.fstat(fd)
        listener = lifetime.enter_context(socket.socket())
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(hev.TIMEOUT)
        with socket.socket(type=socket.SOCK_DGRAM) as reserved:
            reserved.bind(("127.0.0.1", 0))
            server_port = reserved.getsockname()[1]
        reader, writer = os.pipe()
        lifetime.callback(os.close, writer)
        if candidate == "lwip":
            command = [str(workspace / "lwip-direct"), str(fd), str(reader), str(server_port),
                       str(server_port), "4" if family == socket.AF_INET else "6"]
            inherited = (fd, reader)
        else:
            command, inherited = hev.driver_command(candidate, workspace / candidate / "driver", fd, reader,
                                                     listener.getsockname()[1], output / "driver.yml", family)
        finished = Event()
        log_path = output / "driver.log"
        lifecycle.update(command=command, stage="launch")
        hev.save(lifecycle_path, lifecycle)
        with os.fdopen(reader, "rb") as control, log_path.open("xb") as log, \
                subprocess.Popen(command, pass_fds=inherited, stdout=log, stderr=subprocess.STDOUT) as child, \
                ThreadPoolExecutor(max_workers=1) as pool:
            control.close()
            progress, relay_progress = {}, {"stage": "await-association"}
            relay = None
            try:
                hev.driver_ready(child, wait=True)
                if candidate == "go":
                    executed = hev.executed_binary(child.pid, hev.executable_identity(workspace / "go/driver"))
                elif approved_image is not None:
                    executed = hev.executed_binary(child.pid, approved_image)
                    lifecycle["executedBinary"] = executed
                else:
                    executed = hev.identity_file(Path(f"/proc/{child.pid}/exe"))
                lifecycle["stage"] = "quic-transfer"
                relay = (None if candidate == "lwip" else
                         pool.submit(relay_packets, listener, family, server_port, finished, relay_progress))
                result = asyncio.run(quic.family_exchange("127.0.0.1", server_port, certificate, key,
                                    client_address=(hev.FAMILIES[family][2], hev.PORT), progress=progress))
                finished.set()
                lifecycle["stage"] = "relay-completion"
                sent, returned = relay.result(timeout=hev.TIMEOUT) if relay else (None, None)
                lifecycle["stage"] = "stop"
                lifecycle["stop"] = hev.stop_driver(candidate, child, writer)
                if child.wait(timeout=hev.TIMEOUT) or not os.path.samestat(keep, os.fstat(fd)):
                    raise ValueError("QUIC candidate Stop or TUN ownership failed")
                if approved_image is not None:
                    lifecycle["externalFdRetained"] = True
                if candidate in hev.VARIANTS:
                    hev.driver_facts(log_path)
                elif candidate == "lwip":
                    hev.load_script("lwip_direct", hev.HERE / "lwip-direct.py").check_stop(log_path, 0)
                elif candidate == "rust" and b"stopObserved=1\n" not in log_path.read_bytes().splitlines(keepends=True):
                    raise ValueError("missing Rust cancellation acknowledgement")
            except (OSError, EOFError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as error:
                code = child.poll()
                lifecycle.update(problem=type(error).__name__, detail=hev.failure_detail(error, lifecycle["stage"]),
                                 exitCodeBeforeCleanup=code, transfer=dict(progress),
                                 relay=dict(relay_progress) if relay is not None else None,
                                 elapsedNs=time.monotonic_ns() - started)
                if isinstance(error, asyncio.IncompleteReadError):
                    lifecycle["incompleteRead"] = {"expectedBytes": error.expected, "observedBytes": len(error.partial)}
                if relay is not None and relay.done() and not relay.cancelled() and relay.exception() is not None:
                    relay_error = relay.exception()
                    lifecycle["relayProblem"] = {"type": type(relay_error).__name__,
                                                 "detail": hev.failure_detail(relay_error, relay_progress["stage"])}
                hev.save(lifecycle_path, lifecycle)
                if not isinstance(error, KeyboardInterrupt) and code is not None and lifecycle["stage"] != "stop":
                    raise hev.DriverExited(f"QUIC candidate exited in {lifecycle['stage']} (exit {code})") from None
                raise
            finally:
                finished.set()
                hev.finalize_driver(child, log_path, lifecycle_path, lifecycle)
    hev.isolated(parent)
    after = len(os.listdir("/proc/self/fd"))
    if after != before:
        lifecycle.update(stage="release-verification", descriptorsAfter=after,
                         problem="descriptor count differs from trial baseline")
        hev.save(lifecycle_path, lifecycle)
        raise ValueError("QUIC trial did not release its resources")
    result.update(family=hev.FAMILIES[family][0], candidate=candidate,
                  relayRequests=sent, relayResponses=returned, descriptorsBefore=before, descriptorsAfter=after,
                  executedBinary=executed)
    if approved_image is not None:
        result["lifecycle"] = hev.identity_file(lifecycle_path)
    hev.save(output / "result.json", result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--allow-isolated-tun", action="store_true")
    modes.add_argument("--worker", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--parent-net", help=argparse.SUPPRESS)
    parser.add_argument("--candidate", required=True, choices=hev.CANDIDATES)
    parser.add_argument("--certificate", type=Path, required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output, certificate, key = [path.resolve() for path in (args.output, args.certificate, args.key)]
    variants = hev.VARIANTS if args.candidate == "hev" else (args.candidate,)
    if args.worker:
        hev.isolated(args.parent_net)
        hev.ip("link", "set", "dev", "lo", "up")
        for family, (name, *_) in hev.FAMILIES.items():
            for candidate in variants:
                run = output / f"{name}-{candidate}"
                run.mkdir()
                exercise(run, args.worker, args.parent_net, candidate, family, certificate, key)
        return 0
    if platform.system() != "Linux" or platform.machine() != "x86_64" or os.geteuid() == 0:
        parser.error("requires ordinary Linux amd64 with separate permission for isolated TUN")
    if version("aioquic") != quic.VERSION:
        parser.error("requires the pinned QUIC wheelhouse")
    output.mkdir()
    with tempfile.TemporaryDirectory(prefix="quic-build-", dir=output) as directory:
        workspace = Path(directory)
        if args.candidate == "hev":
            hev.builds(output, workspace)
        else:
            hev.build_candidate(output, workspace, args.candidate)
        hev.checked(["unshare", "--user", "--map-root-user", "--net", "--pid", "--fork", "--kill-child",
                     "--mount-proc", "--", sys.executable, "-B", __file__, "--worker", str(workspace),
                     "--parent-net", hev.ns_identity(), "--candidate", args.candidate, "--output", str(output),
                     "--certificate", str(certificate), "--key", str(key)],
                    workspace, output / "quic-worker.log", timeout=100)
    return 0


if __name__ == "__main__":
    if "--identity" in sys.argv:
        from host_scenario import main as host_main
        raise SystemExit(host_main(Path(__file__)))
    raise SystemExit(main())
