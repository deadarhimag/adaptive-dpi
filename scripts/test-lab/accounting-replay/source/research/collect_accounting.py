"""Join sanitized diagnostic witnesses. This program never talks to ADB or the network."""

import argparse
from collections import Counter
import json
from pathlib import Path
import re

from accounting_oracle import classify, classify_final, classify_live, EXACT, Exchange, path, ZERO


APP = "84eb1e3749f0cb393a319ab23c0d6423213f8730e7c994e790ad4e1af8f49262"
STOCK_CERT = "22f9a4ed6b1bfea5cbededc52d89e3a5597bd166370862ec773a4afaa7d61140"
STOCK_FALLBACK = "ad076cf5c49ca6a1cda4ba06937f816b6617bc6586327f2858218f7880290b8d"
METHOD = "attributesOneFiveByteTcpExchangeAndAccountsForStop"
CLASS = "org.adaptivedpi.android.PhysicalAccountingInstrumentedTest"
DIGEST = re.compile(r"[0-9a-f]{64}")
DEADLINE = 8000
JOURNAL_FIELDS = {
    "category": frozenset("TIMEOUT REFUSED RESET CLOSED UNREACHABLE DNS CANCELLED BACKPRESSURE LIMIT PROTECTION SOCKET_SETUP TUN_IO HEV_INIT RELAY_PROTOCOL CLEANUP INTERNAL UNKNOWN".split()),
    "code": frozenset(("UNKNOWN TIMEOUT PORT_UNREACHABLE NO_ROUTE UNKNOWN_HOST EOF RELAY_PROTOCOL CANCELLED "
                      "NO_PHYSICAL_NETWORK SOCKET_LIMIT DATAGRAM_LIMIT PROTECT_REJECTED SESSION_LIMIT WORKER_REJECTED "
                      "TUN_READ TUN_WRITE TUN_BUFFER HEV_RESERVE HEV_CONFIG HEV_LOGGER HEV_TASKS HEV_TUN_INIT HEV_LOOP "
                      "HEV_READY_TIMEOUT RELAY_STOP UNEXPECTED_EXIT NETWORK_CHANGED NETWORK_LOST VPN_PERMISSION_REVOKED "
                      "IPV4_DNS_UNAVAILABLE FLOW_CANCELLED SESSION_CANCELLED NETWORK_CANCELLED PEER_EOF SOCKET_EXCEPTION "
                      "IO_EXCEPTION RELAY_DRAINING TUN_DRAINING").split()),
    "subsystem": frozenset("TUN HEV TCP UDP DNS SOCKET LIFECYCLE".split()),
    "operation": frozenset("INIT RUN ACCEPT AUTHENTICATE CONNECT PROTECT BIND READ WRITE SEND RECEIVE RESOLVE CLOSE STOP SCHEDULE SHUTDOWN_OUTPUT".split()),
    "direction": frozenset("CONTROL OUTBOUND INBOUND".split()),
    "protocol": frozenset("NONE TCP UDP".split()),
}
VPN_PHASES = frozenset(("Idle AwaitingConsent Starting TestSessionRunning TransportStarting EngineRunning Stopping "
                        "ConsentDenied ConsentRevoked StartFailed Failed").split())


def only(rows, event, **keys):
    selected = matching(rows, event, **keys)
    return selected[0] if len(selected) == 1 else {}


def matching(rows, event, **keys):
    return [row for row in rows if isinstance(row, dict) and row.get("event") == event
            and all(row.get(key) == value and (type(value) is not int or integer(row.get(key)))
                    for key, value in keys.items())]


def integer(value):
    return type(value) is int and value >= 0


def count_is(value, expected):
    return integer(value) and value == expected


def read_json(text):
    def unique_fields(items):
        fields = dict(items)
        if len(fields) != len(items):
            raise ValueError("duplicate observation field")
        return fields

    return json.loads(text, object_pairs_hook=unique_fields)


def ordered_records(rows, *records):
    positions = {id(row): index for index, row in enumerate(rows)}
    indices = [positions.get(id(record), -1) for record in records]
    return -1 not in indices and all(before < after for before, after in zip(indices, indices[1:]))


