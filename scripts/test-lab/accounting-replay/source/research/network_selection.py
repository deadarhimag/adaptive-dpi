"""Join pre-connect observations with the accepted, independent TCP/accounting oracle."""

import argparse
import json
from pathlib import Path

from collect_accounting import integer, matching, summarize, verify_instrumentation


MODES = ("ORDINARY", "OWN_VPN")
KINDS = {"NONE", "UNKNOWN", "WIFI", "OTHER", "OWN_VPN", "OTHER_VPN"}
UID_STATUS = {"AVAILABLE", "BLOCKED", "UNBLOCKED", "UNOBSERVED", "UNAVAILABLE"}


def selection(rows, accounting, expected):
    result = {"expectedMode": expected, "outcome": "UNRESOLVED", "networkEvidence": "INCOMPLETE"}
    if expected not in MODES or accounting.get("pairIdentityVerified") is not True:
        return result
    stages = [(idx, row) for idx, row in enumerate(rows) if row.get("event") in ("socket_network", "socket_stage")
              and row.get("attempt") == 1]
    labels = [row.get("phase") if row["event"] == "socket_network" else row.get("stage") for _, row in stages]
    expected_order = ["before_create", "before_connect", "connect"] if expected == "ORDINARY" else [
        "before_create", "bind", "before_connect", "connect"]
    if not labels or labels != expected_order[:len(labels)]:
        return result
    read = [row for _, row in stages if row["event"] == "socket_network"]
    if not all(row.get("mode") == expected and row.get("sameRunningGeneration") is True and
               row.get("active") in KINDS and row.get("bound") in KINDS and
               row.get("uidCallback") in UID_STATUS and
               integer(row.get("readStartedMs")) and integer(row.get("ms")) and row["readStartedMs"] <= row["ms"] and
               integer(row.get("visibleVpnRoutes")) and type(row.get("ownVpnRoute")) is bool and
               (not row["ownVpnRoute"] or row["visibleVpnRoutes"] == 1) and
               all(type(row.get(field)) is bool if row["ownVpnRoute"] else row.get(field) is None
                   for field in ("vpnInternet", "vpnValidated")) for row in read):
        return result
    last_end = None
    for _, row in stages:
        if not integer(row.get("ms")):
            return result
        start = row["readStartedMs"] if row["event"] == "socket_network" else row["ms"]
        if last_end is not None and start < last_end:
            return result
        last_end = row["ms"]
    result["networkEvidence"] = "READS_AGREE" if len(read) == 2 and all(row.get("stableRead") is True for row in read) and all(
        read[0].get(field) == read[1].get(field) for field in (
            "active", "bound", "uidCallback", "visibleVpnRoutes", "ownVpnRoute", "vpnInternet", "vpnValidated")) else "PARTIAL_OR_CHANGED"
    result["observations"] = read
    terminal = stages[-1][1]
    if terminal["event"] != "socket_stage":
        return result
    if any(row.get("result") != "PASS" for _, row in stages[:-1] if row["event"] == "socket_stage"):
        return result
    if terminal.get("result") in ("FAIL", "UNAVAILABLE"):
        if accounting.get("method") == "FAIL" and not matching(rows, "echo", attempt=1):
            result["outcome"] = f"{labels[-1].upper()}_{terminal['result']}"
        return result
    if labels != expected_order or terminal.get("result") != "PASS":
        return result
    if expected == "OWN_VPN" and not all(row["ownVpnRoute"] and row.get("stableRead") is True and
                                        row["uidCallback"] == "UNBLOCKED" for row in read):
        return result
    echo_indices = [idx for idx, row in enumerate(rows) if row.get("event") == "echo" and row.get("attempt") == 1]
    if len(echo_indices) != 1 or echo_indices[0] <= stages[-1][0] or accounting.get("directControl") != "A_DIRECT":
        return result
    path = accounting.get("vpnAttribution")
    if path == "RELAY_CONFIRMED":
        result["outcome"] = "RELAY_CONFIRMED"
    elif path == "A_DIRECT":
        result["outcome"] = "A_DIRECT" if expected == "ORDINARY" else "BOUND_ATTEMPT_DIRECT_DISCREPANCY"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("instrumentation", "fixture", "receipt", "identity", "output"):
        parser.add_argument(argument, type=Path)
    parser.add_argument("--mode", choices=MODES, required=True)
    parser.add_argument("--expected-source-sha256", required=True, help="SHA-256 из принятого манифеста кандидата")
    args = parser.parse_args()
    rows, method = verify_instrumentation(args.instrumentation.read_text(encoding="utf-8-sig"))
    fixture = [json.loads(line) for line in args.fixture.read_text(encoding="utf-8-sig").splitlines()]
    receipt = json.loads(args.receipt.read_text(encoding="utf-8-sig"))
    identity = json.loads(args.identity.read_text(encoding="utf-8-sig"))
    accounting = summarize(method, rows, fixture, receipt, identity, stock_source=args.expected_source_sha256)
    with args.output.open("x", encoding="utf-8") as file:
        json.dump({"selection": selection(rows, accounting, args.mode), "accounting": accounting}, file, indent=2)
        file.write("\n")


if __name__ == "__main__":
    main()
