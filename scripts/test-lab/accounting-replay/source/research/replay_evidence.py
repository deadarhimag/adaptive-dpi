
"""Replay the accepted ordinary pair and the separate failed two-session C-1."""
import hashlib
import json
from pathlib import Path
import re
import sys
from zipfile import ZipFile

from collect_accounting import summarize, verify_instrumentation
from network_selection import selection

C1_ARCHIVE = "3beeac8dbe388d49fbd6f7efed4845a60ba9c1dfbca60460d912dcab60a4aac5"
APP = "84eb1e3749f0cb393a319ab23c0d6423213f8730e7c994e790ad4e1af8f49262"
ANDROID_TEST = "98ae2de0ab8536e3b2cb53c791f3804b801a4184a7fd25570131376f46413e4f"
TIMEOUT_MS = 8000


def identity(data):
    return {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def load(path):
    return json.loads(path.read_bytes())


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def ordinary(root):
    paths = {name: root / folder / file for name, folder, file in (
        ("instrumentation", "local", "instrumentation.log"), ("fixture", "local", "fixture.jsonl"),
        ("receipt", "evidence", "PHYSICAL-RECEIPT.json"), ("identity", "evidence", "SIGNED-APK-IDENTITY.json"),
        ("summary", "evidence", "PHYSICAL-SUMMARY.json"))}
    apk, receipt = load(paths["identity"]), load(paths["receipt"])
    assert (apk["appSha256"], apk["testSha256"]) == (APP, ANDROID_TEST)
    android, method = verify_instrumentation(paths["instrumentation"].read_text(encoding="utf-8"))
    fixture = [json.loads(line) for line in paths["fixture"].read_text(encoding="utf-8").splitlines()]
    result = summarize(method, android, fixture, receipt, apk, stock_source=apk["sourceTestSha256"])
    translated = json.loads(json.dumps({"selection": selection(android, result, "ORDINARY"), "accounting": result}))
    assert translated == load(paths["summary"]), "accepted ORDINARY evidence changed"
    assert result["accounting"] == "EVIDENCE_MATCH" and result["stop"] == "PASS"
    return {"sameAcceptedSummary": True, "sourceFiles": {key: identity(path.read_bytes()) for key, path in paths.items()},
            "method": method, "vpnGenerations": 1, "sameAppAndAndroidTest": True,
            "attribution": result["vpnAttribution"], "liveAccounting": result["liveAccounting"],
            "finalAccounting": result["finalAccounting"], "journal": result["journal"], "stop": result["stop"],
            "liveRaw": result["witnesses"]["raw_live"], "finalRaw": result["witnesses"]["raw_final"],
            "livePublished": result["witnesses"]["published_live"], "finalPublished": result["witnesses"]["published_final"]}


def measure(phase, field):
    token = re.search(rf"{field}=\[([^\]]+)\]", phase)
    assert token is not None
    values = dict(element.split("=", 1) for element in token[1].split(","))
    return {key: int(values[key]) for key in ("tunSent", "tunReceived", "sent", "received", "connections", "errors")}


def c1(path, output):
    sources = {}
    assert identity(path.read_bytes())["sha256"] == C1_ARCHIVE
    with ZipFile(path) as incoming:
        assert incoming.testzip() is None
        inventory = json.loads(incoming.read("evidence/physical-primary-inventory.json"))
        for name, fact in inventory.items():
            body = incoming.read("evidence/physical/" + name)
            assert identity(body) == fact
            sources[name] = body
        for name in ("physical-primary-inventory.json", "prior-regression-matrix.json", "prior-qualification.json"):
            (output / name).write_bytes(incoming.read("evidence/" + name))
    primary = output / "c1-primary"
    primary.mkdir(exist_ok=True)
    for name, body in sources.items():
        (primary / name).write_bytes(body)

    protocol = sources["instrumentation.log"].decode().replace("\r\n", "\n")
    markers = re.findall(r"(?m)^INSTRUMENTATION_STATUS: transportProgress=(.+)$", protocol)
    phases = re.findall(r"(?m)^INSTRUMENTATION_STATUS: transportPhase=(.+)$", protocol)
    run = json.loads(sources["run.json"])
    terminal = re.findall(r"(?m)^INSTRUMENTATION_STATUS_CODE: (-?\d+)$", protocol)
    assert [code for code in terminal if code != "2"] == ["1", "-2"]
    assert run["progressCount"] == len(markers) == 4 and len(phases) == 38
    assert run["methodStatus"] == -2 and run["adbExit"] == 0 and run["scenario"] == "FAIL"
    assert markers == ["session1=TCP:5/5", "session1=UDP:5/5", "session1=DNS/UDP:30/46", "session1=closed"]
    sessions = []
    for session, status in ((1, "PASS"), (2, "FAIL")):
        payload = next(phase for phase in phases if f"session={session} PHYS_TCP stage=PAYLOAD result=PASS" in phase)
        assert "received=5 expected=5 echoMatched=true" in payload
        receipt = next(phase for phase in phases if f"session={session} PHYS_TCP stage=COUNTERS result={status}" in phase)
        before, live = (measure(receipt, field) for field in ("baseline", "snapshot"))
        assert "generation=same" in receipt
        final = next((phase for phase in phases if f"session={session} PHYS_TCP checkpoint=afterStopAttempt" in phase), None)
        if final is not None:
            assert all(flag in final for flag in ("idle=true", "routeRemoved=true", "stopFailed=false", "finalized=true"))
        delta = {key: live[key] - before[key] for key in ("tunSent", "tunReceived", "sent", "received")}
        sessions.append({"session": session, "payload": "EXACT_ECHO", "publishedCriterion": status, "delta": delta,
                         "liveSnapshot": live, "finalSnapshot": measure(final, "snapshot") if final else None,
                         "exchangeOwner": "UNKNOWN",
                         "explicitFlowAndRawOwnerMatched": False})
    assert sessions[0]["delta"] == {"tunSent": 7, "tunReceived": 7, "sent": 5, "received": 5}
    assert sessions[1]["delta"] == {"tunSent": 4, "tunReceived": 1, "sent": 0, "received": 0}
    assert sessions[1]["finalSnapshot"]["sent"] == sessions[1]["finalSnapshot"]["received"] == 0
    assert f"Timed out waiting for {TIMEOUT_MS} ms" in protocol

    sequences = {}
    for line in sources["fixture.log"].decode().splitlines():
        if line.startswith("TCP_EVENT "):
            row = json.loads(line.removeprefix("TCP_EVENT "))
            sequences.setdefault(row["connection"], []).append(row)
    assert set(sequences) == {1, 2, 3, 4}
    fixture = {}
    for connection, seq in sequences.items():
        assert [row["event"] for row in seq] == ["handler-start", "first-read", "finish"]
        assert [row["monotonicNs"] for row in seq] == sorted(row["monotonicNs"] for row in seq)
        fixture[str(connection)] = {"received": seq[-1]["payloadReceived"], "sent": seq[-1]["sent"],
                                    "errno": seq[-1]["errno"], "error": seq[-1]["error"],
                                    "hostDurationNs": seq[-1]["monotonicNs"] - seq[0]["monotonicNs"],
                                    "identityOnAndroid": "UNKNOWN"}
    restore = json.loads(sources["restoration.json"])
    return {"archive": identity(path.read_bytes()), "method": run["methodStatus"], "adb": run["adbExit"],
            "scenario": "FAIL", "sameGenerationForComparedSnapshots": True, "markers": markers,
            "phases": len(phases), "sessions": sessions, "fixture": fixture,
            "restored": restore["previousVpnMatchedBaseline"], "portsReleased": run["fixturePortsReleased"],
            "primaryFiles": len(inventory), "rootCause": "UNKNOWN"}


if __name__ == "__main__":
    prior, physical, out = map(Path, sys.argv[1:])
    save(out / "ordinary-exact-replay.json", ordinary(prior))
    save(out / "c1-exact-replay.json", c1(physical, out))
    print("Previously accepted ORDINARY matches exactly; two-session C-1 remains FAIL and UNKNOWN attribution")
