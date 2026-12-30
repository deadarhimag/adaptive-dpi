"""Compare simultaneous lwIP and HEV flows with their native loopback control."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from contextlib import ExitStack
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time

import hev_tun as hev


UDP_COUNTS = (2, 8)
UDP = hev.native.udp_vectors()


def tcp_payloads():
    return [(hev.series_frame(index, 0), hev.series_frame(index, 0, reverse=True)) for index in range(2)]


def udp_payloads(count):
    return [tuple(bytes([index]) + payload[1:] for payload in pair)
            for pair in UDP if all(pair) for index in range(count)]


def profile_name(family, count, candidate):
    return f"{family}-udp{count}-{candidate}"


def verify_flow_coverage(row, count):
    """Align the endpoint observations with the exact request and response vectors."""
    for protocol, pairs, rounds in (("tcp", 2, 2), ("udp", count, len(udp_payloads(count)) // count)):
        flows = row[f"{protocol}Flows"]
        wanted = [[index, index] for _ in range(rounds) for index in range(pairs)]
        claimed = row["tcpConnections" if protocol == "tcp" else "udpAssociations"]
        if (type(claimed) is not int or claimed != pairs or not isinstance(flows, list)
                or any(not isinstance(item, list) or len(item) != 2 or any(type(value) is not int for value in item)
                       for item in flows)
                or flows != wanted):
            raise ValueError(f"{protocol.upper()} flow coverage or payload association differs from the profile")


def check_stop(path, minimum_ticks):
    completion = re.fullmatch(r"stopObserved=1 netifRemoved=1 externalFdRetained=1 timerTicks=(\d+)\s*",
                              path.read_text(encoding="ascii"))
    if not completion or int(completion[1]) < minimum_ticks:
        raise ValueError("missing direct lwIP timer or cleanup proof")


def bind_socket(lifetime, family, kind):
    peer = lifetime.enter_context(socket.socket(family, kind))
    peer.bind(("::1" if family == socket.AF_INET6 else "127.0.0.1", 0))
    peer.settimeout(hev.TIMEOUT)
    if kind == socket.SOCK_STREAM:
        peer.listen(2)
    return peer


# Separate matched-load profile: two persistent TCP streams and two UDP associations.
CONTINUOUS_ASSOCIATIONS = 2


def continuous_vectors():
    vectors = udp_payloads(CONTINUOUS_ASSOCIATIONS)
    for step in range(hev.LONG_STEPS):
        offset = step * CONTINUOUS_ASSOCIATIONS % len(vectors)
        yield step, vectors[offset:offset + CONTINUOUS_ASSOCIATIONS]


def verify_continuous(row):
    expected_tcp = {
        str(flow): [[hev.native.verify_payload(frame, frame) for frame in
                    (hev.series_frame(flow, step), hev.series_frame(flow, step, reverse=True))]
                    for step in range(hev.LONG_STEPS)] for flow in range(2)
    }
    expected_udp = [[hev.native.verify_payload(data, data) for pair in vectors for data in pair]
                    for _, vectors in continuous_vectors()]
    if (row["tcp"] != expected_tcp or row["udp"] != expected_udp
            or row["tcpFlows"] != 2 or row["udpAssociations"] != CONTINUOUS_ASSOCIATIONS
            or row["terminal"] != ["eof"] * 4):
        raise ValueError("continuous profile changed data, flow coverage or EOF")
    marks = row["completedNs"]
    if (len(marks) != hev.LONG_STEPS or any(type(value) is not int for value in marks)
            or any(not 0 < high - low <= 2_000_000_000 for low, high in zip(marks, marks[1:]))
            or not (hev.LONG_STEPS - 1) * int(hev.SERIES_PERIOD * 1e9) <= marks[-1] - marks[0]
                   <= hev.LONG_WALL_SECONDS * 1_000_000_000):
        raise ValueError("continuous profile missing useful progress or exceeded timing limits")


class ContinuousWindowError(ValueError):
    def __init__(self, error, facts):
        super().__init__(str(error) or type(error).__name__)
        self.facts = facts


def continuous_transfer(clients, fixtures, udp, tcp_endpoints, observe):
    tcp = {str(flow): [] for flow in range(2)}
    datagrams, marks, terminal = [], [], []
    step, operation = 0, "start"
    association = None
    try:
        for step, vectors in continuous_vectors():
            if step:
                time.sleep(hev.SERIES_PERIOD)
            for flow, (client, peer) in enumerate(zip(clients, fixtures, strict=True)):
                operation = f"tcp-request-{flow}"
                request = hev.series_frame(flow, step)
                client.sendall(request)
                seen = hev.native.drain_stream(peer, request, require_eof=False)
                tcp[str(flow)].append([seen])
            operation = "udp-exchanges"
            replies, associations = udp(vectors, first=step == 0)
            expected = [[0, 0], [1, 1]]
            if associations != expected:
                association = {"expected": expected, "observed": associations,
                               "verifiedDatagramsInStep": len(replies)}
                raise ValueError("continuous profile changed UDP association")
            datagrams.append(replies)
            for flow, (client, peer) in enumerate(zip(clients, fixtures, strict=True)):
                operation = f"tcp-reply-{flow}"
                reply = hev.series_frame(flow, step, reverse=True)
                peer.sendall(reply)
                tcp[str(flow)][-1].append(hev.native.drain_stream(client, reply, require_eof=False))
            marks.append(time.monotonic_ns())
            if step == hev.LONG_STEPS // 2:
                operation = "resource-sample"
                observe()
        for flow, (client, peer) in enumerate(zip(clients, fixtures, strict=True)):
            operation = f"tcp-eof-{flow}"
            client.shutdown(socket.SHUT_WR)
            hev.native.drain_stream(peer, b"")
            terminal.append("eof")
            peer.shutdown(socket.SHUT_WR)
            hev.native.drain_stream(client, b"")
            terminal.append("eof")
    except (OSError, EOFError, ValueError) as error:
        if operation == "resource-sample":
            raise
        now = time.monotonic_ns()
        raise ContinuousWindowError(error, {
            "stage": operation, "stepIndex": step, "completedSteps": len(marks),
            "expectedSteps": hev.LONG_STEPS, "observedAtNs": now,
            "sinceLastCompletedNs": now - marks[-1] if marks else None,
            "tcpRequestsVerified": {flow: len(rows) for flow, rows in tcp.items()},
            "tcpRepliesVerified": {flow: sum(len(pair) == 2 for pair in rows) for flow, rows in tcp.items()},
            "udpStepsVerified": len(datagrams), "association": association, "observedEofs": len(terminal),
            **hev.failure_context(error, operation),
        }) from error
    return {"tcp": tcp, "udp": datagrams, "completedNs": marks, "terminal": terminal,
            "tcpFlows": len({tcp_endpoints[peer] for peer in fixtures}), "udpAssociations": CONTINUOUS_ASSOCIATIONS}


def lwip_executed_binary(child, expected):
    executable = Path(f"/proc/{child.pid}/exe")
    # Use the same startup window as the existing driver readiness check.
    deadline = time.monotonic() + 0.25
    launcher = None
    while time.monotonic() < deadline:
        hev.driver_ready(child)
        try:
            actual = hev.identity_file(executable)
        except OSError:
            hev.driver_ready(child)
            raise
        hev.driver_ready(child)
        if actual == expected:
            if time.monotonic() < deadline:
                return actual
            break
        if launcher is None:
            launcher = hev.identity_file(Path("/proc/self/exe"))
        if actual != launcher:
            raise ValueError("executed lwIP driver differs from the verified build")
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(0.01, remaining))
    raise ValueError("lwIP driver executable identity was not confirmed before the startup deadline")


def exchange(directory, family, candidate="native", *, count=2, parent=None, workspace=None, continuous=False, window=None):
    if count not in UDP_COUNTS or continuous and count != CONTINUOUS_ASSOCIATIONS:
        raise ValueError("use the two or eight association comparison profile")
    routed = candidate != "native"
    socks = candidate in hev.VARIANTS
    sampled = platform.system() == "Linux"
    with ExitStack() as lifetime, ThreadPoolExecutor(max_workers=1) as pool:
        fixture_family = socket.AF_INET if routed else family
        listener = bind_socket(lifetime, fixture_family, socket.SOCK_STREAM)
        datagrams = bind_socket(lifetime, fixture_family, socket.SOCK_DGRAM)
        clients_udp = [lifetime.enter_context(socket.socket(family, socket.SOCK_DGRAM)) for _ in range(count)]
        for peer in clients_udp:
            peer.settimeout(hev.TIMEOUT)
        # Number each side independently. HEV's SOCKS endpoints need not match the TUN endpoints.
        tcp_clients, tcp_fixtures = {}, {}
        udp_clients, udp_fixtures = {}, {}

        def observed_flow(client_endpoints, fixture_endpoints, client_endpoint, fixture_endpoint):
            return [client_endpoints.setdefault(client_endpoint, len(client_endpoints)),
                    fixture_endpoints.setdefault(fixture_endpoint, len(fixture_endpoints))]

        observations = {}
        controls = []
        child = None

        base = hev.native.cpu_snapshot(sampled)
        executed = None
        started = time.monotonic_ns()
        try:
            if routed:
                diagnostic = directory / "routes.json"
                lifetime.callback(hev.released_tun_snapshot, diagnostic)
                tun = hev.open_tun(parent, lifetime, family, diagnostic=diagnostic,
                                   trial_identity={"trial": directory.name, "candidate": candidate})
                descriptors = os.fstat(tun)
                reader, writer = os.pipe()
                lifetime.callback(os.close, writer)
                target = hev.FAMILIES[family][2]
                tcp_target = udp_target = (target, hev.PORT)
                log_path = directory / "driver.log"
                with os.fdopen(reader, "rb"), log_path.open("xb") as log:
                    if socks:
                        command, inherited = hev.driver_command(
                            candidate, workspace / candidate / "driver", tun, reader, listener.getsockname()[1],
                            directory / "driver.yml", family)
                    else:
                        expected_lwip = verify_build(directory.parent)
                        command = [str(workspace / "lwip-direct"), str(tun), str(reader), str(listener.getsockname()[1]),
                                   str(datagrams.getsockname()[1]), "4" if family == socket.AF_INET else "6"]
                        inherited = (tun, reader)
                    child = subprocess.Popen(command, pass_fds=inherited, stdout=log, stderr=subprocess.STDOUT)
                    if socks:
                        executed = hev.identity_file(Path(f"/proc/{child.pid}/exe"))
                    else:
                        executed = lwip_executed_binary(child, expected_lwip)
            else:
                tcp_target, udp_target = listener.getsockname()[:2], datagrams.getsockname()[:2]

            clients_tcp, fixtures_tcp, observed_tcp, tcp_flows = [], [], [], []
            tcp_endpoints = {}
            sizes_tcp = tcp_payloads()
            for request, _ in sizes_tcp:
                opening = pool.submit(socket.create_connection, tcp_target, hev.TIMEOUT)
                try:
                    accepted, endpoint = listener.accept()
                    peer = lifetime.enter_context(accepted)
                    tcp_endpoints[peer] = endpoint
                    peer.settimeout(hev.TIMEOUT)
                    if socks:
                        hev.handshake(peer, 1, 0, family)
                finally:
                    client = lifetime.enter_context(opening.result(timeout=hev.TIMEOUT))
                # Both endpoint observations belong to the live sockets and survive FIN/EOF.
                tcp_endpoints[client] = client.getsockname()
                if not continuous:
                    hev.native.write_then_close(client, request)
                    observed_tcp.append(hev.native.drain_stream(peer, request))
                    tcp_flows.append(observed_flow(tcp_clients, tcp_fixtures, tcp_endpoints[client], tcp_endpoints[peer]))
                clients_tcp.append(client)
                fixtures_tcp.append(peer)

            if not continuous:
                observations["tcpReceivedNs"] = time.monotonic_ns()
                time.sleep(0.55)  # Hold both TCP responses while lwIP advances its timers.
            for client in clients_udp:
                client.connect(udp_target)
            header = hev.udp_header(family) if socks else b""

            def udp(vectors, *, first):
                observed_udp, udp_flows = [], []
                for sequence, (request, reply) in enumerate(vectors):
                    client = clients_udp[sequence % count]
                    if client.send(request) != len(request):
                        raise ValueError("partial UDP request")
                    if socks and first and sequence < count:
                        control = lifetime.enter_context(listener.accept()[0])
                        control.settimeout(hev.TIMEOUT)
                        hev.handshake(control, 3, datagrams.getsockname()[1], family)
                        controls.append(control)
                    packet, endpoint = datagrams.recvfrom(65535)
                    if socks:
                        packet = hev.parse_fixture_packet(packet, family)
                    observed_udp.append(hev.native.verify_payload(packet, request))
                    datagrams.sendto(header + reply, endpoint)
                    observed_udp.append(hev.native.receive_datagram(client, reply))
                    udp_flows.append(observed_flow(udp_clients, udp_fixtures, client.getsockname(), endpoint))
                return observed_udp, udp_flows

            def observe():
                return (hev.native.process_snapshot(child.pid) if child else None,
                        hev.native.process_snapshot(os.getpid()) if sampled else None)

            if continuous:
                samples = []
                try:
                    sustained = continuous_transfer(clients_tcp, fixtures_tcp, udp, tcp_endpoints,
                                                    lambda: samples.append(observe()))
                except ContinuousWindowError as error:
                    if window is not None:
                        hev.save(directory / "failure.json", {**window, **error.facts})
                    raise
                (middle, fixture), = samples
            else:
                observed_udp, udp_flows = udp(udp_payloads(count), first=True)
                observations["udpFinishedNs"] = time.monotonic_ns()
                middle, fixture = observe()
                for peer, client, (_, reply) in zip(fixtures_tcp, clients_tcp, sizes_tcp, strict=True):
                    hev.native.write_then_close(peer, reply)
                    observed_tcp.append(hev.native.drain_stream(client, reply))
                    tcp_flows.append(observed_flow(tcp_clients, tcp_fixtures, tcp_endpoints[client], tcp_endpoints[peer]))
                observations["tcpFinishedNs"] = time.monotonic_ns()
            if child:
                os.write(writer, b"q")
                if child.wait(timeout=hev.TIMEOUT):
                    raise ValueError("candidate failed bounded cancellation")
                if not os.path.samestat(descriptors, os.fstat(tun)):
                    raise ValueError("candidate invalidated the borrowed TUN descriptor")
                if socks:
                    hev.driver_facts(log_path)
                    if any(control.recv(1) for control in controls):
                        raise ValueError("unexpected data on finished association")
                else:
                    check_stop(log_path, 2)
            hev.native.require_udp_quiet(*clients_udp, datagrams)
        finally:
            if child and child.poll() is None:
                child.kill()
                child.wait(timeout=hev.TIMEOUT)
        if not continuous and not (observations["tcpReceivedNs"] < observations["udpFinishedNs"] < observations["tcpFinishedNs"]):
            raise ValueError("missing actual overlap across TCP and UDP")
    final = hev.native.cpu_snapshot(sampled)
    if continuous:
        sustained.update(candidate=candidate, executedBinary=executed, activeCandidate=middle, activeFixture=fixture,
                         elapsedNs=time.monotonic_ns() - started,
                         cpuNs={key: final[key] - base[key] for key in final})
        try:
            verify_continuous(sustained)
        except ValueError as error:
            failure = {"stage": "verify-continuous", **hev.failure_context(error, "verify-continuous")}
            if window is not None:
                hev.save(directory / "failure.json", {**window, **failure})
            raise ContinuousWindowError(error, failure) from error
        return sustained
    row = {"candidate": candidate, "tcpConnections": len(tcp_fixtures),
           "udpAssociations": len(udp_fixtures), "tcpFlows": tcp_flows, "udpFlows": udp_flows,
           "tcp": observed_tcp, "udp": observed_udp,
            "progress": observations, "elapsedNs": time.monotonic_ns() - started, "activeCandidate": middle,
            "activeFixture": fixture, "executedBinary": executed,
            "cpuBeforeNs": base, "cpuAfterNs": final,
            "cpuNs": {key: final[key] - base[key] for key in final}}

    verify_flow_coverage(row, count)
    return row


def dns_control(family):
    with hev.native.pair(family, "udp") as (client, fixture):
        results = hev.native.udp_exchange(client, fixture, vectors=hev.DNS_VECTORS)
        hev.native.require_udp_quiet(client, fixture)
        return results


def dns_exchange(directory, family, workspace, parent):
    name, _, target, *_ = hev.FAMILIES[family]
    routes = directory / "routes.json"
    log_path = directory / "driver.log"
    executable = workspace / "lwip-direct"
    lifecycle = {"family": name, "stage": "open-tun"}
    lifecycle_path = directory / "driver-lifecycle.json"
    hev.save(lifecycle_path, lifecycle)
    with ExitStack() as lifetime:
        lifetime.callback(hev.released_tun_snapshot, routes)
        tun = hev.open_tun(parent, lifetime, family, diagnostic=routes,
                           trial_identity={"trial": directory.name, "candidate": "lwip-dns"})
        borrowed = os.fstat(tun)
        fixture = bind_socket(lifetime, socket.AF_INET, socket.SOCK_DGRAM)
        client = lifetime.enter_context(socket.socket(family, socket.SOCK_DGRAM))
        client.settimeout(hev.TIMEOUT)
        client.connect((target, hev.DNS_PORT))
        reader, writer = os.pipe()
        lifetime.callback(os.close, writer)
        control = lifetime.enter_context(os.fdopen(reader, "rb"))
        port = str(fixture.getsockname()[1])
        command = [str(executable), str(tun), str(reader), port, port,
                   "4" if family == socket.AF_INET else "6", "--dns"]
        lifecycle["stage"] = "launch"
        with log_path.open("xb") as log:
            child = subprocess.Popen(command, pass_fds=(tun, reader), stdout=log, stderr=subprocess.STDOUT)
            try:
                control.close()
                hev.driver_ready(child, wait=True)
                lifecycle["executedBinary"] = hev.executed_binary(child.pid, verify_build(directory.parent))
                lifecycle["stage"] = "ordinary-port-control"
                original_query = hev.DNS_VECTORS[0][0]
                wrong_port_query = bytes([original_query[0] ^ 1]) + original_query[1:]
                with socket.socket(family, socket.SOCK_DGRAM) as control_client:
                    if control_client.sendto(wrong_port_query, (target, hev.PORT)) != len(wrong_port_query):
                        raise ValueError("ordinary-port control was partially submitted")
                    hev.native.require_udp_quiet(fixture)
                lifecycle["ordinaryPortQuiet"] = True
                lifecycle["stage"] = "dns-transfer"
                results = []
                for query, answer in hev.DNS_VECTORS:
                    if client.send(query) != len(query):
                        raise ValueError("DNS query was partially submitted")
                    request, address = fixture.recvfrom(65535)
                    results.append(hev.native.verify_payload(request, query))
                    if fixture.sendto(answer, address) != len(answer):
                        raise ValueError("DNS answer was partially submitted")
                    results.append(hev.native.receive_datagram(client, answer))
                lifecycle["stage"] = "stop"
                lifecycle["stop"] = hev.stop_driver("lwip", child, writer)
                if child.wait(timeout=hev.TIMEOUT) or not os.path.samestat(borrowed, os.fstat(tun)):
                    raise ValueError("DNS candidate Stop or borrowed TUN descriptor failed")
                check_stop(log_path, 0)
                hev.native.require_udp_quiet(client, fixture)
                lifecycle.update(stage="complete", externalFdRetained=True)
            except BaseException as error:
                lifecycle["problem"] = type(error).__name__
                raise
            finally:
                hev.finalize_driver(child, log_path, lifecycle_path, lifecycle)
    hev.isolated(parent)
    return {"family": name, "port": hev.DNS_PORT, "exchanges": results}


def verify_dns_trial(directory, name, native, expected_binary):
    expected = [hev.native.verify_payload(data, data) for pair in hev.DNS_VECTORS for data in pair]
    row = hev.load(directory / "result.json")
    if native != expected or row != {"family": name, "port": hev.DNS_PORT, "exchanges": expected}:
        raise ValueError("DNS payloads, family or port differ from the oracle")
    lifecycle = hev.load(directory / "driver-lifecycle.json")
    if (lifecycle.get("family") != name or lifecycle.get("stage") != "complete"
            or lifecycle.get("executedBinary") != expected_binary or lifecycle.get("forcedExit") is not False
            or type(lifecycle.get("exitCode")) is not int or lifecycle["exitCode"] != 0
            or lifecycle.get("externalFdRetained") is not True or lifecycle.get("ordinaryPortQuiet") is not True
            or "problem" in lifecycle
            or "diagnosticProblem" in lifecycle or "driverCleanupProblem" in lifecycle
            or lifecycle.get("stop") != {"method": "pipe", "bytesWritten": 1}
            or lifecycle.get("driverLog") != hev.identity_file(directory / "driver.log")):
        raise ValueError("DNS driver identity or Stop receipt differs")
    check_stop(directory / "driver.log", 0)
    routes = hev.load(directory / "routes.json")
    stages = routes["routeStages"]
    if (routes["family"] != name or routes["trial"] != {"trial": directory.name, "candidate": "lwip-dns"}
            or [item["stage"] for item in stages] !=
            ["before", "created", "addrgenmode", "address", "up", "route", "after-release"]
            or any(item["namespace"] != stages[0]["namespace"] or item["namespace"] == routes["parentNamespace"]
                   or len(item["commands"]) != (7 if item["stage"] in {"before", "created", "after-release"} else 8)
                   or any(command.get("exitCode") != 0 for command in item["commands"])
                   for item in stages)):
        raise ValueError("incomplete DNS route evidence")
    for index in (0, 5, 6):   # Before opening TUN, after installing the route, after closing TUN.
        stage = stages[index]
        active = stage["stage"] == "route"
        commands = {tuple(record["command"]): record["stdout"] for record in stage["commands"]}
        interfaces = json.loads(commands.get(("ip", "-j", "link", "show"), "null"))
        expected = {"lo", hev.DEVICE} if active else {"lo"}
        if (not isinstance(interfaces, list) or len(interfaces) != len(expected)
                or {item["ifname"] for item in interfaces} != expected):
            raise ValueError("unexpected interfaces in DNS route evidence")
        for family, _, target, prefix, flag, _ in hev.FAMILIES.values():
            all_routes = json.loads(commands.get(("ip", "-j", flag, "route", "show", "table", "all"), "null"))
            if not isinstance(all_routes, list):
                raise ValueError("missing routes in DNS evidence")
            main_routes = [route for route in all_routes if route.get("table", "main") == "main"]
            hev.check_main_routes(main_routes, target, prefix, flag, active=active and family == name)


def continuous_worker(output, parent, workspace, identity, inputs_current):
    def boundary():
        try:
            hev.isolated(parent)
            if not inputs_current():
                raise ValueError("continuous inputs changed")
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            raise hev.IsolationError("continuous window boundary rejected") from error

    failures = []
    for family, (name, *_) in hev.FAMILIES.items():
        for candidate in ("native", "lwip", *hev.VARIANTS):
            boundary()
            directory = output / f"{name}-{candidate}"
            directory.mkdir()
            window = {"identity": identity, "family": name, "candidate": candidate}
            before = len(os.listdir("/proc/self/fd"))
            try:
                result = exchange(directory, family, candidate, parent=parent, workspace=workspace,
                                  continuous=True, window=window)
            except ContinuousWindowError as error:
                result = None
                if not (directory / "failure.json").is_file():
                    raise
                print(f"{directory.name} functional failure: {error}", file=sys.stderr, flush=True)
            try:
                after = len(os.listdir("/proc/self/fd"))
                child_count = sum(path.name.isdecimal() and path.name != "1" for path in Path("/proc").iterdir())
            except OSError as error:
                raise hev.IsolationError("cannot verify continuous window cleanup") from error
            if before != after or child_count:
                raise hev.IsolationError("continuous window cleanup is unconfirmed")
            boundary()
            if result is None:
                failures.append(directory.name)
                hev.save(directory / "release.json", {**window, "fdsBefore": before, "fdsAfter": after,
                         "childCount": child_count, "interfaces": ["lo"],
                         "failure": hev.identity_file(directory / "failure.json")})
            else:
                hev.save(directory / "result.json", {**result, "fdsBefore": before, "fdsAfter": after})
    if failures:
        raise ValueError("continuous windows rejected: " + ", ".join(failures))


def worker(output, parent, workspace, *, identity=None, continuous=False, inputs_current=None):
    hev.isolated(parent)
    hev.ip("link", "set", "dev", "lo", "up")
    if continuous:
        if inputs_current is None:
            raise hev.IsolationError("continuous profile needs frozen inputs")
        continuous_worker(output, parent, workspace, identity, inputs_current)
        return
    controls = hev.load_script("lwip_association_control", hev.HERE / "lwip-association-control.py")
    executable = workspace / "lwip-direct"
    results = {}
    for family, (name, *_) in hev.FAMILIES.items():
        failure = {"family": name, "stage": "association-control-setup"}
        try:
            results[name] = controls.compare(executable, family, failure=failure)
        except (OSError, ValueError, struct.error, subprocess.SubprocessError, KeyboardInterrupt) as error:
            failure.setdefault("problem", type(error).__name__)
            failure.setdefault("detail", hev.failure_detail(error, failure.get("operation", failure["stage"])))
            failure.setdefault("observed", {"status": "unavailable"})
            hev.save(output / "association-failure.json", {
                "identity": identity, "failure": failure, "completedFamilies": results,
            })
            raise
    hev.save(output / "association-limits.json", results)
    for family, (name, *_) in hev.FAMILIES.items():
        for count in UDP_COUNTS:
            native = exchange(output, family, count=count)
            hev.save(output / (profile_name(name, count, "native") + ".json"), native)
            for candidate in ("lwip", *hev.VARIANTS):
                directory = output / profile_name(name, count, candidate)
                directory.mkdir()
                before = len(os.listdir("/proc/self/fd"))
                result = exchange(directory, family, candidate, count=count, parent=parent, workspace=workspace)
                hev.isolated(parent)
                result["descriptorsBefore"] = before
                result["descriptorsAfter"] = len(os.listdir("/proc/self/fd"))
                hev.save(directory / "result.json", result)
                if (result["tcp"] != native["tcp"] or result["udp"] != native["udp"]
                        or result["descriptorsAfter"] != before):
                    raise ValueError("candidate changed the common payload or retained a resource")


def build_driver(output, workspace):
    lwip = workspace / "upstream/third-part/lwip"
    driver = output / "lwip-driver"
    hev.checked(["cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-pthread",
                 "-I", str(lwip / "src/include"), "-I", str(lwip / "src/ports/include"),
                 str(hev.HERE / "lwip-direct.c"), str(lwip / "bin/liblwip.a"), "-o", str(driver)],
                workspace, output / "lwip-build.log", timeout=30)
    hev.save(output / "lwip-binary.json", {"binary": hev.executable_identity(driver),
                                           "link": hev.identity_file(output / "lwip-build.log")})
    shutil.copyfile(driver, workspace / "lwip-direct")
    (workspace / "lwip-direct").chmod(0o700)


def verify_build(output):
    recorded = hev.load(output / "lwip-binary.json")
    binary = hev.executable_identity(output / "lwip-driver")
    link = hev.identity_file(output / "lwip-build.log")
    with (output / "lwip-build.log").open(encoding="utf-8") as log:
        command = json.loads(log.readline())
    if (recorded != {"binary": binary, "link": link} or not isinstance(command, list)
            or not command or command[0] != "cc" or not all(isinstance(part, str) for part in command)
            or "-o" not in command or Path(command[command.index("-o") + 1]).name != "lwip-driver"
            or not {"lwip-direct.c", "liblwip.a"} <= {Path(part).name for part in command}):
        raise ValueError("lwIP build evidence differs from its binary or build log")
    return binary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--direct-only", action="store_true")
    modes.add_argument("--allow-isolated-tun", action="store_true")
    modes.add_argument("--worker", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--parent-net", help=argparse.SUPPRESS)
    args = parser.parse_args()
    output = args.output.resolve()
    if args.worker:
        worker(output, args.parent_net, args.worker)
    elif args.direct_only:
        output.mkdir()
        for family, (name, *_) in hev.FAMILIES.items():
            for count in UDP_COUNTS:
                hev.save(output / (profile_name(name, count, "native") + ".json"),
                         exchange(output, family, count=count))
    else:
        if platform.system() != "Linux" or platform.machine() != "x86_64" or os.geteuid() == 0:
            parser.error("requires ordinary Linux amd64 and explicit permission for isolated TUN")
        output.mkdir()
        with tempfile.TemporaryDirectory(prefix="lwip-build-", dir=output) as directory:
            workspace = Path(directory)
            hev.builds(output, workspace)
            build_driver(output, workspace)
            hev.checked(["unshare", "--user", "--map-root-user", "--net", "--pid", "--fork", "--kill-child",
                         "--mount-proc", "--", sys.executable, "-B", __file__, "--worker", str(workspace),
                         "--output", str(output), "--parent-net", hev.ns_identity()],
                        workspace, output / "worker.log", timeout=100)
    return 0


if __name__ == "__main__":
    if "--identity" in sys.argv:
        from host_scenario import main as host_main
        raise SystemExit(host_main(Path(__file__)))
    raise SystemExit(main())
