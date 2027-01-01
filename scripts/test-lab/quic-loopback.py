"""Run a bounded ordinary QUIC application exchange on a synthetic loopback fixture."""
import argparse
import asyncio
from hashlib import shake_256
from importlib.metadata import PackageNotFoundError, version
import json
from pathlib import Path
import ssl
import sys
import time


VERSION = "1.3.0"
ALPN = ["adpi-lab-echo"]
FRAMES = [shake_256(bytes([stream])).digest(4096) for stream in range(4)]


async def family_exchange(host, port, certificate, key, *, client_address=None, progress=None):
    from aioquic.asyncio import connect, serve
    from aioquic.quic.configuration import QuicConfiguration

    def start(operation):
        if progress is not None:
            progress.update(operation=operation, atNs=time.monotonic_ns(), observation="incomplete")

    def complete(**observed):
        if progress is not None:
            progress.update(lastCompleted=progress["operation"], observation="observed", **observed)

    start("configure-tls")
    accepted = []
    server_tasks = set()
    server_conf = QuicConfiguration(is_client=False, alpn_protocols=ALPN, idle_timeout=3,
                                    max_stream_data=8192, max_data=32768)
    server_conf.load_cert_chain(certificate, key)
    client_conf = QuicConfiguration(is_client=True, alpn_protocols=ALPN, idle_timeout=3,
                                    server_name="localhost", verify_mode=ssl.CERT_REQUIRED)
    client_conf.load_verify_locations(cafile=str(certificate))

    half = len(FRAMES[0]) // 2

    async def echo(reader, writer):
        begin = await reader.readexactly(half)
        expected = next((frame for frame in FRAMES if frame.startswith(begin)), None)
        if expected is None or expected in accepted:
            raise ValueError("unexpected QUIC stream request")
        accepted.append(expected)
        writer.write(begin[::-1])
        tail = await reader.readexactly(half)
        if tail != expected[half:] or await reader.read(1):
            raise ValueError("incorrect QUIC stream completion")
        writer.write(tail[::-1])
        writer.write_eof()

    def incoming(reader, writer):
        if len(server_tasks) >= len(FRAMES):
            writer.close()
            return
        server_tasks.add(asyncio.create_task(echo(reader, writer)))

    started = time.monotonic_ns()
    complete()
    async with asyncio.timeout(12):
        start("start-loopback-fixture")
        server = await serve(host, port, configuration=server_conf, stream_handler=incoming)
        complete()
        try:
            start("connect-and-handshake")
            async with connect(*(client_address or (host, port)), configuration=client_conf) as client:
                complete()
                start("submit-stream-prefixes")
                channels = []
                for frame in FRAMES:
                    reader, writer = await client.create_stream()
                    writer.write(frame[:half])
                    channels.append((reader, writer, frame))
                complete(streamsSubmitted=len(channels))
                start("verify-stream-prefixes")
                # Each of the four still-open streams must produce a checked response.
                for index, (reader, _, frame) in enumerate(channels):
                    observed = await reader.readexactly(half)
                    if observed != frame[:half][::-1]:
                        if progress is not None:
                            progress.update(failedStream=index, expectedBytes=half, observedBytes=len(observed))
                        raise ValueError("no independent prefix progress")
                    if progress is not None:
                        progress["prefixesVerified"] = index + 1
                complete()
                start("submit-stream-tails-and-eof")
                for _, writer, frame in channels:
                    writer.write(frame[half:])
                    writer.write_eof()
                complete()
                start("verify-stream-tails-and-eof")
                for index, (reader, _, frame) in enumerate(channels):
                    observed = await reader.readexactly(half)
                    if observed != frame[half:][::-1] or await reader.read(1):
                        if progress is not None:
                            progress.update(failedStream=index, expectedBytes=half, observedBytes=len(observed))
                        raise ValueError("unexpected QUIC stream response")
                    if progress is not None:
                        progress["tailsVerified"] = index + 1
                complete()
                start("await-server-stream-completion")
                await asyncio.gather(*server_tasks)
                complete()
                start("close-client")
            complete()
        finally:
            server.close()
            for task in server_tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*server_tasks, return_exceptions=True)
    if set(accepted) != set(FRAMES):
        raise ValueError("incomplete server QUIC observations")
    return {"family": "IPv6" if ":" in host else "IPv4", "streams": len(accepted), "prefixProgressBeforeCompletion": len(accepted),
            "bytesEachDirection": sum(map(len, accepted)), "wallNs": time.monotonic_ns() - started}


def wheelhouse_ready():
    plan = json.loads(Path(__file__).with_name("quic-wheelhouse.json").read_bytes())
    try:
        return all(version(name) == item["version"] for name, item in plan["wheels"].items())
    except PackageNotFoundError:
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--port", type=int)
    parser.add_argument("--certificate", type=Path)
    parser.add_argument("--key", type=Path)
    args = parser.parse_args()
    try:
        installed = version("aioquic")
    except PackageNotFoundError:
        installed = None
    if args.check:
        print(json.dumps({"required": VERSION, "installed": installed, "loopbackRun": False}))
        return int(not wheelhouse_ready())
    if installed != VERSION:
        parser.error("requires prepared aioquic " + VERSION)
    if not args.port or not 1024 <= args.port <= 65535 or not args.certificate or not args.key:
        parser.error("requires a project test certificate, its key and a dedicated unprivileged port")
    for host in ("127.0.0.1", "::1"):
        print(json.dumps(asyncio.run(family_exchange(host, args.port, args.certificate, args.key))), flush=True)
    return 0


if __name__ == "__main__":
    if "--identity" in sys.argv:
        from host_scenario import main as host_main
        raise SystemExit(host_main(Path(__file__)))
    raise SystemExit(main())
