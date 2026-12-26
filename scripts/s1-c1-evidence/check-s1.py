import argparse
import json
import re
import uuid
from pathlib import Path


def rows(text, marker):
    prefix = marker + " "
    for line in text.splitlines():
        if prefix in line:
            yield dict(field.split("=", 1) for field in line.split(prefix, 1)[1].split() if "=" in field)


def unique(records, **keys):
    found = [row for row in records if all(row.get(key) == value for key, value in keys.items())]
    return found[0] if len(found) == 1 else {}


def stop_window(android):
    flow = unique(rows(android, "S1_FLOW"), role="tun")
    session = flow["session"]
    if str(uuid.UUID(session)) != session:
        raise ValueError("Invalid S1 session UUID")
    phases = list(rows(android, "Blocked Stop:"))
    stamps = [int(unique(phases, session=session, phase=phase, sequence=str(i))["elapsedRealtimeMs"])
              for i, phase in enumerate(("before", "held", "after"), 1)]
    before, held, after = stamps
    if not 0 <= before < held < after or not 1 <= after - before <= 60_000:
        raise ValueError("Invalid monotonic Stop window")
    return {"session": session, "beforeMs": before, "heldMs": held, "afterMs": after, "holdMs": after - before}


def direct_control(android, fixture):
    try:
        window = stop_window(android)
        session = window["session"]
        records = [row for row in rows(android, "S1_DIRECT_HOLD") if row.get("session") == session]
        if [row.get("phase") for row in records] != ["echo", "held", "close-request", "close-result"]:
            return None
        echo, held, _, closed = records
        nonce, port = echo["nonce"], echo["clientPort"]
        if str(uuid.UUID(nonce)) != nonce or not 0 < int(port) < 65536:
            return None
        if nonce in {row.get("nonce") for row in rows(android, "S1_FLOW")}:
            return None
        if any((row.get("nonce"), row.get("clientPort")) != (nonce, port) for row in records):
            return None
        peer = unique(rows(fixture, "S1_PEER"), nonce=nonce, peerPort=port)
        end = unique(rows(fixture, "S1_PEER_END"), nonce=nonce, peerPort=port)
        measured = int(held["elapsedMs"])
        if (int(echo["plannedMs"]) != window["holdMs"] or measured < window["holdMs"]
                or not all(row.get("sent") == row.get("received") == "16" for row in (echo, peer))
                or closed.get("result") != "eof" or end.get("result") != "eof"):
            return None
        return window | {"nonce": nonce, "clientPort": int(port), "observedHoldMs": measured,
                         "clientEnd": "eof", "fixtureEnd": "eof"}
    except (KeyError, ValueError):
        return None


def _relay_after_close_sample(android, session):
    """Промежуточный снимок релея между held и after для того же сеанса."""
    try:
        if stop_window(android)["session"] != session:
            return None
    except (KeyError, ValueError):
        return None

    phases = []
    samples = []
    for line_number, line in enumerate(android.splitlines()):
        for phase in rows(line, "Blocked Stop:"):
            phases.append(phase | {"lineNumber": line_number})
        _, tag, payload = line.partition(" I RelayWaitDiag: ")
        if not tag:
            continue
        fields = [field.split("=", 1) for field in payload.split() if "=" in field]
        sample = dict(fields)
        epoch, separator, owner = sample.get("sessionId", "").partition(":")
        if not separator or owner != session or sample.get("checkpoint") != "after-close":
            continue
        try:
            if len(sample) != len(fields) or str(uuid.UUID(epoch)) != epoch:
                return None
        except ValueError:
            return None
        samples.append(sample | {"lineNumber": line_number})

    if len(samples) != 1:
        return None
    sample = samples[0]
    held = unique(phases, session=session, phase="held", sequence="2")
    after = unique(phases, session=session, phase="after", sequence="3")
    if not held["lineNumber"] < sample["lineNumber"] < after["lineNumber"] or sample.get("step") != "RelayClose":
        return None
    return sample


def relay_after_close(android, session):
    sample = _relay_after_close_sample(android, session)
    if sample is None:
        return None
    return {key: sample.get(key) for key in
            ("sessionId", "checkpoint", "step", "elapsedMs", "pendingMask", "openClients",
             "acceptThread", "requests", "responses", "idleTimers")}


_RELAY_INFO = re.compile(r"^\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d{3}\s+(\d+)\s+\d+ I RelayWaitDiag: (.*)$")
_TERMINAL_OK = {
    "terminal": "true", "cleanupFailed": "false", "pendingMask": "0",
    "socketConfirmed": "true", "nativeReleased": "true", "tunClosed": "true",
    "active": "0", "pending": "0",
}


def _terminal_fields(payload):
    fields = [token.split("=", 1) for token in payload.split()[1:]]
    if any(len(field) != 2 or not field[1] for field in fields):
        return None
    receipt = dict(fields)
    if len(receipt) != len(fields) or receipt.keys() != _TERMINAL_OK.keys() | {"owner", "session"}:
        return None
    epoch, _, owner_session = receipt["owner"].partition(":")
    if owner_session != receipt["session"]:
        return None
    try:
        if str(uuid.UUID(epoch)) != epoch or str(uuid.UUID(owner_session)) != owner_session:
            return None
    except ValueError:
        return None
    return receipt


