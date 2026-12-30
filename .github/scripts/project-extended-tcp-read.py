"""Project one correlated synthetic TCP read failure without exposing trace text."""

import json
from pathlib import Path
import re
import sys

ATTEMPT = rb"([0-9]|[1-9][0-9]|1[01][0-9]|12[0-7])"
CLIENT = re.compile(rb"TCP_READ_CLIENT attempt=" + ATTEMPT + rb" outcome=(eof|timeout|socket|io)")
FIXTURE_KEY = rb"TCP_READ_FIXTURE attempt=" + ATTEMPT + rb" connection=([1-9][0-9]{0,18})"
FIXTURE_PHASE = re.compile(FIXTURE_KEY + rb" phase=(request|reply|invalid)")
FIXTURE_TERMINAL = re.compile(
    FIXTURE_KEY + rb" reply=(none|partial|complete) outcome=(eof|timeout|reset|io|other)"
)


class Unconfirmed(ValueError):
    """Fixed reason for withholding an observation."""


def read_lines(path, limit):
    try:
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
    except OSError:
        raise Unconfirmed("log-unavailable") from None
    if len(data) > limit:
        raise Unconfirmed("log-limit")
    if data and not data.endswith(b"\n"):
        raise Unconfirmed("log-incomplete")
    return data.split(b"\n")[:-1]


def fixture_progress(lines, attempt):
    events = []
    for line in lines:
        if b"TCP_READ_FIXTURE" not in line:
            continue
        phase = FIXTURE_PHASE.fullmatch(line)
        terminal = FIXTURE_TERMINAL.fullmatch(line)
        record = phase or terminal
        if record is None or int(record[2]) > 2**63 - 1:
            raise Unconfirmed("record-invalid")
        if record[1] == attempt:
            events.append((record[2], phase[3] if phase else b"terminal", terminal))
    if not events:
        raise Unconfirmed("attempt-unobserved")
    if len({event[0] for event in events}) != 1:
        raise Unconfirmed("attempt-ambiguous")

    sequence = [event[1] for event in events]
    if sequence == [b"request"]:
        return {"fixtureProgress": "request-observed"}
    if sequence == [b"request", b"reply"]:
        return {"fixtureProgress": "reply-written", "fixtureLocalReply": "complete"}
    if sequence not in ([b"request", b"terminal"], [b"request", b"reply", b"terminal"]):
        raise Unconfirmed("sequence-invalid")
    terminal = events[-1][2]
    if (terminal[3] == b"complete") != (b"reply" in sequence):
        raise Unconfirmed("sequence-invalid")
    return {
        "fixtureProgress": "handler-finished",
        "fixtureLocalReply": terminal[3].decode("ascii"),
        "fixtureHandlerOutcome": terminal[4].decode("ascii"),
    }


def project(client_path, fixture_path):
    try:
        lines = read_lines(client_path, 8192)
    except Unconfirmed:
        return {"relation": "client-unconfirmed"}
    client = CLIENT.fullmatch(lines[0]) if len(lines) == 1 else None
    if client is None:
        return {"relation": "client-unconfirmed"}
    attempt, outcome = client.groups()
    report = {"attempt": int(attempt), "clientReadOutcome": outcome.decode("ascii")}

    try:
        observed = fixture_progress(read_lines(fixture_path, 256 * 1024), attempt)
    except Unconfirmed as error:
        return {**report, "relation": "fixture-unconfirmed", "fixtureReason": str(error)}
    return {**report, "relation": "same-exchange", **observed}


def job_line(report):
    if report.get("relation") != "same-exchange":
        return None
    outcome = report.get("clientReadOutcome")
    progress = report.get("fixtureProgress")
    if outcome not in ("eof", "timeout", "socket", "io"):
        return None
    reply = report.get("fixtureLocalReply")
    handler = report.get("fixtureHandlerOutcome")
    prefix = f"Extended TCP read pair=same-exchange clientOutcome={outcome} fixtureProgress={progress}"
    if progress == "request-observed" and reply is None and handler is None:
        return prefix
    if progress == "reply-written" and reply == "complete" and handler is None:
        return prefix + " fixtureLocalReply=complete"
    if (progress == "handler-finished" and reply in ("none", "partial", "complete")
            and handler in ("eof", "timeout", "reset", "io", "other")):
        return prefix + f" fixtureLocalReply={reply} handlerOutcome={handler}"
    return None


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[3] == "--pair-json":
        client_path, fixture_path = map(Path, sys.argv[1:3])
        report = project(client_path, fixture_path)
        Path(sys.argv[4]).write_text(json.dumps(report, sort_keys=True) + "\n", encoding="ascii")
        line = job_line(report)
        if line is not None:
            print(line)
        elif report["relation"] == "client-unconfirmed":
            print("Extended TCP read pairStatus=client-unconfirmed")
        elif report["relation"] == "fixture-unconfirmed":
            print("Extended TCP read pairStatus=fixture-unconfirmed")
    else:
        client_path, fixture_path = map(Path, sys.argv[1:])
        print(json.dumps(project(client_path, fixture_path), sort_keys=True))
