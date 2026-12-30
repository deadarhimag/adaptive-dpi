"""Verify the Android D01 receipts. Only a fixed result leaves the private input directory."""

import argparse
import re
from pathlib import Path


UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
PID = r"[1-9][0-9]{0,9}"
PORT = r"[1-9][0-9]{0,4}"
ANDROID_RECORDS = (
    ("echo", re.compile(
        rf"I/ExtendedTunTest\(\s*(?P<pid>{PID})\): D01_OWNED_ECHO "
        rf"session=(?P<session>{UUID}) nonce=(?P<nonce>{UUID}) outboundLocalPort=(?P<port>{PORT}) binding=outboundWrite"
    )),
    ("held", re.compile(
        rf"I/ExtendedTunTest\(\s*(?P<pid>{PID})\): D01_RETRY_HELD "
        rf"session=(?P<session>{UUID}) outboundLocalPort=(?P<port>{PORT}) attempts=2"
    )),
    ("terminal", re.compile(
        rf"I/RelayWaitDiag\(\s*(?P<pid>{PID})\): S1_TERMINAL_V1 "
        rf"owner=(?P<owner>{UUID}):(?P<owned_session>{UUID}) session=(?P<session>{UUID}) terminal=true "
        r"cleanupFailed=false pendingMask=0 socketConfirmed=true nativeReleased=true "
        r"tunClosed=true active=0 pending=0"
    )),
    ("next", re.compile(
        rf"I/ExtendedTunTest\(\s*(?P<pid>{PID})\): D01_NEXT_EXCHANGE "
        rf"previous=(?P<previous>{UUID}) session=(?P<session>{UUID})"
    )),
)
PEER_RECORD = re.compile(rf"S1_PEER nonce=(?P<nonce>{UUID}) peerPort=(?P<port>{PORT}) received=16 sent=16")


def read_records(path):
    with path.open("rb") as stream:
        raw = stream.read(4097)
    if len(raw) > 4096 or not raw.endswith(b"\n"):
        raise ValueError("unavailable")
    return raw[:-1].decode("ascii").split("\n")


def verify(android, fixture, expected_pid):
    if len(android) != 5 or len(fixture) != 2:
        return False

    kinds = ("echo", "held", "terminal", "echo", "next")
    patterns = dict(ANDROID_RECORDS)
    ordered = [patterns[kind].fullmatch(line) for kind, line in zip(kinds, android)]
    peers = [PEER_RECORD.fullmatch(line) for line in fixture]
    if any(match is None for match in ordered + peers):
        return False

    first, held, terminal, second, next_start = ordered
    a, b = first["session"], second["session"]
    if (
        {record["pid"] for record in ordered} != {expected_pid}
        or a == b
        or first["nonce"] == second["nonce"]
        or held["session"] != a
        or terminal["session"] != a
        or terminal["owned_session"] != a
        or next_start["previous"] != a
        or next_start["session"] != b
        or held["port"] != first["port"]
    ):
        return False

    peers_by_nonce = {peer["nonce"]: peer for peer in peers}
    if peers_by_nonce.keys() != {first["nonce"], second["nonce"]}:
        return False

    for echo in (first, second):
        peer = peers_by_nonce[echo["nonce"]]
        if max(int(echo["port"]), int(peer["port"])) > 65535:
            return False
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("android", type=Path)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--expected-pid", required=True)
    paths = parser.parse_args()
    try:
        passed = verify(read_records(paths.android), read_records(paths.fixture), paths.expected_pid)
    except (OSError, UnicodeError, ValueError):
        passed = False

    print('{"d01StopStart":"pass"}' if passed else '{"d01StopStart":"unavailable"}')
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
