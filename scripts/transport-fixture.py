"""Локальный TCP/UDP echo и фиксированный DNS A-ответ для Android-стенда."""

import argparse
from ipaddress import IPv4Address
import errno
from contextlib import ExitStack, contextmanager
import http.server
import itertools
import json
from pathlib import Path
import signal
import selectors
import socketserver
import ssl
import struct
import threading
import time


QUERY = bytes.fromhex("123401000001000000000000076578616d706c6504746573740000010001")
ANSWER = QUERY[:2] + bytes.fromhex("81800001000100000000") + QUERY[12:]
ANSWER += bytes.fromhex("c00c000100010000003c0004c000022d")


CONNECTIONS = itertools.count(1)
OBSERVATION_LOCK = threading.Lock()
TRACE_PORT = 39060
TRACE_COUNT = 128


class TcpObservation:
    def __init__(self, fixture, attempt=None):
        self.fixture = fixture
        self.attempt = attempt
        self.received = self.payload_received = self.sent = 0
        with OBSERVATION_LOCK:
            self.connection = next(CONNECTIONS)
        self.record("handler-start")

    def record(self, event, error=None):
        # Keep address, payload, and exception text out of portable diagnostics.
        with OBSERVATION_LOCK:
            print("TCP_EVENT " + json.dumps({
                "fixture": self.fixture, "connection": self.connection,
                **({} if self.attempt is None else {"attempt": self.attempt}),
                "event": event, "monotonicNs": time.monotonic_ns(),
                "received": self.received, "payloadReceived": self.payload_received, "sent": self.sent,
                "error": type(error).__name__ if error else None,
                "errno": error.errno if error else None,
            }, separators=(",", ":")), flush=True)

    def read(self, data, *, command=False):
        if not data:
            return
        self.received += len(data)
        if command:
            self.record("command-read")
            return
        first = self.payload_received == 0
        self.payload_received += len(data)
        if first:
            self.record("payload-start" if self.fixture == "long" else "first-read")


