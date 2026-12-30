"""Bounded DNS experiment using only a synthetic loopback server and the local policy model."""
from dataclasses import dataclass
import ipaddress
import socket
import struct
import time


HEADER = struct.Struct("!6H")
QUESTION = struct.Struct("!2H")
MAX_PACKET = 65535


@dataclass(frozen=True)
class Question:
    transaction: int
    name: str
    kind: int
    dns_class: int


def read_name(packet, offset):
    end = None
    labels, visited = [], set()
    length = 1
    while offset < len(packet):
        if offset in visited:
            raise ValueError("DNS compression loop")
        visited.add(offset)
        size = packet[offset]
        if size & 0xC0 == 0xC0:
            if offset + 1 >= len(packet):
                raise ValueError("truncated DNS pointer")
            where = ((size & 0x3F) << 8) | packet[offset + 1]
            if not HEADER.size <= where < offset:
                raise ValueError("DNS pointer does not refer to an earlier name")
            if end is None:
                end = offset + 2
            offset = where
            continue
        offset += 1
        if size == 0:
            return labels, end if end is not None else offset
        if size > 63 or offset + size > len(packet) or length + 1 + size > 255:
            raise ValueError("invalid DNS label")
        labels.append(packet[offset:offset + size])
        length += 1 + size
        offset += size
    raise ValueError("unterminated DNS name")


def wire_question(packet, *, reply=False):
    if len(packet) < HEADER.size:
        raise ValueError("truncated DNS header")
    transaction, flags, questions, *_ = HEADER.unpack_from(packet)
    if bool(flags & 0x8000) != reply or flags & 0x7800 or questions != 1:
        raise ValueError("expected one standard DNS question")
    labels, end = read_name(packet, HEADER.size)
    if end + QUESTION.size > len(packet):
        raise ValueError("truncated DNS question")
    if any(b"." in label for label in labels):
        raise ValueError("unsupported label for the local hostname policy")
    kind, dns_class = QUESTION.unpack_from(packet, end)
    name = b".".join(labels).decode("ascii").lower()
    return Question(transaction, name, kind, dns_class), flags, end + QUESTION.size


def synthetic_reply(query, *, rcode=0, truncate=False):
    question, flags, end = wire_question(query)
    return (HEADER.pack(question.transaction, 0x8000 | (flags & 0x0100) | (0x0200 if truncate else 0) | rcode,
                        1, 0, 0, 0) + query[HEADER.size:end])


def read_exact(connection, size):
    data = bytearray()
    while len(data) < size:
        fragment = connection.recv(size - len(data))
        if not fragment:
            raise ValueError("incomplete DNS TCP frame")
        data.extend(fragment)
    return bytes(data)


def validate_response(packet, expected):
    actual, flags, offset = wire_question(packet, reply=True)
    if actual != expected:
        raise ValueError("DNS response does not match the outstanding question")
    # A truncated UDP reply can trigger fallback with just a complete question.
    if not flags & 0x0200:
        _, _, _, answers, authorities, additional = HEADER.unpack_from(packet)
        for _ in range(answers + authorities + additional):
            _, offset = read_name(packet, offset)
            if offset + 10 > len(packet):
                raise ValueError("truncated DNS resource header")
            size, = struct.unpack_from("!H", packet, offset + 8)
            offset += 10 + size
            if offset > len(packet):
                raise ValueError("truncated DNS resource data")
        if offset != len(packet):
            raise ValueError("extra bytes after DNS sections")
    return flags


def exchange(packet, endpoint, *, tcp=False, timeout=1.0, cancelled=None):
    """Prove correlation and TCP fallback on local wire traffic. No global resolver is invoked."""
    question, _, _ = wire_question(packet)
    address, port = endpoint
    server = ipaddress.ip_address(address)
    if not server.is_loopback or not 1 <= port <= 65535 or not 0 < timeout <= 4 or len(packet) > MAX_PACKET:
        raise ValueError("research DNS exchange requires a bounded loopback endpoint")
    family = socket.AF_INET6 if server.version == 6 else socket.AF_INET
    deadline = time.monotonic() + timeout

    def remaining():
        if cancelled is not None and cancelled.is_set():
            raise InterruptedError("DNS experiment cancelled")
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("DNS request deadline")
        return left

    if not tcp:
        with socket.socket(family, socket.SOCK_DGRAM) as connection:
            connection.settimeout(remaining())
            connection.connect(endpoint)
            if connection.send(packet) != len(packet):
                raise ValueError("partial DNS datagram")
            while True:
                connection.settimeout(min(remaining(), 0.05) if cancelled is not None else remaining())
                try:
                    response = connection.recv(MAX_PACKET)
                except TimeoutError:
                    continue
                try:
                    flags = validate_response(response, question)
                except ValueError:
                    continue
                remaining()
                if not flags & 0x0200:
                    return response, "udp"
                break

    with socket.socket(family, socket.SOCK_STREAM) as connection:
        connection.settimeout(remaining())
        connection.connect(endpoint)
        connection.settimeout(remaining())
        connection.sendall(struct.pack("!H", len(packet)) + packet)
        # One deadline applies even if some TCP bytes have already arrived.
        def receive(size):
            data = bytearray()
            while len(data) < size:
                connection.settimeout(min(remaining(), 0.05) if cancelled is not None else remaining())
                try:
                    fragment = connection.recv(size - len(data))
                except TimeoutError:
                    continue
                if not fragment:
                    raise ValueError("incomplete DNS TCP frame")
                data.extend(fragment)
            return bytes(data)

        size, = struct.unpack("!H", receive(2))
        response = receive(size)
        if validate_response(response, question) & 0x0200:
            raise ValueError("truncated DNS TCP response")
        remaining()
        return response, "tcp"


def resolve(packet, endpoint, current_index, *, app=None, **options):
    question, _, _ = wire_question(packet)
    index = current_index()
    if index is not None and question.dns_class == 1 and index.lookup(question.name, app).action == "block":
        return synthetic_reply(packet, rcode=5), "local_policy"
    return exchange(packet, endpoint, **options)
