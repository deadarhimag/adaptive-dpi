"""Project one correlated synthetic TCP read failure without exposing trace text."""

import json
from pathlib import Path
import re
import sys

ATTEMPT = rb"([0-9]|[1-9][0-9]|1[01][0-9]|12[0-7])"
CLIENT = re.compile(rb"TCP_READ_CLIENT attempt=" + ATTEMPT + rb" outcome=(eof|timeout|socket|io)")
FIXTURE = re.compile(
    rb"TCP_READ_FIXTURE attempt=" + ATTEMPT + rb" reply=(none|partial|complete)"
    rb" outcome=(eof|timeout|reset|io|other)"
)


def read_lines(path, limit):
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit or (data and not data.endswith(b"\n")):
        raise ValueError("unavailable observation")
    return data.split(b"\n")[:-1]


def project(client_path, fixture_path):
    try:
        lines = read_lines(client_path, 8192)
    except (OSError, ValueError):
        return {"relation": "client-unconfirmed"}
    client = CLIENT.fullmatch(lines[0]) if len(lines) == 1 else None
    if client is None:
        return {"relation": "client-unconfirmed"}
    attempt, outcome = client.groups()
    report = {"attempt": int(attempt), "clientReadOutcome": outcome.decode("ascii")}

    try:
        rows = [FIXTURE.fullmatch(line) for line in read_lines(fixture_path, 256 * 1024)
                if line.startswith(b"TCP_READ_FIXTURE")]
    except (OSError, ValueError):
        return {**report, "relation": "fixture-unconfirmed"}

    if any(row is None for row in rows):
        return {**report, "relation": "fixture-unconfirmed"}
    matched = [row for row in rows if row[1] == attempt]
    if len(matched) != 1:
        return {**report, "relation": "fixture-unconfirmed"}

    return {
        **report,
        "relation": "same-exchange",
        "fixtureLocalReply": matched[0][2].decode("ascii"),
        "fixtureHandlerOutcome": matched[0][3].decode("ascii"),
    }


if __name__ == "__main__":
    client_path, fixture_path = map(Path, sys.argv[1:])
    print(json.dumps(project(client_path, fixture_path), sort_keys=True))
