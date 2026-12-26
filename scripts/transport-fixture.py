"""Локальный TCP/UDP echo и фиксированный DNS A-ответ для Android-стенда."""

import argparse
import http.server
import socketserver
import ssl
import struct
import threading
import time
import uuid


QUERY = bytes.fromhex("123401000001000000000000076578616d706c6504746573740000010001")
ANSWER = QUERY[:2] + bytes.fromhex("81800001000100000000") + QUERY[12:]
ANSWER += bytes.fromhex("c00c000100010000003c0004c000022d")
REPEATED_TCP_PREFIX = bytes.fromhex("a72101")
REPEATED_TCP_FRAME_SIZE = 5


def repeated_tcp_slots(frame):
    if len(frame) != REPEATED_TCP_FRAME_SIZE or not frame.startswith(REPEATED_TCP_PREFIX):
        return None
    phase, attempt = frame[3:]
    worker, exchange = divmod(attempt, 16)
    if 1 <= phase <= 12 and 1 <= worker <= 4 and 1 <= exchange <= (1 if phase <= 2 else 3):
        return phase, attempt
    return None


class TcpEcho(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(10)
        frame = bytearray() if getattr(self.server, "observe_repeated_tcp", False) else None
        echoed = 0
        stage = "recv"
        result = "eof"
        try:
            while chunk := self.request.recv(4096):
                if frame is not None:
                    frame.extend(chunk[:REPEATED_TCP_FRAME_SIZE + 1 - len(frame)])
                stage = "sendall"
                self.request.sendall(chunk)
                echoed = min(REPEATED_TCP_FRAME_SIZE, echoed + len(chunk))
                stage = "log"
                print(f"TCP echo: {len(chunk)} bytes", flush=True)
                stage = "recv"
        except OSError as error:
            result = f"{stage}_{type(error).__name__}"
        finally:
            slots = repeated_tcp_slots(frame) if frame is not None else None
            if slots is not None:
                # Наблюдение не меняет чтения, эхо или завершение сокета.
                try:
                    with self.server.repeated_tcp_lock:
                        self.server.repeated_tcp_socket += 1
                        socket_id = self.server.repeated_tcp_socket
                    print(f"Repeated TCP host: phaseSlot={slots[0]} attemptSlot={slots[1]} "
                          f"socket={socket_id} echoed={echoed} result={result}", flush=True)
                except OSError:
                    pass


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
        self.download = threading.local()
        super().__init__(address, LongTcpFixture)

    def verify_request(self, request, client_address):
        with self.counter_lock:
            self.accepted += 1
        return True

    def process_request_thread(self, request, client_address):
        super().process_request_thread(request, client_address)
        facts = getattr(self.download, "facts", None)
        if facts is not None:
            # The base method shuts down and closes the socket before returning.
            stage, result, last_written, error_type, error_number, started, ended = facts
            try:
                print(f"Long TCP download fixture: command=D stage={stage} result={result} "
                      f"lastWritten={last_written} error={error_type} errno={error_number} "
                      f"startedMonotonicMs={int(started * 1000)} "
                      f"endedMonotonicMs={int(ended * 1000)}", flush=True)
            except (OSError, ValueError):
                pass


class LongTcpFixture(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(85)
        try:
            mode = self.rfile.read(1)
            if mode == b"D":
                tick = time.monotonic()
                started = tick
                last_written = -1
                stage = "pace"
                result = "interrupted"
                error_type = "none"
                error_number = None
                try:
                    for sample in range(281):
                        stage = "pace"
                        time.sleep(max(0, tick - time.monotonic()))
                        stage = "write"
                        self.wfile.write(struct.pack("!I", sample))
                        last_written = sample
                        tick += .25
                    stage = "complete"
                    result = "ok"
                except OSError as error:
                    result = "error"
                    error_type = type(error).__name__
                    error_number = error.errno
                    raise
                finally:
                    self.server.download.facts = (
                        stage, result, last_written, error_type, error_number, started, time.monotonic(),
                    )
            elif mode == b"U":
                expected = b"".join(struct.pack("!I", sample) for sample in range(281))
                data = self.rfile.read(len(expected))
                self.wfile.write(b"OK" if data == expected else b"NO")
            elif mode == b"S":
                nonce = self.rfile.read(16)
                if len(nonce) != 16:
                    return
                key = str(uuid.UUID(bytes=nonce))
                peer_port = self.client_address[1]
                sent = self.wfile.write(nonce)
                print(f"S1_PEER nonce={key} peerPort={peer_port} received=16 sent={sent}", flush=True)
                try:
                    end = "eof" if not self.rfile.read(1) else "extra-data"
                except ConnectionResetError:
                    end = "reset"
                except OSError:
                    end = "unknown"
                print(f"S1_PEER_END nonce={key} peerPort={peer_port} result={end}", flush=True)
            elif mode == b"I":
                self.wfile.write(b"I")
                self.rfile.read(1)
        except OSError:
            pass


class FixtureCounter(socketserver.BaseRequestHandler):
    def handle(self):
        source = self.server.long_tcp
        with source.counter_lock:
            accepted = source.accepted
        self.request.sendall(struct.pack("!I", accepted))


def start_https(address, cert, key):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server = http.server.ThreadingHTTPServer((address, 39054), HttpsFixture)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    return server


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--https-certificate")
    parser.add_argument("--https-key")
    parser.add_argument("--extended", action="store_true")
    args = parser.parse_args()
    if bool(args.https_certificate) != bool(args.https_key):
        parser.error("Для HTTPS укажите сертификат и ключ.")
    address = args.bind
    with (
        socketserver.ThreadingTCPServer((address, 39052), TcpEcho) as tcp,
        socketserver.UDPServer((address, 39052), UdpEcho) as udp,
        socketserver.UDPServer((address, 39053), DnsFixture) as dns,
    ):
        tcp.observe_repeated_tcp = args.extended
        tcp.repeated_tcp_lock = threading.Lock()
        tcp.repeated_tcp_socket = 0
        servers = [tcp, udp]
        if args.https_certificate:
            servers.append(start_https(address, args.https_certificate, args.https_key))
        if args.extended:
            servers.append(LongTcpServer((address, 39055)))
            counter = socketserver.ThreadingTCPServer((address, 39057), FixtureCounter)
            counter.long_tcp = servers[-1]
            servers.append(counter)
        try:
            for server in servers:
                if server is not dns:
                    threading.Thread(target=server.serve_forever, daemon=True).start()
            print("ready", flush=True)
            dns.serve_forever()
        finally:
            for server in servers[3:]:
                server.server_close()


if __name__ == "__main__":
    main()