class TcpEcho(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(10)
        observation = TcpObservation("echo", getattr(self.server, "trace_attempt", None))
        failure = None
        try:
            while chunk := self.request.recv(4096):
                observation.read(chunk)
                self.request.sendall(chunk)
                observation.sent += len(chunk)
                print(f"TCP echo: {len(chunk)} bytes", flush=True)
        except OSError as error:
            failure = error
        finally:
            observation.record("finish", failure)


@contextmanager
def traced_echo_ports(address, ports=range(TRACE_PORT, TRACE_PORT + TRACE_COUNT)):
    if address != "127.0.0.1":
        raise ValueError("traced TCP fixtures require IPv4 loopback")
    with ExitStack() as lifetime, selectors.DefaultSelector() as selector:
        for attempt, port in enumerate(ports):
            server = lifetime.enter_context(bind_server(socketserver.ThreadingTCPServer, address, port, TcpEcho))
            server.daemon_threads = True
            server.timeout = 0
            server.trace_attempt = attempt
            selector.register(server, selectors.EVENT_READ, server)
        bound = tuple(key.fileobj.server_address[1] for key in selector.get_map().values())
        stopped = threading.Event()

        def dispatch():
            while not stopped.is_set():
                for selected, _ in selector.select(timeout=0.1):
                    selected.data.handle_request()

        thread = threading.Thread(target=dispatch, daemon=True)
        thread.start()
        try:
            yield bound
        finally:
            stopped.set()
            thread.join(2)
            if thread.is_alive():
                raise RuntimeError("trace fixture selector did not stop")


class UdpEcho(socketserver.BaseRequestHandler):
    def handle(self):
        data, sock = self.request
        if data == b"adaptive-udp-large":
            data = bytes(index % 256 for index in range(1400))
        sock.sendto(data, self.client_address)
        print(f"UDP echo: {len(data)} bytes", flush=True)


class DnsFixture(socketserver.BaseRequestHandler):
    def handle(self):
        data, sock = self.request
        if data == QUERY:
            sock.sendto(ANSWER, self.client_address)
            print(f"DNS/UDP: {len(data)}/{len(ANSWER)} bytes", flush=True)


class HttpsFixture(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/probe":
            self.send_error(404)
            return
        body = b"adaptive-tun-https\n"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        print("HTTPS fixture: expected response sent", flush=True)

    def log_message(self, *_args):
        pass


class LongTcpServer(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, address):
        self.accepted = 0
        self.counter_lock = threading.Lock()
        super().__init__(address, LongTcpFixture)

    def verify_request(self, request, client_address):
        with self.counter_lock:
            self.accepted += 1
        return True


class LongTcpFixture(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(85)
        observation = TcpObservation("long")
        failure = None

        def write(data):
            self.wfile.write(data)
            observation.sent += len(data)

        try:
            mode = self.rfile.read(1)
            observation.read(mode, command=True)
            if mode == b"D":
                tick = time.monotonic()
                for sample in range(281):
                    time.sleep(max(0, tick - time.monotonic()))
                    write(struct.pack("!I", sample))
                    tick += .25
            elif mode == b"U":
                expected = b"".join(struct.pack("!I", sample) for sample in range(281))
                data = bytearray()
                while len(data) < len(expected):
                    # read1 returns buffered bytes before another socket read can fail.
                    chunk = self.rfile.read1(len(expected) - len(data))
                    if not chunk:
                        break
                    observation.read(chunk)
                    data.extend(chunk)
                write(b"OK" if data == expected else b"NO")
            elif mode == b"I":
                write(b"I")
                observation.read(self.rfile.read(1))
        except OSError as error:
            failure = error
        finally:
            observation.record("finish", failure)


class FixtureCounter(socketserver.BaseRequestHandler):
    def handle(self):
        source = self.server.long_tcp
        with source.counter_lock:
            accepted = source.accepted
        self.request.settimeout(4)
        self.request.sendall(struct.pack("!I", accepted))
        # У счётчика сервер отправляет первым. Дождаться закрытия клиента, чтобы AVD получил ответ до закрытия сервера.
        try:
            self.request.recv(1)
        except TimeoutError:
            pass


BLOCKED_CONNECT_PORT = 39056
SCOPE_PORTS = ((39188, 39189, 39190), (39191, 39192, 39193))


def bind_server(factory, address, port, *args):
    try:
        return factory((address, port), *args)
    except OSError as error:
        if error.errno in {errno.EADDRINUSE, 10048}:
            states = {}
            for protocol in ("tcp", "tcp6", "udp", "udp6"):
                try:
                    rows = Path(f"/proc/net/{protocol}").read_text().splitlines()[1:]
                except OSError:
                    states[protocol] = None
                else:
                    states[protocol] = sorted(
                        line.split()[3] for line in rows
                        if int(line.split()[1].rsplit(":", 1)[1], 16) == port
                    )
            print("BIND_CONFLICT " + json.dumps({"port": port, "localSocketStates": states}), flush=True)
        raise


class HostedHttpsFixture(HttpsFixture):
    def setup(self):
        self.request.settimeout(10)
        super().setup()


def start_https(address, cert, key, *, port=39054):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    with ExitStack() as lifetime:
        server = lifetime.enter_context(bind_server(http.server.ThreadingHTTPServer, address, port, HostedHttpsFixture))
        server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
        lifetime.pop_all()
        return server


@contextmanager
def servers_for(args):
    with ExitStack() as lifetime:
        servers = []

        def start(server):
            lifetime.enter_context(server)
            peer = getattr(args, "peer", None)
            if peer is not None:
                server.verify_request = lambda request, client: client[0] == peer
            servers.append(server)
            return server

        def add_probes(echo, dns, tls):
            start(bind_server(socketserver.ThreadingTCPServer, args.bind, echo, TcpEcho))
            start(bind_server(socketserver.UDPServer, args.bind, echo, UdpEcho))
            start(bind_server(socketserver.UDPServer, args.bind, dns, DnsFixture))
            if args.https_certificate:
                start(start_https(args.bind, args.https_certificate, args.https_key, port=tls))

        add_probes(39052, 39053, 39054)
        if args.scope_probes:
            for ports in SCOPE_PORTS:
                add_probes(*ports)
        if args.trace_tcp:
            lifetime.enter_context(traced_echo_ports(args.bind))
        counter_port = None
        if args.extended:
            long_tcp = start(bind_server(LongTcpServer, args.bind, 39055))
            counter = start(bind_server(socketserver.ThreadingTCPServer, args.bind, 0, FixtureCounter))
            counter.long_tcp = long_tcp
            counter_port = counter.server_address[1]
            if counter_port == BLOCKED_CONNECT_PORT:
                raise RuntimeError("counter port conflicts with reserved blocked SYN target")
        yield servers, counter_port


def serve_fixture(args, stopped):
    try:
        with servers_for(args) as (servers, counter_port):
            with selectors.DefaultSelector() as selector:
                for server in servers:
                    if isinstance(server, socketserver.ThreadingMixIn):
                        server.daemon_threads = True
                    server.timeout = 0
                    selector.register(server, selectors.EVENT_READ, server)
                if not stopped.is_set():
                    if counter_port is not None:
                        print(f"COUNTER_PORT {counter_port}", flush=True)
                    print("ready", flush=True)
                while not stopped.is_set():
                    for selected, _ in selector.select(timeout=0.1):
                        selected.data.handle_request()
    except Exception:
        print("FIXTURE_RELEASE failed-start-or-io", flush=True)
        raise
    print("FIXTURE_RELEASE closed", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--peer", type=lambda value: str(IPv4Address(value)))
    parser.add_argument("--https-certificate")
    parser.add_argument("--https-key")
    parser.add_argument("--extended", action="store_true")
    parser.add_argument("--trace-tcp", action="store_true")
    parser.add_argument("--scope-probes", action="store_true")
    args = parser.parse_args()
    if args.peer and (args.trace_tcp or args.scope_probes or args.extended or args.https_certificate or args.https_key):
        parser.error("--peer применяется только к базовой фикстуре C-1.")
    if bool(args.https_certificate) != bool(args.https_key):
        parser.error("Для HTTPS укажите сертификат и ключ.")
    if args.scope_probes and (args.bind != "127.0.0.1" or not args.https_certificate):
        parser.error("Проверкам UID нужны IPv4 loopback и TLS.")
    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    serve_fixture(args, stopped)


if __name__ == "__main__":
    main()
