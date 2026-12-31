"""Локальный TCP/UDP echo и фиксированный DNS A-ответ для Android-стенда."""

import argparse
from contextlib import ExitStack, contextmanager, nullcontext
from ipaddress import IPv4Address
import http.server
import itertools
import json
import os
import errno
import selectors
import signal
import socketserver
import ssl
import struct
import sys
import threading
import time
import uuid
from pathlib import Path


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
        # В переносимую диагностику не попадают адрес, нагрузка и текст исключения.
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


def record_tcp_read_fixture(attempt, connection, fields):
    if not 0 < connection <= 9_223_372_036_854_775_807:
        return
    try:
        with OBSERVATION_LOCK:
            sys.stdout.write(f"TCP_READ_FIXTURE attempt={attempt} connection={connection} {fields}\n")
            sys.stdout.flush()
    except Exception:
        # Отказ вывода метки не меняет прежний исход обработчика.
        pass


def record_tcp_read_terminal(attempt, observation, failure, eof):
    sent = observation.sent
    reply = "complete" if sent == 5 else "partial" if sent else "none"
    if failure is None:
        outcome = "eof" if eof else "other"
    elif isinstance(failure, TimeoutError):
        outcome = "timeout"
    elif isinstance(failure, ConnectionResetError):
        outcome = "reset"
    else:
        outcome = "io"
    record_tcp_read_fixture(attempt, observation.connection, f"reply={reply} outcome={outcome}")


