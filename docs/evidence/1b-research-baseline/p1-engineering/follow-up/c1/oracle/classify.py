"""Автономная проверка двух поколений C-1 и классификация второго TCP."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import types

METHOD = "accountsForOrdinaryTcpAcrossTwoSessions"
SUITE = "org.adaptivedpi.android.TunTransportInstrumentedTest"
APP = "84eb1e3749f0cb393a319ab23c0d6423213f8730e7c994e790ad4e1af8f49262"
SIGNER = "22f9a4ed6b1bfea5cbededc52d89e3a5597bd166370862ec773a4afaa7d61140"
PROGRESS = [f"session{i}={p}" for i in (1, 2) for p in ("TCP:5/5", "UDP:5/5", "DNS/UDP:30/46", "closed")]
DIGEST = re.compile("[0-9a-f]{64}")
PREFIX = "INSTRUMENTATION_STATUS: physicalAccounting="
VALIDATOR = Path(__file__).with_name("verify-extended-transport-results.py")


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def number(value):
    return type(value) is int and value >= 0


def fingerprint(value):
    return isinstance(value, str) and DIGEST.fullmatch(value) is not None


def unique_map(pairs):
    data = {}
    for key, value in pairs:
        require(key not in data, "duplicate-field")
        data[key] = value
    return data


def decode(text):
    return json.loads(text, object_pairs_hook=unique_map)


def sha(body):
    return hashlib.sha256(body).hexdigest()


def read_protocol(text):
    # Существующий парсер проверяет вложенность одного блока прогресса в один активный метод.
    module = types.ModuleType("pinned_runner_protocol")
    source = VALIDATOR.read_bytes().replace(b"\r\n", b"\n")
    require(sha(source) == "56651ced0be27515540f3f186c68d6017b6723e3394e3523577024081bf71814", "validator-identity")
    exec(compile(source, str(VALIDATOR), "exec"), module.__dict__)
    rows, normalized, progress = [], [], []
    for position, line in enumerate(text.splitlines()):
        if line.startswith(PREFIX):
            item = decode(line[len(PREFIX):])
            require(isinstance(item, dict) and number(item.get("ms")), "event-time")
            require(not rows or item["ms"] >= rows[-1]["ms"], "nonmonotonic-event-clock")
            require('_line' not in item, 'reserved-field')
            item['_line'] = position
            rows.append(item)
            line = "INSTRUMENTATION_STATUS: transportPhase=C1_ACCOUNTING"
        elif line.startswith("INSTRUMENTATION_STATUS: transportProgress="):
            progress.append((position, line.partition("=")[2]))
        normalized.append(line)
    outcomes, _ = module.read_protocol("\n".join(normalized), suite=SUITE, tests={METHOD}, allow_transport_progress=True)
    require(outcomes[METHOD] in (0, -1, -2), "method-incomplete")
    method = "PASS" if outcomes[METHOD] == 0 else "FAIL"
    values = [value for _,value in progress]
    if method == "PASS":
        require(values == PROGRESS, "successful-method-incomplete")
    else:
        require("FAILURES!!!" in normalized and any(re.fullmatch(r"Tests run: 1,\s+Failures: 1", s.strip())
                                                     for s in normalized), "failure-summary-incomplete")
    return method, rows, progress


def check_proof_progress(method, rows, progress):
    values = [value for _,value in progress]
    require(len(values) >= 4 and values == PROGRESS[:len(values)], "first-session-or-progress-incomplete")
    first_closed = one(rows, "sample", session=1, phase="after_stop")[1]
    second_base = one(rows, "sample", session=2, phase="baseline")[1]
    require(first_closed["_line"] < progress[3][0] < second_base["_line"], "first-closed-marker-order")
    second_tcp = [r for r in rows if r.get("session") == 2 and r.get("event") == "sample" and r.get("phase") == "after_tcp"]
    if len(second_tcp) == 1:
        row = second_tcp[0]
        if len(values) > 4:
            require(row["_line"] < progress[4][0] and row.get("atDeadline") is False, "second-tcp-marker-order")
        if row.get("atDeadline") is True:
            require(row.get("liveMatchedInTime") is False and method == "FAIL" and len(values) == 4,
                    "timeout-contradiction")


def receiver(rows):
    require(len(rows) == 4 and all(isinstance(row, dict) for row in rows), "fixture-window")
    ready, start, end, stop = rows
    require([r.get("event") for r in rows] == ["ready","start","end","stopped"], "fixture-terminal")
    times = [r.get("timeNs") for r in rows]
    require(all(number(t) for t in times) and times == sorted(times), "fixture-clock")
    require(ready.get("port") == 39061 and all(type(v) is int and v == 1 for v in
            (start.get("connection"), end.get("connection"), stop.get("accepts"))), "fixture-connection")
    tag = end.get("fingerprint")
    require(fingerprint(tag) and tag == start.get("fingerprint"), "fixture-identity")
    require(end.get("matched") is True and end.get("eof") is True and number(end.get("rx")) and number(end.get("tx")) and end["rx"] == end["tx"] == 5,
            "fixture-payload")
    return tag


def one(rows, event, **fields):
    matches = [(index, row) for index,row in enumerate(rows) if row.get("event") == event and all(
        type(row.get(k)) is type(v) and row[k] == v for k,v in fields.items())]
    require(len(matches) == 1, "missing-or-duplicate-" + event)
    return matches[0]


def delta(a, b, keys=("sent","received")):
    require(isinstance(a, dict) and isinstance(b, dict), "missing-metrics")
    require(all(number(v.get(k)) for v in (a,b) for k in keys), "invalid-metrics")
    require(all(b[k] >= a[k] for k in keys), "counter-reset")
    return tuple(b[k]-a[k] for k in keys)


def scope(sample, active):
    published = sample.get("published")
    require(isinstance(published,dict) and sample.get("sameGeneration") is True
            and published.get("generation") == "same", "unknown-generation")
    require(published.get("running") is active and published.get("finalized") is (not active), "snapshot-state")
    if active:
        require(sample.get("ownerActive") is True, "unknown-active-owner")
    require(sample.get("publisherGuarded") is True, "unknown-publisher")


def zero(value):
    return number(value) and value == 0


def isolated(before, after, key):
    raw = before.get(key)
    require(isinstance(raw, dict) and all(zero(raw.get(name)) for name in ("activeTcp","activeUdp","pending"))
            and zero(before["published"].get("connections")), "unclean-baseline")
    require(delta(raw, after.get(key), ("openedTcp","openedUdp")) == (1,0) and
            delta(before["published"],after["published"], ("openedTcp","openedUdp")) in ((0,0),(1,0)), "window-isolation")


def compare(rows, tag, restored):
    require(all(row.get("event") in {"sample", "socket_network", "echo", "relay_capture"} for row in rows), "unexpected-event")
    for session in (1, 2):
        phases = [row.get("phase") for row in rows if row.get("event") == "sample" and row.get("session") == session]
        require(phases == ["baseline","after_tcp","before_stop","after_stop"], "session-sample-order")
    require(all(type(row.get("session")) is int and row["session"] in (1,2) for row in rows
                if row.get("event") != "socket_network"), "unexpected-generation")
    i1, first = one(rows, "sample", session=1, phase="baseline")
    t1, closed = one(rows, "sample", session=1, phase="after_stop")
    i2, base = one(rows, "sample", session=2, phase="baseline")
    ie, echo = one(rows, "echo", session=2)
    ir, relay = one(rows, "relay_capture", session=2)
    ib, before = one(rows, "sample", session=2, phase="before_stop")
    ifin, final = one(rows, "sample", session=2, phase="after_stop")
    require(i1 < t1 < i2 < ie < ib < ifin and ie < ir, "session-order")
    ilive, _ = one(rows, "sample", session=2, phase="after_tcp")
    require(ie < ilive < ib and (before.get("tcpOnly") is True and ifin < ir
            or before.get("tcpOnly") is False and ilive < ir < ib), "capture-boundary")
    require(first.get("distinctFromFirst") is False and closed.get("published",{}).get("finalized") is True
            and all(s.get("distinctFromFirst") is True for s in (base,before,final)), "generation-transition")
    scope(first, True)
    scope(closed, False)
    scope(base, True)
    scope(final, False)
    for phase in ("before_create", "before_connect"):
        index, network = one(rows, "socket_network", phase=phase, attempt=1)
        require(i2 < index < ie and network.get("mode") == "ORDINARY" and network.get("stableRead") is True
                and network.get("sameRunningGeneration") is True, "socket-network-incomplete")
        if phase == "before_create":
            create_index = index
        else:
            require(create_index < index, "socket-network-order")
    require(echo.get("matched") is True and fingerprint(echo.get("client")), "client-echo")
    require(relay.get("complete") is True and relay.get("sameGeneration") is True
            and number(relay.get("foreignRows")) and relay["foreignRows"] == 0, "capture-incomplete")
    counts = [echo.get("candidateCount"),relay.get("prepares"),relay.get("firstReads"),relay.get("outcomes")]
    require(all(number(v) for v in counts), "invalid-relay-counts")
    if tag == echo["client"]:
        require(echo.get("relay") is None and counts == [0]*4 and relay.get("sent") is None
                and relay.get("received") is None, "conflicting-direct-evidence")
        return {"path":"A_DIRECT","live":"NOT_ATTRIBUTED","final":"NOT_ATTRIBUTED"}
    require(tag == echo.get("relay") and counts == [1]*4 and relay.get("ioCompleted") is True
            and number(relay.get("sent")) and number(relay.get("received")) and relay["sent"] == relay["received"] == 5, "unresolved-relay-identity")
    result = {"path":"RELAY_CONFIRMED","live":"UNRESOLVED","final":"UNRESOLVED"}
    try:
        index, live = one(rows, "sample", session=2, phase="after_tcp")
        require(ie < index < ib and index <= ir and base.get("tcpOnly") is True
                and live.get("tcpOnly") is True, "live-window")
        scope(base, True)
        scope(live, True)
        matches = [base.get("sameRelayOwner"), live.get("sameRelayOwner")]
        require(all(s.get("physicalNetworkStillPresent") is True for s in (base, live)), "physical-network-window")
        require(all(type(v) is bool for v in matches) and matches[0] == matches[1], "uncertain-owner")
        isolated(base, live, "raw" if all(matches) else "relayRaw")
        if not all(matches):
            result["live"] = "B_OWNER_MISMATCH"
            return result
        require(all(v is True for v in matches) and live.get("afterIo") is True, "missing-post-io-owner")
        raw, published = (delta(base.get(k),live.get(k)) for k in ("raw","published"))

        if raw != (5,5):
            require(live.get("atDeadline") is True, "intermediate-raw")
            result["live"] = "C_RAW_ACCOUNTING"
        elif published != (5,5):
            require(live.get("atDeadline") is True, "intermediate-publication")
            result["live"] = "C_LIVE_PUBLICATION"
        else:
            require(live.get("liveMatchedInTime") is True and all(v > 0 for v in
                    delta(base["published"],live["published"],("tunSent","tunReceived"))), "live-deadline")
            result["live"] = "EVIDENCE_MATCH"
        require(before.get("tcpOnly") is True and final.get("tcpOnly") is True, "final-window")
        scope(before, True)
        scope(final, False)
        require(before.get("sameRelayOwner") is True and final.get("sameRelayOwner") is True
                and before.get("afterIo") is True and final.get("drainVerified") is True, "final-ownership-or-drain")
        require(restored and zero(final["published"].get("connections")) and
                all(zero(final["raw"].get(k)) for k in ("activeTcp","activeUdp","pending")), "final-drain")
        isolated(base, before, "raw")
        isolated(base, final, "raw")
        raw_before = delta(base["raw"],before.get("raw"))
        raw_after = delta(base["raw"],final["raw"])
        final_raw = delta(base["raw"],final.get("finalRaw"))
        final_published = delta(base["published"],final["published"])
        if raw_before == (5,5) and (raw_after != (5,5) or final_raw != (5,5)):
            result["final"] = "C_RAW_FINALIZATION"
        elif raw_after == final_raw == (5,5):
            result["final"] = "EVIDENCE_MATCH" if final_published == (5,5) else "C_FINAL_PUBLICATION"
    except ValueError as exc:
        result["limitation"] = str(exc)
    return result


def analyze(transcript, fixture, receipt, candidate):
    require(fingerprint(candidate) and receipt.get("appSha256") == APP and receipt.get("androidTestSha256") == candidate
            and receipt.get("appSigner") == receipt.get("androidTestSigner") == SIGNER, "unverified-apk-pair")
    require(receipt.get("instrumentationSha256") == sha(transcript) and receipt.get("fixtureSha256") == sha(fixture)
            and type(receipt.get("adbExit")) is int and receipt["adbExit"] == 0, "input-receipt")
    method, events, progress = read_protocol(transcript.decode("utf-8-sig"))
    result = {"method":method, "path":"UNRESOLVED", "live":"UNRESOLVED", "final":"UNRESOLVED"}
    try:
        check_proof_progress(method, events, progress)
        tag = receiver([decode(line) for line in fixture.decode("utf-8-sig").splitlines()])
        restored = (receipt.get("restorationConfirmed") is True and receipt.get("appSha256After") == APP
                    and receipt.get("androidTestSha256After") == candidate)
        result.update(compare(events,tag,restored))
    except (ValueError,TypeError,KeyError,AttributeError) as exc:
        result["limitation"] = str(exc) if type(exc) is ValueError and not isinstance(exc,json.JSONDecodeError) else "bad-input"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instrumentation", type=Path, required=True)
    parser.add_argument("--fixture", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--expected-test-sha256", required=True)
    args = parser.parse_args()
    try:
        require(all(p.stat().st_size <= 2_097_152 for p in (args.instrumentation,args.fixture,args.receipt)), "oversize")
        output = analyze(args.instrumentation.read_bytes(),args.fixture.read_bytes(),decode(args.receipt.read_text("utf-8-sig")),
                         args.expected_test_sha256)
    except (ValueError,KeyError,TypeError,AttributeError,OSError) as exc:
        output = {"method":"INCOMPLETE","path":"UNRESOLVED","live":"UNRESOLVED","final":"UNRESOLVED",
                  "limitation":"invalid-protocol-or-admission"}
    print(json.dumps(output,ensure_ascii=False))


if __name__ == "__main__":
    main()