def verify_instrumentation(text):
    rows = []
    status = {}
    seen = []
    terminal = False
    valid = True
    for line in text.splitlines():
        if line.startswith("INSTRUMENTATION_STATUS: "):
            key, _, content = line.removeprefix("INSTRUMENTATION_STATUS: ").partition("=")
            if key in status or terminal:
                valid = False
            status[key] = content
        elif line.startswith("INSTRUMENTATION_STATUS_CODE: "):
            code = line.partition(": ")[2]
            if code == "2":
                if status.keys() != {"physicalAccounting"} or seen != ["1"] or terminal:
                    valid = False
                else:
                    try:
                        row = read_json(status["physicalAccounting"])
                        if not isinstance(row, dict) or not integer(row.get("ms")) or not isinstance(row.get("event"), str):
                            raise ValueError
                        rows.append(row)
                    except (ValueError, TypeError):
                        valid = False
            elif (status.get("test"), status.get("class"), status.get("numtests"), status.get("current"), status.get("id")) != (
                    METHOD, CLASS, "1", "1", "AndroidJUnitRunner"):
                valid = False
            else:
                seen.append(code)
            status.clear()
        elif line.startswith("INSTRUMENTATION_CODE: "):
            if terminal or status or line != "INSTRUMENTATION_CODE: -1":
                valid = False
            terminal = True
        elif line.startswith(("INSTRUMENTATION_FAILED:", "INSTRUMENTATION_ABORTED:", "INSTRUMENTATION_RESULT: shortMsg=")):
            valid = False
    ordered = len(rows) <= 64 and all(a["ms"] <= b["ms"] for a, b in zip(rows, rows[1:]))
    if not valid or not terminal or not ordered or seen not in (["1", "0"], ["1", "-2"], ["1", "-1"]):
        return rows, "INCOMPLETE"
    return rows, "PASS" if seen[-1] == "0" else "FAIL"


def fixture_stream_closed(rows):
    if len(rows) < 2 or not all(isinstance(row, dict) and row.get("kind") == "fixture" for row in rows):
        return False
    ready = rows[0]
    previous_time = ready.get("timeNs")
    if (not integer(previous_time) or ready != {"kind": "fixture", "event": "ready", "ports": [39060, 39061],
                                                "timeNs": previous_time}
            or rows[-1] != {"kind": "fixture", "event": "stopped"}):
        return False
    active, last_connection = {}, 0
    direct_finished = vpn_started = False
    for row in rows[1:-1]:
        event, at, attempt, connection = (row.get(key) for key in ("event", "timeNs", "attempt", "connection"))
        if not (integer(at) and at >= previous_time and integer(attempt) and attempt in (0, 1)
                and integer(connection) and connection > 0):
            return False
        previous_time = at
        if event == "start" and connection == last_connection + 1:
            if (attempt == 1 and not direct_finished) or (attempt == 0 and vpn_started):
                return False
            vpn_started |= attempt == 1
            active[connection] = attempt
            last_connection = connection
        elif event == "end" and active.get(connection) == attempt:
            del active[connection]
            direct_finished |= attempt == 0
        else:
            return False
    return not active


def fixture_receipts(rows, attempt):
    starts = matching(rows, "start", attempt=attempt)
    ends = matching(rows, "end", attempt=attempt)
    if len(starts) != 1 or len(ends) != 1:
        return len(starts), {}, False
    start, end = starts[0], ends[0]
    same = (integer(start.get("connection")) and start["connection"] > 0
            and integer(end.get("connection")) and start["connection"] == end["connection"])
    endpoint = end.get("fingerprint")
    ordered = integer(start.get("timeNs")) and integer(end.get("timeNs")) and start["timeNs"] <= end["timeNs"]
    valid = bool(same and ordered and isinstance(endpoint, str) and DIGEST.fullmatch(endpoint)
                 and start.get("fingerprint") == endpoint)
    return len(starts), end if valid else {}, valid


def measure(record, key):
    value = record.get(key)
    return value if isinstance(value, dict) else {}