class TcpEcho(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(10)
        observation = TcpObservation("echo", getattr(self.server, "trace_attempt", None))
        prefix = bytearray() if getattr(self.server, "observe_tcp_reads", False) else None
        attempt = None
        invalid = False
        failure = None
        eof = False
        try:
            while chunk := self.request.recv(4096):
                observation.read(chunk)
                if prefix is not None and len(prefix) < 5:
                    prefix.extend(chunk[:5 - len(prefix)])
                    if len(prefix) == 5 and prefix[:4] == b"TCR1" and prefix[4] < 128:
                        attempt = prefix[4]
                        record_tcp_read_fixture(attempt, observation.connection, "phase=request")
                if attempt is not None and not invalid and observation.received > 5:
                    invalid = True
                    record_tcp_read_fixture(attempt, observation.connection, "phase=invalid")
                self.request.sendall(chunk)
                observation.sent += len(chunk)
                if attempt is not None and not invalid and observation.sent == 5:
                    record_tcp_read_fixture(attempt, observation.connection, "phase=reply")
                print(f"TCP echo: {len(chunk)} bytes", flush=True)
            eof = True
        except OSError as error:
            failure = error
        finally:
            observation.record("finish", failure)
            if attempt is not None and not invalid:
                record_tcp_read_terminal(attempt, observation, failure, eof)


class UdpReplyEvidence:
    def __init__(self, kind):
        self.kind = kind
        self.seen = set()

    def record(self, outcome):
        # Каждый UDPServer обрабатывает запросы последовательно. Одной записи
        # каждого исхода на сервер достаточно для наблюдения за весь запуск.
        if outcome in self.seen:
            return
        self.seen.add(outcome)
        try:
            print(f"UDP_REPLY kind={self.kind} outcome={outcome} sameExchange=UNKNOWN", flush=True)
        except Exception:
            # Отказ вывода не должен менять результат sendto.
            pass


def send_udp_reply(handler, sock, reply):
    evidence = getattr(handler.server, "udp_reply_evidence", None)
    try:
        sent = sock.sendto(reply, handler.client_address)
    except OSError:
        if evidence is not None:
            evidence.record("SEND_ERROR")
        raise
    if evidence is not None and sent == len(reply):
        evidence.record("OS_ACCEPTED")


class UdpEcho(socketserver.BaseRequestHandler):
    def handle(self):
        data, sock = self.request
        if data == b"adaptive-udp-large":
            data = bytes(index % 256 for index in range(1400))
        send_udp_reply(self, sock, data)
        print(f"UDP echo: {len(data)} bytes", flush=True)


class DnsFixture(socketserver.BaseRequestHandler):
    def handle(self):
        data, sock = self.request
        if data == QUERY:
            send_udp_reply(self, sock, ANSWER)
            print(f"DNS/UDP: {len(data)}/{len(ANSWER)} bytes", flush=True)
            return
        expected_ids = getattr(self.server, "repeated_exchange_ids", None)
        if expected_ids is None or len(data) != len(QUERY) or data[2:] != QUERY[2:]:
            return
        transaction = int.from_bytes(data[:2], "big")
        if transaction in expected_ids:
            send_udp_reply(self, sock, data[:2] + ANSWER[2:])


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

    def __init__(self, address, counted_with=None, *, observe_download=False):
        self.accepted = 0
        self.download = threading.local() if observe_download else None
        self.d01_peer_evidence = None
        self.counter_lock = threading.Lock()
        self.counted_with = self if counted_with is None else counted_with
        super().__init__(address, LongTcpFixture)

    def verify_request(self, request, client_address):
        with self.counted_with.counter_lock:
            self.counted_with.accepted += 1
        return True


    def process_request_thread(self, request, client_address):
        super().process_request_thread(request, client_address)
        facts = getattr(self.download, "facts", None)
        if facts is None:
            return
        del self.download.facts
        stage, outcome, written, elapsed_ms = facts
        try:
            with OBSERVATION_LOCK:
                print(f"TCP_DOWNLOAD_FIXTURE stage={stage} outcome={outcome} "
                      f"written={written} elapsedMs={elapsed_ms}", flush=True)
        except Exception:
            pass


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
                started = tick
                stage = "pace"
                outcome = "interrupted"
                try:
                    for sample in range(281):
                        stage = "pace"
                        time.sleep(max(0, tick - time.monotonic()))
                        stage = "write"
                        write(struct.pack("!I", sample))
                        tick += .25
                    stage = "complete"
                    outcome = "ok"
                except OSError as error:
                    if isinstance(error, TimeoutError):
                        outcome = "timeout"
                    elif isinstance(error, ConnectionResetError):
                        outcome = "reset"
                    elif isinstance(error, BrokenPipeError):
                        outcome = "brokenPipe"
                    else:
                        outcome = "io"
                    raise
                finally:
                    if self.server.download is not None:
                        # Count only complete write calls. Local writes do not prove peer delivery.
                        elapsed_ms = int((time.monotonic() - started) * 1000)
                        self.server.download.facts = (stage, outcome, observation.sent // 4, elapsed_ms)
            elif mode == b"U":
                expected = b"".join(struct.pack("!I", sample) for sample in range(281))
                data = bytearray()
                while len(data) < len(expected):
                    # read1 отдаёт буфер до следующего чтения, которое может завершиться ошибкой.
                    chunk = self.rfile.read1(len(expected) - len(data))
                    if not chunk:
                        break
                    observation.read(chunk)
                    data.extend(chunk)
                write(b"OK" if data == expected else b"NO")
            elif mode == b"S" and self.server.d01_peer_evidence is not None:
                nonce = self.rfile.read(16)
                observation.read(nonce)
                if len(nonce) != 16:
                    return
                write(nonce)
                key = uuid.UUID(bytes=nonce)
                peer_port = self.client_address[1]
                with OBSERVATION_LOCK:
                    print(f"S1_PEER nonce={key} peerPort={peer_port} received=16 sent=16",
                          file=self.server.d01_peer_evidence, flush=True)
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
        # Reviewed standalone mode keeps the bounded server-first handshake.
        wait_for_disconnect = not getattr(self.server, "close_counter_immediately", False)
        if wait_for_disconnect:
            self.request.settimeout(4)
        self.request.sendall(struct.pack("!I", accepted))
        if wait_for_disconnect:
            try:
                self.request.recv(1)
            except TimeoutError:
                pass


def start_https(address, cert, key):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server = http.server.ThreadingHTTPServer((address, 39054), HttpsFixture)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    return server


def start_held_tcp(address, counted_with, dynamic):
    if not dynamic:
        return LongTcpServer((address, 39058), counted_with=counted_with)
    for _ in range(8):
        server = LongTcpServer((address, 0), counted_with=counted_with)
        if server.server_address[1] not in range(39052, 39059):
            return server
        server.server_close()
    raise OSError("Ядро не выделило свободный от резервирования порт held TCP.")


def start_fixture_counter(address, *, dynamic):
    if not dynamic:
        return socketserver.ThreadingTCPServer((address, 39057), FixtureCounter)
    for _ in range(8):
        server = bind_server(socketserver.ThreadingTCPServer, address, 0, FixtureCounter)
        if server.server_address[1] not in range(39052, 39059):
            return server
        server.server_close()
    raise OSError("Ядро не выделило свободный от резервирования порт счётчика.")


def write_fixture_port(path, port):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(f"{port}\n".encode("ascii"))


BLOCKED_CONNECT_PORT = 39056
SCOPE_PORTS = ((39188, 39189, 39190), (39191, 39192, 39193))


def bind_server(factory, address, port, *args, **kwargs):
    try:
        return factory((address, port), *args, **kwargs)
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


def start_reviewed_https(address, cert, key, *, port=39054):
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
                start(start_reviewed_https(args.bind, args.https_certificate, args.https_key, port=tls))

        add_probes(39052, 39053, 39054)
        if args.scope_probes:
            for ports in SCOPE_PORTS:
                add_probes(*ports)
        if args.trace_tcp:
            lifetime.enter_context(traced_echo_ports(args.bind))
        counter_port = None
        if args.extended:
            long_tcp = start(bind_server(LongTcpServer, args.bind, 39055, observe_download=True))
            counter = start(start_fixture_counter(args.bind, dynamic=True))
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
    parser.add_argument("--held-tcp-port-file")
    parser.add_argument("--counter-port-file")
    parser.add_argument("--repeated-origin", action="store_true")
    parser.add_argument("--d01-peer-evidence", type=Path)
    parser.add_argument("--trace-tcp", action="store_true")
    parser.add_argument("--scope-probes", action="store_true")
    parser.add_argument("--confirm-basic-release", action="store_true")
    args = parser.parse_args()
    if bool(args.https_certificate) != bool(args.https_key):
        parser.error("Для HTTPS укажите сертификат и ключ.")
    if args.held_tcp_port_file is not None and not args.extended:
        parser.error("--held-tcp-port-file требует --extended.")
    if args.counter_port_file is not None and (not args.extended or args.bind != "127.0.0.1"
            or args.counter_port_file == args.held_tcp_port_file):
        parser.error("--counter-port-file requires Extended IPv4 loopback and its own file")
    if args.repeated_origin and (not args.extended or args.d01_peer_evidence is not None):
        parser.error("--repeated-origin requires Extended without D01 evidence")
    if args.d01_peer_evidence is not None and args.extended:
        parser.error("--d01-peer-evidence is incompatible with --extended")
    if args.scope_probes and (args.bind != "127.0.0.1" or not args.https_certificate or not args.trace_tcp):
        parser.error("Проверкам UID нужны IPv4 loopback, TLS и отдельная TCP-трасса.")
    if args.peer is not None and (args.trace_tcp or args.scope_probes or args.extended or args.https_certificate):
        parser.error("--peer применяется только к базовой фикстуре C-1.")
    if args.confirm_basic_release and (
        args.bind != "127.0.0.1" or not args.https_certificate or args.peer is not None
        or args.extended or args.scope_probes or args.trace_tcp or args.d01_peer_evidence is not None
        or args.repeated_origin or args.held_tcp_port_file is not None
    ):
        parser.error("--confirm-basic-release requires the dedicated TLS Basic fixture on loopback")
    if args.peer is not None or args.trace_tcp or args.scope_probes or args.confirm_basic_release:
        if (args.repeated_origin or args.d01_peer_evidence is not None or args.held_tcp_port_file is not None
                or args.counter_port_file is not None):
            parser.error("Параметры 1Б несовместимы с D01, origin и held TCP в одном сеансе.")
        stopped = threading.Event()
        signal.signal(signal.SIGTERM, lambda *_: stopped.set())
        serve_fixture(args, stopped)
        return
    address = args.bind
    d01_evidence = nullcontext() if args.d01_peer_evidence is None else args.d01_peer_evidence.open("x", encoding="ascii")
    with (
        d01_evidence as d01_peer_evidence,
        socketserver.ThreadingTCPServer((address, 39052), TcpEcho) as tcp,
        socketserver.UDPServer((address, 39052), UdpEcho) as udp,
        socketserver.UDPServer((address, 39053), DnsFixture) as dns,
        ExitStack() as listeners,
    ):
        tcp.observe_tcp_reads = args.extended
        if args.repeated_origin:
            dns.repeated_exchange_ids = range(128)
        servers = [tcp, udp]
        if args.https_certificate:
            servers.append(listeners.enter_context(start_https(address, args.https_certificate, args.https_key)))
        if args.extended or d01_peer_evidence is not None:
            long_tcp = listeners.enter_context(LongTcpServer((address, 39055), observe_download=args.extended))
            long_tcp.d01_peer_evidence = d01_peer_evidence
            servers.append(long_tcp)
        if args.extended:
            udp.udp_reply_evidence = UdpReplyEvidence("UDP_ECHO")
            dns.udp_reply_evidence = UdpReplyEvidence("DNS_UDP")
            held_tcp = listeners.enter_context(
                start_held_tcp(address, long_tcp, dynamic=args.held_tcp_port_file is not None)
            )
            counter = listeners.enter_context(start_fixture_counter(address, dynamic=args.counter_port_file is not None))
            counter.long_tcp = long_tcp
            servers.extend((held_tcp, counter))
            counter.close_counter_immediately = True
        for server in servers:
            threading.Thread(target=server.serve_forever, daemon=True).start()
        if args.held_tcp_port_file is not None:
            write_fixture_port(args.held_tcp_port_file, held_tcp.server_address[1])
        if args.counter_port_file is not None:
            write_fixture_port(args.counter_port_file, counter.server_address[1])
        print("ready", flush=True)
        dns.serve_forever()


if __name__ == "__main__":
    main()
