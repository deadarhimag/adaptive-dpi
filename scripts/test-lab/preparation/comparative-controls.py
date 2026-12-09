"""Local control and replay for TCP series and UDP framing under socket backpressure."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import platform
import select
import socket
import sys
import time


TCP_PROFILE = "four-tcp-flows-sixteen-frames"
UDP_PROFILE = "udp-framing-with-separate-tcp-backpressure"
PRESSURE_PAYLOAD = bytes(range(256)) * 8192
PROOF_POLL_SECONDS = 0.03
PRESSURE_FIELDS = ("sndBufferBytes", "rcvBufferBytes", "acceptedBytes")
PRESSURE_MAX_AGE_NS = int(PROOF_POLL_SECONDS * 1_000_000_000)


def require(condition, explanation):
    if not condition:
        raise ValueError(explanation)


def configure_listener(hev, listener, family):
    listener.bind(("::1" if family == socket.AF_INET6 else "127.0.0.1", 0))
    listener.settimeout(hev.TIMEOUT)
    listener.listen(hev.SERIES_FLOWS)


def fixture(hev, listener):
    progress, completed = {}, set()
    upstream = hev.series_accept(listener, timing=progress, completed=completed)
    return {"upstream": upstream, "fixtureProgressNs": progress, "fixtureCompleted": sorted(completed)}


def tcp_control(hev, family):
    client_state = {}
    with socket.socket(family) as listener, ThreadPoolExecutor(max_workers=1) as pool:
        configure_listener(hev, listener, family)
        server = pool.submit(fixture, hev, listener)
        client = hev.series_client(listener.getsockname()[:2], operations=client_state)
        upstream = server.result(timeout=hev.TIMEOUT)
    return {"scope": "native-loopback", "family": "IPv6" if family == socket.AF_INET6 else "IPv4",
            **upstream, "downstream": client, "clientTerminal": client_state,
            "listenerClosed": listener.fileno() == -1}


def save(path, data):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2)
        stream.write("\n")


def standalone_fixture(hev, family, directory, name):
    directory.mkdir()
    with socket.socket(family) as listener:
        configure_listener(hev, listener, family)
        save(directory / "ready.json", {"profile": TCP_PROFILE, "family": name,
                                       "address": listener.getsockname()[0], "port": listener.getsockname()[1]})
        result = fixture(hev, listener)
    save(directory / "fixture.json", {"profile": TCP_PROFILE, "family": name, **result,
                                     "listenerClosed": listener.fileno() == -1})


def verify_tcp(hev, row, family):
    require(row["scope"] == "native-loopback" and row["family"] == family, "TCP scope or family changed")
    client = row["downstream"]
    hev.verify_series(row["upstream"], client, hev.SERIES_STEPS)
    names = {str(flow) for flow in range(hev.SERIES_FLOWS)}
    require(row["listenerClosed"] is True and row["fixtureCompleted"] == sorted(names) and
            row["clientTerminal"].keys() == names and row["fixtureProgressNs"].keys() == names,
            "TCP proof lacks fixture or client completion")
    start = client["startedNs"]
    end = start + client["wallNs"]
    for flow in names:
        fixture = row["fixtureProgressNs"][flow]
        client_marks = client["flows"][flow]["progressNs"]
        terminal = row["clientTerminal"][flow]
        require(len(fixture) == len(client_marks) == hev.SERIES_STEPS and
                all(type(f) is int and type(c) is int and start <= f <= c <= end
                    for f, c in zip(fixture, client_marks, strict=True)) and
                all(a < b for a, b in zip(client_marks, client_marks[1:])) and
                all(a < b for a, b in zip(fixture, fixture[1:])), "TCP exchange timing or endpoint order changed")
        require(terminal["operation"] == "completed" and terminal["completedExchanges"] == hev.SERIES_STEPS and
                client_marks[-1] <= terminal["startedNs"] <= end,
                "client did not confirm both terminal operations")


def fill_to_backpressure(writer):
    writer.setblocking(False)
    submitted = 0
    end = time.monotonic() + 2
    while submitted < len(PRESSURE_PAYLOAD) and time.monotonic() < end:
        try:
            written = writer.send(PRESSURE_PAYLOAD[submitted:submitted + 4096])
            require(written > 0, "TCP writer stopped before confirmed pressure")
            submitted += written
        except BlockingIOError:
            if not select.select([], [writer], [], PROOF_POLL_SECONDS)[1]:
                return submitted
    raise ValueError("could not demonstrate bounded TCP socket backpressure")


def udp_pressure_window(udp, settings):
    family = udp.FAMILIES[settings[0]]
    native = udp.hev.native
    with native.pair(family, "tcp") as (writer, reader):
        writer.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        reader.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        sndbuf = writer.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF)
        rcvbuf = reader.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF)
        amount = fill_to_backpressure(writer)
        blocked_at = time.monotonic_ns()
        require(not select.select([], [writer], [], 0)[1], "TCP writer was writable at UDP window start")
        start = time.monotonic_ns()
        observed = udp.window(*settings)
        finish = time.monotonic_ns()
        require(not select.select([], [writer], [], 0)[1], "TCP writer was writable at UDP window end")
        release = time.monotonic_ns()
        writer.settimeout(native.TIMEOUT_SECONDS)
        writer.shutdown(socket.SHUT_WR)
        payload = native.drain_stream(reader, PRESSURE_PAYLOAD[:amount])
        reader.shutdown(socket.SHUT_WR)
        require(writer.recv(1) == b"", "TCP peer did not confirm EOF")
    return {"udp": observed, "pressure": {"wouldBlock": True, "nonWritableAtStart": True,
                                          "nonWritableAtEnd": True, "receiverReadStartedNs": release,
                                          "blockedAtNs": blocked_at, "windowStartNs": start,
                                          "windowFinishNs": finish, "sndBufferBytes": sndbuf,
                                          "rcvBufferBytes": rcvbuf, "acceptedBytes": amount,
                                          "fixturePayload": payload, "bidirectionalEof": True,
                                          "closedTcpEndpoints": sum(sock.fileno() == -1 for sock in (writer, reader))}}


def verify_udp_pressure(udp, rows, system):
    udp.verify([row["udp"] for row in rows], require_process=system == "Linux")
    for row in rows:
        p = row["pressure"]
        require(all(p[k] is True for k in ("wouldBlock", "nonWritableAtStart", "nonWritableAtEnd", "bidirectionalEof")),
                "TCP backpressure or EOF unconfirmed")
        ticks = [p[k] for k in ("blockedAtNs", "windowStartNs", "windowFinishNs", "receiverReadStartedNs")]
        require(all(type(i) is int for i in ticks) and 0 <= ticks[0] <= ticks[1] < ticks[2] <= ticks[3]
                and row["udp"]["wallNs"] <= ticks[2] - ticks[1], "UDP window is outside the pressure interval")
        require(ticks[0] > 0 and 0 < ticks[1] - ticks[0] <= PRESSURE_MAX_AGE_NS,
                "TCP backpressure observation is absent or stale at UDP window start")
        count = p["acceptedBytes"]
        require(type(count) is int and 0 < count < len(PRESSURE_PAYLOAD) and p["closedTcpEndpoints"] == 2 and
                all(type(p[k]) is int and p[k] > 0 for k in ("sndBufferBytes", "rcvBufferBytes")),
                "missing TCP pressure bytes, buffer or release evidence")
        require(p["fixturePayload"] == {"bytes": count, "sha256": hashlib.sha256(PRESSURE_PAYLOAD[:count]).hexdigest()},
                "pressure TCP sink did not receive the exact accepted bytes")

    # udp.verify has already fixed the order and identity of both arms in each pair.
    for first, second in zip(rows[::2], rows[1::2], strict=True):
        require(all(first["pressure"][key] == second["pressure"][key] for key in PRESSURE_FIELDS),
                "TCP backpressure loads differ within the UDP comparison pair")


def pressure_controls(udp, rows, system):
    def change_count(pressure):
        count = pressure["acceptedBytes"] - 1
        pressure.update(acceptedBytes=count, fixturePayload={
            "bytes": count, "sha256": hashlib.sha256(PRESSURE_PAYLOAD[:count]).hexdigest()})

    mutations = {
        "unequal-send-buffer": lambda p: p.update(sndBufferBytes=p["sndBufferBytes"] + 1),
        "unequal-receive-buffer": lambda p: p.update(rcvBufferBytes=p["rcvBufferBytes"] + 1),
        "unequal-accepted-bytes-valid-digest": change_count,
        "zero-blocked-mark": lambda p: p.update(blockedAtNs=0),
        "stale-blocked-mark": lambda p: p.update(blockedAtNs=p["windowStartNs"] - PRESSURE_MAX_AGE_NS - 1),
    }
    results = {}
    for name, mutate in mutations.items():
        altered = deepcopy(rows)
        mutate(altered[0]["pressure"])
        try:
            verify_udp_pressure(udp, altered, system)
        except ValueError as error:
            results[name] = str(error)
        else:
            raise ValueError(f"pressure control accepted {name}")
    return results


def controls(udp, tcp, rows, system):
    cases = (
        ("tcp-equal-length-corruption", tcp, lambda r: r["downstream"]["flows"]["0"].update(sha256="0" * 64)),
        ("tcp-missing-final-frame", tcp, lambda r: r["downstream"]["flows"]["0"]["exchangeNs"].pop()),
        ("tcp-missing-eof", tcp, lambda r: r["clientTerminal"]["0"].update(operation="await-eof")),
        ("tcp-wrong-family", tcp, lambda r: r.update(family="IPv6")),
        ("udp-without-blocking", rows, lambda r: r[0]["pressure"].update(wouldBlock=False)),
        ("udp-after-tcp-release", rows, lambda r: r[0]["pressure"].update(receiverReadStartedNs=0)),
        ("udp-pressure-leak", rows, lambda r: r[0]["pressure"].update(closedTcpEndpoints=1)),
        ("udp-pressure-payload-corruption", rows, lambda r: r[0]["pressure"]["fixturePayload"].update(sha256="0" * 64)),
        ("udp-pressure-missing-eof", rows, lambda r: r[0]["pressure"].update(bidirectionalEof=False)),
        ("udp-missing-exchange", rows, lambda r: r[0]["udp"]["operations"].pop()),
        ("udp-duplicate-exchange", rows, lambda r: r[0]["udp"]["operations"].append(r[0]["udp"]["operations"][0])),
    )
    result = {}
    for name, original, mutate in cases:
        altered = deepcopy(original)
        mutate(altered)
        try:
            if original is tcp:
                verify_tcp(udp.hev, altered, "IPv4")
            else:
                verify_udp_pressure(udp, altered, system)
        except ValueError as error:
            result[name] = str(error)
        else:
            raise ValueError(f"control accepted {name}")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path, help="directory of the accepted sources")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--output", type=Path)
    action.add_argument("--verify", type=Path)
    action.add_argument("--serve-fixture", type=Path, metavar="NEW_EVIDENCE_DIRECTORY")
    parser.add_argument("--fixture-family", choices=("IPv4", "IPv6"))
    parser.add_argument("--expected-platform", choices=("Linux", "Windows"),
                        help="platform from a separately verified environment receipt for replay")
    args = parser.parse_args()
    lab = args.project.resolve(strict=True) / "scripts/test-lab"
    sys.path.insert(0, str(lab))
    import hev_tun as hev
    udp = hev.load_script("accepted_udp_model", lab / "udp-arm-comparison.py")
    if args.expected_platform and not args.verify:
        parser.error("--expected-platform applies only to replay")
    if args.serve_fixture:
        if not args.fixture_family:
            parser.error("--serve-fixture requires --fixture-family")
        standalone_fixture(hev, udp.FAMILIES[args.fixture_family], args.serve_fixture, args.fixture_family)
        return
    if args.fixture_family:
        parser.error("--fixture-family requires --serve-fixture")
    if args.verify:
        report = json.loads(args.verify.read_bytes())
    else:
        require(not args.output.exists(), "use a new output file")
        system = platform.system()
        require(system in ("Linux", "Windows"), "unsupported measurement platform")
        tcp = {n: tcp_control(hev, family) for n, family in udp.FAMILIES.items()}
        rows = [udp_pressure_window(udp, match) for match in udp.planned()]
        report = {"platform": system, "tcpProfile": TCP_PROFILE, "udpProfile": UDP_PROFILE,
                  "tcp": tcp, "windows": rows, "controls": controls(udp, tcp["IPv4"], rows, system)}
    expected_platform = args.expected_platform or platform.system()
    require(expected_platform in ("Linux", "Windows") and report["platform"] == expected_platform,
            "receipt platform does not match the expected environment")
    require(report["tcpProfile"] == TCP_PROFILE and report["udpProfile"] == UDP_PROFILE and
            set(report["tcp"]) == set(udp.FAMILIES), "unexpected receipt boundary or family coverage")
    for family, row in report["tcp"].items():
        verify_tcp(hev, row, family)
    verify_udp_pressure(udp, report["windows"], report["platform"])
    require(report["controls"] == controls(udp, report["tcp"]["IPv4"], report["windows"], report["platform"]),
            "negative control receipts differ independently")
    additional = pressure_controls(udp, report["windows"], report["platform"])
    if args.output:
        report["pressureControls"] = additional
        save(args.output, report)
    elif "pressureControls" in report:
        require(report["pressureControls"] == additional, "pressure control receipts differ independently")
    print(f"TCP controls: {len(report['tcp'])}; UDP pressure windows: {len(report['windows'])}; "
          f"legacy/recent rejected mutations: {len(report['controls'])}/{len(additional)}")


if __name__ == "__main__":
    main()
