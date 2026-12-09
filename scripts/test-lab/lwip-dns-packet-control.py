
"""Exercise the explicit lwIP DNS profile on a synthetic packet fd, without TUN."""
import argparse
import json
import os
from pathlib import Path
import socket
import struct
import subprocess

import hev_tun as hev


association = hev.load_script("dns_packet_peer", hev.HERE / "lwip-association-control.py")


def exchange(executable, family):
    number = 4 if family == socket.AF_INET else 6
    reader, writer = os.pipe()
    left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
    with left, right, os.fdopen(reader, "rb") as control, os.fdopen(writer, "wb", buffering=0) as stop, \
            socket.socket(type=socket.SOCK_DGRAM) as fixture, socket.socket() as listener:
        left.settimeout(4)
        for peer in (fixture, listener):
            peer.bind(("127.0.0.1", 0))
            peer.settimeout(4)
        listener.listen(1)
        wire = association.PacketPeer(left, family)
        command = [str(executable), str(right.fileno()), str(control.fileno()),
                   str(listener.getsockname()[1]), str(fixture.getsockname()[1]), str(number), "--dns"]
        child = subprocess.Popen(command, pass_fds=(right.fileno(), control.fileno()),
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        try:
            rows = []
            for client_port, (request, response) in enumerate(hev.DNS_VECTORS, 42000):
                wire.udp(client_port, request, target_port=53)
                received, address = fixture.recvfrom(65535)
                checked_request = hev.native.verify_payload(received, request)
                fixture.sendto(response, address)
                protocol, returned_port, body = wire.receive(source_port=53)
                if (protocol, returned_port, int.from_bytes(body[4:6], "big")) != (17, client_port, len(body)):
                    raise ValueError("unexpected DNS response UDP identity")
                rows.append({"query": checked_request, "answer": hev.native.verify_payload(body[8:], response)})
            wire.udp(42000, hev.DNS_VECTORS[0][0])
            hev.native.require_udp_quiet(fixture)
            stop.write(b"q")
            receipt = child.communicate(timeout=4)[0].decode("ascii").strip()
            if child.returncode != 0 or not receipt.startswith(
                    "stopObserved=1 netifRemoved=1 externalFdRetained=1 "):
                raise ValueError("DNS component stop or release is unconfirmed")
            return {"family": number, "virtualDestinationPort": 53, "exchanges": rows,
                    "defaultPortNotForwarded": True, "exitCode": child.returncode, "cleanup": receipt}
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate(timeout=4)
            child.stdout.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    args = parser.parse_args()
    executable = args.executable.resolve(strict=True)
    for family in (socket.AF_INET, socket.AF_INET6):
        print(json.dumps(exchange(executable, family)), flush=True)


if __name__ == "__main__":
    main()
