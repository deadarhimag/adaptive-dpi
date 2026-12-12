"""Принимающая сторона одного синтетического TCP-обмена C-1."""
import argparse
import hashlib
import hmac
import ipaddress
import json
from pathlib import Path
import re
import socket
import time

PORT = 39061
PAYLOAD = bytes((1, 2, 3, 4, 97))
def permitted_interface(ip):
    # Префиксы RFC 1918 по первому и второму октету; loopback — для автономного стенда.
    first, second, _, _ = ip.packed
    return ip.is_loopback or first == 10 or first == 172 and 16 <= second <= 31 or (first, second) == (192, 168)


def serve_exchange(connection, expected=PAYLOAD):
    data = b""
    while len(data) < len(expected):
        fragment = connection.recv(len(expected) - len(data))
        if not fragment:
            break
        data += fragment
    if data != expected:
        return {"matched": False, "rx": len(data), "tx": 0, "eof": False}
    connection.sendall(expected)
    extra = connection.recv(1)
    return {"matched": not extra, "rx": len(data) + len(extra), "tx": len(expected), "eof": not extra}


def receive(address, key_path, output, stop_file, seconds):
    ip = ipaddress.IPv4Address(address)
    if not permitted_interface(ip):
        raise ValueError("Требуется адрес интерфейса изолированной LAN")
    key_hex = key_path.read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[a-f0-9]{64}", key_hex):
        raise ValueError("Ожидается локальный ключ из 32 байт в lowercase hex")
    if stop_file.exists() or output == stop_file:
        raise ValueError("Требуется новая квитанция и новый путь сигнала Stop")
    key = bytes.fromhex(key_hex)
    deadline = time.monotonic() + seconds
    with output.open("x", encoding="utf-8", newline="\n") as log, socket.socket() as listener:
        def emit(event, **fields):
            log.write(json.dumps({"event": event, "timeNs": time.monotonic_ns(), **fields}) + "\n")
            log.flush()

        listener.bind((str(ip), PORT))
        listener.listen(4)
        listener.settimeout(.2)
        emit("ready", port=PORT)
        count = 0
        while time.monotonic() < deadline:
            try:
                connection, peer = listener.accept()
            except socket.timeout:
                if stop_file.is_file():
                    emit("stopped", accepts=count)
                    return
                continue
            with connection:
                count += 1
                fingerprint = hmac.new(key, f"{peer[0]}:{peer[1]}".encode("ascii"), hashlib.sha256).hexdigest()
                emit("start", connection=count, fingerprint=fingerprint)
                connection.settimeout(8)
                try:
                    fields = serve_exchange(connection)
                except OSError as error:
                    emit("error", connection=count, category=type(error).__name__)
                else:
                    emit("end", connection=count, fingerprint=fingerprint, **fields)
        emit("expired", accepts=count)
        raise TimeoutError("Не получен сигнал штатного завершения")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--address", required=True)
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--stop-file", type=Path, required=True)
    parser.add_argument("--seconds", type=int, default=180, choices=range(30, 601), metavar="30..600")
    args = parser.parse_args()
    receive(args.address, args.key_file, args.output, args.stop_file, args.seconds)


if __name__ == "__main__":
    main()