def delta(before, after, *keys):
    if not all(integer(sample.get(key)) for sample in (before, after) for key in keys):
        return None
    return tuple(after[key] - before[key] for key in keys)


def valid_active(sample):
    published = measure(sample, "published")
    return (sample.get("controllerState") == "EngineRunning" and sample.get("ownerActive") is True
            and sample.get("sameOwnerGeneration") is True and published.get("generation") == "same"
            and published.get("running") is True and published.get("finalized") is False
            and sample.get("physicalNetworkStillPresent") is True)


def observed_interval(sample, name):
    start = sample.get(f"{name}StartedMs")
    end = sample.get(f"{name}EndedMs")
    if integer(start) and integer(end) and start <= end <= sample["ms"]:
        return start, end
    return None


def verified_pair(receipt, admission, identity=None, *, stock_source=STOCK_FALLBACK):
    profile = admission.get("packageProfile")
    if not isinstance(identity, dict) or profile != identity.get("profile"):
        return False
    test = identity.get("testSha256")
    if profile == "STOCK_115":
        return (identity.get("appSha256") == APP and identity.get("certificateSha256") == STOCK_CERT
                and isinstance(stock_source, str) and DIGEST.fullmatch(stock_source) is not None
                and identity.get("sourceTestSha256") == stock_source
                and isinstance(test, str) and DIGEST.fullmatch(test) is not None and test != stock_source
                and receipt.get("appSha256Before") == receipt.get("appSha256After") == APP
                and receipt.get("testSha256Before") == receipt.get("testSha256After") == test
                and receipt.get("testIdentityVerified") is True and receipt.get("preflightConfirmed") is True)
    if profile != "ISOLATED_ACCOUNTING":
        return False
    app = identity.get("appSha256")
    return (isinstance(app, str) and DIGEST.fullmatch(app) is not None
            and isinstance(test, str) and DIGEST.fullmatch(test) is not None and
            receipt.get("appSha256Before") == app and receipt.get("testSha256Before") == test and
            receipt.get("testIdentityVerified") is True and receipt.get("preflightConfirmed") is True)


def journal_result(android, final_published, stop_ordered, final):
    journal = only(android, "journal")
    details = matching(android, "journal_entry")
    counts = Counter()
    detailed = True
    counts_valid = True
    for entry in details:
        failure = measure(entry, "failure")
        key = failure.get("category")
        repeats = entry.get("counts")
        if isinstance(key, str) and key in JOURNAL_FIELDS["category"] and integer(repeats) and repeats > 0:
            counts[key] += repeats
        else:
            counts_valid = False
        detailed &= (isinstance(entry.get("phase"), str) and entry["phase"] in VPN_PHASES and
                     all(isinstance(failure.get(field), str) and failure[field] in values
                         for field, values in JOURNAL_FIELDS.items()))
    counters = journal.get("byCategory")
    quantitative = (stop_ordered and ordered_records(android, final, *details, journal) and
                    journal.get("finished") is True and journal.get("storageError") is False and
                    integer(journal.get("dropped")) and journal["dropped"] == 0 and counts_valid and
                    integer(journal.get("details")) and len(details) == journal["details"] and
                    isinstance(counters, dict) and all(integer(value) for value in counters.values()) and
                    counts == counters and integer(journal.get("total")) and integer(final_published.get("errors")) and
                    sum(counts.values()) == journal["total"] == final_published["errors"])
    diagnostic = quantitative and detailed and journal.get("completeRecords") is True
    return {"journal": "COMPLETE" if diagnostic else "INCOMPLETE",
            "journalCounts": "COMPLETE" if quantitative else "INCOMPLETE",
            "journalDetails": "COMPLETE" if diagnostic else "INCOMPLETE",
            "categoryCountsObserved": dict(counts)}