def terminal_receipt(android, session):
    if not session:
        return None
    intermediate = _relay_after_close_sample(android, session)
    if intermediate is None:
        return None
    lines = android.splitlines()
    anchor = _RELAY_INFO.fullmatch(lines[intermediate["lineNumber"]])
    if anchor is None:
        return None

    receipts = []
    phases = []
    for index, line in enumerate(lines):
        for phase in rows(line, "Blocked Stop:"):
            phases.append(phase | {"lineNumber": index})
        tagged = _RELAY_INFO.fullmatch(line)
        if tagged is not None and tagged[2].split(maxsplit=1)[:1] == ["S1_TERMINAL_V1"]:
            receipt = _terminal_fields(tagged[2])
            if receipt is None:
                return None
            if receipt["session"] == session:
                receipts.append((index, tagged[1], receipt))

    if len(receipts) != 1:
        return None
    index, pid, receipt = receipts[0]
    before = unique(phases, session=session, phase="before", sequence="1")
    held = unique(phases, session=session, phase="held", sequence="2")
    after = unique(phases, session=session, phase="after", sequence="3")
    if (pid != anchor[1] or
            not before["lineNumber"] < held["lineNumber"] < intermediate["lineNumber"] < index < after["lineNumber"]):
        return None
    if any(row.get("snapshotOwner") != session for row in (before, held, after)):
        return None
    for phase, state, route, can_start, released, controller in (
        (before, "EngineRunning", "true", "false", "false", session),
        (held, "Stopping", "false", "false", "false", session),
        (after, "Idle", "false", "true", "true", "none"),
    ):
        if any(phase.get(key) != value for key, value in {
            "state": state, "vpnRoute": route, "canStart": can_start, "gateReleased": released,
            "gateExpired": "false", "controllerOwner": controller,
        }.items()):
            return None
    if any(held.get(key) != "true" or after.get(key) != "true"
           for key in ("pendingCloseEntered", "relayCloseEntered")):
        return None

    expected = _TERMINAL_OK | {"owner": intermediate["sessionId"], "session": session}
    if receipt != expected:
        return None
    return receipt


def check(android, fixture, *, terminal=False):
    flows = list(rows(android, "S1_FLOW"))
    peers = list(rows(fixture, "S1_PEER"))
    ends = list(rows(fixture, "S1_PEER_END"))
    direct = unique(flows, role="direct")
    tun = unique(flows, role="tun")
    session = tun.get("session")
    nonce = tun.get("nonce")
    release = unique(rows(android, "S1_RELEASE"), session=session) if session else {}
    relay = unique(rows("\n".join(line.replace("sessionId=", "S1_RELAY sessionId=", 1)
        for line in android.splitlines() if "RelayWaitDiag" in line), "S1_RELAY"),
        sessionId=session, checkpoint="after-close") if session else {}
    journal = unique(rows(android, "Blocked Stop:"), session=session, phase="journal") if session else {}

    def confirmed(event):
        value = journal.get(event)
        return True if journal.get("journalEvidence") == "complete" and value and value != "unknown" else None

    def exchange(flow, port):
        if not flow.get("nonce") or not flow.get(port):
            return False
        peer = unique(peers, nonce=flow["nonce"], peerPort=flow[port])
        return all(row.get("sent") == row.get("received") == "16" for row in (flow, peer))

    end = unique(ends, nonce=nonce, peerPort=tun.get("relayPort")) if nonce and tun.get("relayPort") else {}
    result = {
        "directEchoOnly": exchange(direct, "clientPort"),
        "directMatchedWindow": direct_control(android, fixture),
        "oneFlow": bool(session and nonce != direct.get("nonce") and exchange(tun, "relayPort")),
        "clientEnd": release.get("clientEnd"),
        "fixtureEnd": end.get("result") if end.get("result") in {"eof", "reset"} else None,
        "relaySocketClosed": {"true": True, "false": False}.get(release.get("relaySocketClosed")),
        "finalSnapshot": bool(session and release.get("snapshotOwner") == session
                              and release.get("finalized") == "true" and release.get("connections") == "0"),
        "relayResources": {key: relay.get(key) for key in
            ("pendingMask", "openClients", "acceptThread", "requests", "responses", "idleTimers")},
        "relayAfterClose": relay_after_close(android, session),
        "nativeRelease": confirmed("TransportStopped"),
        "tunClose": confirmed("TransportTunClosed"),
        "serviceStopped": confirmed("Stopped"),
        "verdict": "incomplete",
    }
    if terminal:
        receipt = terminal_receipt(android, session)
        accepted = (receipt is not None and result["directEchoOnly"] and result["oneFlow"]
                    and result["relaySocketClosed"] is True
                    and result["finalSnapshot"] and result["clientEnd"] in {"eof", "socket-exception"}
                    and result["fixtureEnd"] in {"eof", "reset"}
                    and all(result[key] is True for key in ("nativeRelease", "tunClose", "serviceStopped")))
        result.update(terminalReceipt=receipt, terminalReceiptStatus="PASS" if accepted else "INCOMPLETE")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("android", type=Path)
    parser.add_argument("fixture", type=Path, nargs="?")
    parser.add_argument("--window", action="store_true")
    parser.add_argument("--terminal-receipt", action="store_true")
    args = parser.parse_args()
    android = args.android.read_text(encoding="utf-8-sig")
    if args.window:
        try:
            print(json.dumps(stop_window(android)))
        except (KeyError, ValueError):
            parser.exit(1, "Нет однозначного монотонного окна S1.\n")
    else:
        if args.fixture is None:
            parser.error("Нужен журнал фикстуры")
        print(json.dumps(check(android, args.fixture.read_text(encoding="utf-8-sig"),
                               terminal=args.terminal_receipt), indent=2))