def summarize(method, android, fixture, receipt, identity=None, *, stock_source=STOCK_FALLBACK):
    capture = only(android, "relay_capture")
    admission = only(android, "admission")
    profile = all(admission.get(key) is True for key in ("profile", "uidMatches", "vpnAbsent", "consent"))
    app_identity = verified_pair(receipt, admission, identity, stock_source=stock_source)
    fixture_closed = fixture_stream_closed(fixture)
    relay_rows = matching(android, "relay")
    capture_pos = next((index for index, row in enumerate(android) if row is capture), len(android))
    positioned = [index for index, row in enumerate(android) if row.get("event") == "relay"]
    capture_order = (all(index > capture_pos for index in positioned) and
                     all(integer(row.get("captureIndex")) and row["captureIndex"] == index
                         and row["ms"] >= capture.get("ms", -1) for index, row in enumerate(relay_rows))
                     and [row["ms"] for row in relay_rows] == sorted(row["ms"] for row in relay_rows))
    scoped = (method != "INCOMPLETE" and profile and fixture_closed and capture.get("complete") is True
              and count_is(capture.get("rows"), len(relay_rows)) and count_is(capture.get("foreignRows"), 0)
              and capture_order)
    baseline = only(android, "sample", phase="baseline")
    route = only(android, "route")
    direct_echo = only(android, "echo", attempt=0)
    direct_eof = only(android, "client_eof", attempt=0)
    vpn_echo = only(android, "echo", attempt=1)
    observation_order = {
        0: ordered_records(android, admission, direct_echo, direct_eof),
        1: ordered_records(android, admission, direct_echo, direct_eof, route, baseline, vpn_echo),
    }
    observed = {}
    partial = {}
    for attempt in (0, 1):
        count, end, unique = fixture_receipts(fixture, attempt)
        echo = only(android, "echo", attempt=attempt)
        first = matching(android, "relay", attempt=attempt, phase="first-read")
        outcomes = matching(android, "relay", attempt=attempt, phase="outcome")
        outcome = outcomes[0] if len(outcomes) == 1 else {}
        pair = (outcome.get("sent"), outcome.get("received")) if outcomes else ZERO
        endpoint = end.get("fingerprint")
        eof_evidence = only(android, "client_eof", attempt=attempt)
        completed = (end.get("exact") is True and end.get("eof") is True and
                     eof_evidence.get("observed") is True and integer(eof_evidence.get("ms")) and
                     integer(echo.get("ms")) and echo["ms"] <= eof_evidence["ms"] <= capture.get("ms", -1))
        ordered = (len(first) == 1 and len(outcomes) == 1 and
                   integer(first[0].get("captureIndex")) and integer(outcome.get("captureIndex")) and
                   first[0]["captureIndex"] < outcome["captureIndex"])
        fields = dict(client_echo_exact=echo.get("matched") is True, fixture_attempts=count,
                      fixture_echo_exact=end.get("nonceMatched") is True and
                      all(count_is(end.get(key), 5) for key in ("rx", "tx")),
                      evidence_complete=scoped and observation_order[attempt] and unique and app_identity and completed,
                      direct_endpoint_match=bool(endpoint and echo.get("client") == endpoint),
                      relay_endpoint_match=bool(endpoint and echo.get("relay") == endpoint
                                                and count_is(echo.get("candidateCount"), 1)),
                      relay_first_reads=len(first), relay_outcomes=len(outcomes), relay_payload=pair,
                      same_generation=(ordered and
                                       integer(first[0].get("bytes")) and 1 <= first[0]["bytes"] <= 5 and
                                       first[0].get("sameGeneration") is True and outcome.get("sameGeneration") is True
                                       and all(integer(value) for value in pair)))
        observed[attempt] = fields, end, echo
        partial[str(attempt)] = {"clientEcho": fields["client_echo_exact"], "fixtureEcho": fields["fixture_echo_exact"],
                                 "clientEndpointMatch": fields["direct_endpoint_match"],
                                 "relayEndpointMatch": fields["relay_endpoint_match"], "completeExchange": completed,
                                 "orderedRelayPair": ordered}

    match = only(android, "sample", phase="live_match")
    end = only(android, "sample", phase="window_end")
    live = match or end
    final = only(android, "sample", phase="after_stop")
    stop = only(android, "stop")
    proof = only(android, "io_complete", attempt=1)
    io_at = proof.get("observedMs")
    sample_at = live.get("ms")
    raw_time = observed_interval(live, "raw")
    published_time = observed_interval(live, "published")
    vpn_end, vpn_echo = observed[1][1:]
    eof = only(android, "client_eof", attempt=1)
    deadline = vpn_echo.get("deadlineMs")
    echo_at = vpn_echo.get("echoObservedMs")
    deadline_valid = (integer(deadline) and integer(echo_at) and echo_at <= vpn_echo["ms"]
                      and deadline - echo_at == DEADLINE)
    timing_proven = (deadline_valid and integer(io_at) and integer(proof.get("ms")) and
                     integer(eof.get("ms")) and integer(baseline.get("ms")) and
                     baseline["ms"] <= vpn_echo["ms"] <= eof["ms"] <= io_at <= proof["ms"] <= deadline and
                     ordered_records(android, baseline, vpn_echo, eof, proof, live, stop) and
                     proof.get("withinDeadline") is True)
    stop_ordered = (ordered_records(android, stop, final) and
                    stop.get("requestIssued") is True and integer(stop.get("requestedMs")) and
                    stop["requestedMs"] <= stop["ms"] <= final.get("ms", -1) and
                    final.get("controllerState") == "Idle")
    handshake_complete = (vpn_end.get("exact") is True and vpn_end.get("eof") is True and eof.get("observed") is True)
    handshake_before_stop = (handshake_complete and ordered_records(android, vpn_echo, eof, stop) and
                             integer(eof.get("ms")) and integer(stop.get("requestedMs")) and
                             eof["ms"] <= stop["requestedMs"])
    io_complete = (handshake_complete and
                   integer(io_at) and integer(stop.get("requestedMs")) and stop["requestedMs"] >= io_at)
    final_published = measure(final, "published")
    final_raw_time = observed_interval(final, "raw")
    final_published_time = observed_interval(final, "published")
    final_readings_ordered = bool(stop_ordered and final_raw_time and final_published_time and
                                  stop["ms"] <= final_published_time[0] <= final_published_time[1] <= final_raw_time[0])
    drain = (final_readings_ordered and stop.get("restored") is True and
             stop.get("idle") is True and stop.get("vpnAbsent") is True and
             final_published.get("generation") == "same" and final_published.get("finalized") is True and
             final_published.get("running") is False and count_is(final_published.get("connections"), 0) and
             all(count_is(measure(final, "raw").get(key), 0) for key in ("activeTcp", "activeUdp", "pending")))
    direct_clean = (observed[0][1].get("exact") is True and observed[0][1].get("eof") is True and
                    only(android, "client_eof", attempt=0).get("observed") is True)
    restoration = (isinstance(identity, dict) and receipt.get("appSha256After") == identity.get("appSha256")
                   and receipt.get("restorationConfirmed") is True
                   and receipt.get("testSha256After") == identity.get("testSha256"))
    publisher = True if (app_identity and valid_active(baseline) and valid_active(live) and
                         all(sample.get("publisher") == "GUARDED_SOURCE" for sample in (baseline, live))) else None
    relay_owner = live.get("sameRelayOwner")
    owners_match = relay_owner if (type(relay_owner) is bool and baseline.get("sameRelayOwner") is relay_owner
                                   and all(sample.get("sameOwnerGeneration") is True for sample in
                                           (baseline, live))) else None
    raw_key = "relayRaw" if owners_match is False else "raw"
    raw_base = measure(baseline, raw_key)
    raw_drain = measure(final, raw_key)
    opens = [delta(raw_base, measure(record, raw_key), "openedTcp", "openedUdp")
             for record in (live, final)]
    published_base = measure(baseline, "published")
    published_live = measure(live, "published")
    public_opens = [delta(published_base, measure(record, "published"), "openedTcp", "openedUdp")
                    for record in (live, final)]
    clean_baseline = (count_is(capture.get("prepares"), 1) and count_is(capture.get("rows"), 2)
                      and all(count_is(raw_base.get(key), 0) for key in ("activeTcp", "activeUdp", "pending"))
                      and count_is(published_base.get("connections"), 0))
    # A published zero opening can itself be stale. The observed raw owner must have exactly one opening.
    isolated = (clean_baseline and opens[0] == (1, 0) and public_opens[0] in ((0, 0), (1, 0))
                and all(record.get("physicalNetworkStillPresent") is True for record in (baseline, live)))
    isolated_final = clean_baseline and opens[1] == (1, 0) and public_opens[1] in ((0, 0), (1, 0))
    final_owner = (app_identity and restoration and baseline.get("sameRelayOwner") is True and
                   final.get("sameRelayOwner") is True and final.get("sameOwnerGeneration") is True and
                   baseline.get("publisher") == final.get("publisher") == "GUARDED_SOURCE")
    tun = delta(published_base, published_live, "tunSent", "tunReceived")
    intervals_consistent = not (raw_time and published_time) or published_time[1] <= raw_time[0]
    sample_proven = (io_complete and timing_proven and intervals_consistent and integer(sample_at) and
                     sample_at <= stop["requestedMs"] and valid_active(live))
    raw_after_io = bool(sample_proven and raw_time and raw_time[0] >= io_at)
    published_after_io = bool(sample_proven and published_time and published_time[0] >= io_at)
    preconditions = dict(raw_owner_match=owners_match, publish_owner_match=publisher, window_isolated=isolated,
        io_completed=io_complete, raw_sample_after_io=raw_after_io, published_sample_after_io=published_after_io,
        raw_deadline_elapsed=bool(end and raw_after_io and raw_time[0] >= deadline),
        publication_deadline_elapsed=bool(end and published_after_io and published_time[0] >= deadline),
        live_sample_by_deadline=bool(match and published_after_io and published_time[1] <= deadline),
        live_tun_pairs_advanced=bool(tun and min(tun) > 0), drain_verified=drain,
        final_ownership_proven=final_owner, final_window_isolated=isolated_final,
        io_completed_by_final=handshake_before_stop and drain,
        raw_live=delta(measure(baseline, "raw"), measure(live, "raw"), "sent", "received"),
        raw_after_drain=delta(measure(baseline, "raw"), raw_drain, "sent", "received"),
        raw_final=delta(measure(baseline, "raw"), measure(final, "finalRaw"), "sent", "received"),
        published_live=delta(published_base, published_live, "sent", "received"),
        published_final=delta(published_base, final_published, "sent", "received"))
    direct = path(Exchange(**observed[0][0], **preconditions))
    vpn = Exchange(**observed[1][0], **preconditions)
    control_ok = direct == "A_DIRECT" and direct_clean and route.get("result") == "PASS"
    relay_ok = control_ok and path(vpn) == "RELAY_CONFIRMED"
    verdict = classify(vpn) if control_ok else "UNRESOLVED_CONTROL_OR_ROUTE"

    return {"method": method, "directControl": direct if direct_clean else "INCOMPLETE",
            "vpnAttribution": path(vpn), "accounting": verdict,
            "liveAccounting": classify_live(vpn) if relay_ok else "UNRESOLVED",
            "finalAccounting": classify_final(vpn) if relay_ok else "UNRESOLVED",
            "witnesses": preconditions, "pairIdentityVerified": app_identity, "observations": partial,
            "stop": "PASS" if drain and app_identity and restoration else "INCOMPLETE",
            **journal_result(android, final_published, final_readings_ordered and app_identity, final)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("instrumentation", "fixture", "receipt", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--identity", type=Path)
    args = parser.parse_args()
    if any(path.stat().st_size > 1_048_576 for path in (args.instrumentation, args.fixture, args.receipt)):
        parser.error("Вход превысил предел локального экспорта")
    android, method = verify_instrumentation(args.instrumentation.read_text(encoding="utf-8-sig"))
    fixture = [read_json(line) for line in args.fixture.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    receipt = read_json(args.receipt.read_text(encoding="utf-8-sig"))
    identity = read_json(args.identity.read_text(encoding="utf-8-sig")) if args.identity else None
    result = summarize(method, android, fixture, receipt, identity)
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(result, file, ensure_ascii=False, indent=2)
        file.write("\n")


if __name__ == "__main__":
    main()
