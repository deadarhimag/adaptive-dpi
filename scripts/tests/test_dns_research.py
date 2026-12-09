from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from collections import Counter
import importlib.util
import json
from pathlib import Path
import socket
import socketserver
import struct
import sys
import threading
import time
import tracemalloc
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import dns_research as dns
from domain_research import Policy, Rule, SuffixIndex


def question(identifier, name="service.example", kind=1):
    labels = [label.encode("ascii") for label in name.split(".")]
    return (dns.HEADER.pack(identifier, 0x0100, 1, 0, 0, 0)
            + b"".join(bytes([len(label)]) + label for label in labels) + b"\0"
            + dns.QUESTION.pack(kind, 1))


@contextmanager
def servers(family, reply, *, observe=None):
    requests = []

    class Udp(socketserver.BaseRequestHandler):
        def handle(self):
            packet, connection = self.request
            requests.append(("udp", packet))
            if observe is not None:
                observe(packet, time.monotonic_ns())
            for response in reply(packet, "udp"):
                connection.sendto(response, self.client_address)

    class Tcp(socketserver.BaseRequestHandler):
        def handle(self):
            channel = self.request
            channel.settimeout(1)
            size, = struct.unpack("!H", dns.read_exact(channel, 2))
            packet = dns.read_exact(channel, size)
            requests.append(("tcp", packet))
            for response in reply(packet, "tcp"):
                framed = struct.pack("!H", len(response)) + response
                channel.sendall(framed[:1])
                channel.sendall(framed[1:])

    class TcpServer(socketserver.TCPServer):
        address_family = family
        request_queue_size = 8

    class UdpServer(socketserver.UDPServer):
        address_family = family

    with TcpServer(("::1" if family == socket.AF_INET6 else "127.0.0.1", 0), Tcp) as tcp:
        endpoint = tcp.server_address[:2]
        with UdpServer(endpoint, Udp) as udp:
            threads = [threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
                       for server in (tcp, udp)]
            for thread in threads:
                thread.start()
            try:
                yield endpoint, requests
            finally:
                for server in (tcp, udp):
                    server.shutdown()
                for thread in threads:
                    thread.join(timeout=2)
                    if thread.is_alive():
                        raise RuntimeError("DNS fixture thread survived cleanup")


def resolved_answer(packet):
    resource, _, _ = dns.wire_question(packet)
    address = {1: socket.inet_pton(socket.AF_INET, "192.0.2.10"),
               28: socket.inet_pton(socket.AF_INET6, "2001:db8::10")}[resource.kind]
    return (dns.synthetic_reply(packet)[:6] + b"\0\x01\0\0\0\0" + packet[12:]
            + b"\xc0\x0c" + struct.pack("!HHIH", resource.kind, 1, 60, len(address)) + address)


def good_answer(packet, _):
    return [resolved_answer(packet)]


def mixed_fixture():
    path = SCRIPTS / "test-lab/hev_tun.py"
    spec = importlib.util.spec_from_file_location("dns_transport_oracle", path)
    transport = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(transport)
    return transport


def verify_dns_overlap(transport, proof, requests, at_fixture, expected):
    timing = proof["mixed"]
    flows = proof["downstream"]["flows"]
    transport.verify_mixed(proof["upstream"], proof["downstream"], timing)
    boundaries = [item["progressNs"] for item in flows.values()]
    boundaries.extend(timing["fixtureTcpNs"].values())
    boundaries.extend((timing["fixtureUdpNs"], [end for _, end in timing["clientUdpNs"]]))
    first, last = max(marks[0] for marks in boundaries), min(marks[-1] for marks in boundaries)
    if set(requests) != set(range(expected)) or set(at_fixture) != {
            key for key, values in requests.items() if values[2] == "udp"}:
        raise ValueError("incomplete DNS exchange evidence")
    counts = Counter()
    for key, (started, done, outcome, _) in requests.items():
        if type(started) is not int or type(done) is not int or not 0 <= started < done:
            raise ValueError("contradictory DNS client time")
        if outcome == "udp":
            observed = at_fixture[key]
            if type(observed) is not int or not started <= observed <= done:
                raise ValueError("contradictory DNS fixture time")
        elif outcome != "local_policy":
            raise ValueError("unexpected DNS outcome")
        if first < started < done < last:
            counts[outcome] += 1
    if not counts["udp"]:
        raise ValueError("no complete DNS upstream exchange within useful TCP and UDP progress")
    return {"startNs": first, "endNs": last, "exchangesWithin": dict(counts),
            "usefulProgressBoundsNs": [[marks[0], marks[-1]] for marks in boundaries]}


def cost_profile(transport, family, queries, mode, *, sequential=False):
    rules = [Rule("ads.example", "exact", category="ads")]
    prepared = SuffixIndex(rules if mode == "index_deny" else [], Policy())
    index = None if mode == "unfiltered_exchange" else prepared
    at_fixture = {}
    ready = threading.Event()
    kind = 1 if family == socket.AF_INET else 28

    def observe(packet, stamp):
        identifier, = struct.unpack_from("!H", packet)
        if identifier in at_fixture:
            raise ValueError("duplicate DNS transaction")
        at_fixture[identifier] = stamp

    def one(identifier):
        query = question(identifier, "ads.example" if identifier % 4 == 0 else "service.example", kind)
        blocked = mode == "index_deny" and identifier % 4 == 0
        expected = (dns.synthetic_reply(query, rcode=5), "local_policy") if blocked else (
            resolved_answer(query), "udp")
        start, cpu = time.monotonic_ns(), time.thread_time_ns()
        actual = dns.resolve(query, endpoint, lambda: index)
        spent = time.thread_time_ns() - cpu
        if actual != expected:
            raise ValueError("DNS response does not carry the expected decision and data")
        return identifier, (start, time.monotonic_ns(), actual[1], spent)

    base_threads = threading.active_count()
    started, cpu = time.monotonic_ns(), time.process_time_ns()
    tracemalloc.start()
    try:
        with servers(family, good_answer, observe=observe) as (endpoint, received), \
                ThreadPoolExecutor(max_workers=4) as pool, ThreadPoolExecutor(max_workers=1) as traffic:
            if not sequential:
                useful = traffic.submit(transport.direct_series, family, mixed=True, observe_udp=ready.set)
                if not ready.wait(3):
                    raise ValueError("did not observe first useful UDP exchange")
            results = {}
            for start in range(0, queries, 4):
                results.update(pool.map(one, range(start, start + 4)))
            direct = (transport.direct_series(family, mixed=True) if sequential else useful.result(timeout=6))
            counts = dict(Counter(row[2] for row in results.values()))
            if len(received) != counts["udp"] or len(direct["datagrams"]) != 96:
                raise ValueError("unexpected DNS or useful UDP count")
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    if threading.active_count() != base_threads:
        raise ValueError("mixed DNS fixture retained threads")
    client_cpu = Counter()
    for _, _, outcome, spent in results.values():
        client_cpu[outcome] += spent
    return direct, results, at_fixture, {
        "family": transport.FAMILIES[family][0], "mode": mode, "queries": queries,
        "upstream": counts["udp"], "localDenials": counts.get("local_policy", 0),
        "wallNs": time.monotonic_ns() - started, "processCpuNs": time.process_time_ns() - cpu,
        "peakPythonBytes": peak, "dnsClientThreadCpuNs": dict(client_cpu), "dnsSocketBound": 4,
        "usefulTcpFlows": len(direct["downstream"]["flows"]), "usefulUdp": len(direct["datagrams"]) // 2,
    }


class DnsResearchTest(unittest.TestCase):
    def test_udp_checks_id_question_type_and_then_falls_back_to_tcp_for_both_ip_families(self):
        def fixture(packet, transport):
            if transport == "tcp":
                return good_answer(packet, transport)
            q, _, _ = dns.wire_question(packet)
            return [dns.synthetic_reply(question(q.transaction + 1)),
                    dns.synthetic_reply(question(q.transaction, kind=28 if q.kind == 1 else 1)),
                    dns.synthetic_reply(question(q.transaction, "other.example")),
                    dns.synthetic_reply(packet, truncate=True)]
        for family in (socket.AF_INET, socket.AF_INET6):
            with self.subTest(family=family), servers(family, fixture) as (endpoint, received):
                request = question(1, "Service.Example", 1 if family == socket.AF_INET else 28)
                self.assertEqual(dns.exchange(request, endpoint), (resolved_answer(request), "tcp"))
                self.assertEqual(received, [("udp", request), ("tcp", request)])
                self.assertEqual(dns.exchange(request, endpoint, tcp=True)[1], "tcp")

    def test_wire_rejects_bad_names_and_malformed_nontruncated_resource(self):
        packet = question(1)
        for malformed in (b"", packet[:-1], packet[:12] + b"\xc0\x0c" + packet[-4:]):
            with self.assertRaises(ValueError):
                dns.wire_question(malformed)
        response = dns.synthetic_reply(packet)
        nonsense = response[:6] + b"\0\x01" + response[8:] + b"\xc0\x0c\x00"
        with self.assertRaisesRegex(ValueError, "resource header"):
            dns.validate_response(nonsense, dns.wire_question(packet)[0])

    def test_truncated_tcp_and_server_errors_are_distinct(self):
        packet = question(3)
        with servers(socket.AF_INET, lambda q, _: [dns.synthetic_reply(q, truncate=True)]) as (endpoint, _):
            with self.assertRaisesRegex(ValueError, "truncated DNS TCP"):
                dns.exchange(packet, endpoint)
        with servers(socket.AF_INET, lambda q, _: [dns.synthetic_reply(q, rcode=2)]) as (endpoint, _):
            result, origin = dns.resolve(packet, endpoint, lambda: None)
            self.assertEqual((origin, dns.wire_question(result, reply=True)[1] & 15), ("udp", 2))

    def test_refused_local_name_does_not_contact_upstream_and_exceptions_survive(self):
        rules = [Rule("ads.example", "exact", category="ads"),
                 Rule("ads.example", "exact", action="allow", app="allowed")]
        prepared = SuffixIndex(rules, Policy())
        with servers(socket.AF_INET, good_answer) as (endpoint, received):
            ads = question(1, "ads.example")
            useful = question(2)
            result, origin = dns.resolve(ads, endpoint, lambda: prepared)
            self.assertEqual((origin, dns.wire_question(result, reply=True)[1] & 15), ("local_policy", 5))
            self.assertEqual(received, [])
            self.assertEqual(dns.resolve(ads, endpoint, lambda: prepared, app="allowed")[1], "udp")
            self.assertEqual(dns.resolve(useful, endpoint, lambda: prepared)[1], "udp")
            self.assertEqual(received, [("udp", ads), ("udp", useful)])

    def test_timeout_and_cancellation_leave_later_queries_working(self):
        received = threading.Event()
        stopped = threading.Event()
        def fixture(packet, transport):
            if dns.wire_question(packet)[0].transaction == 1:
                received.set()
                return []
            return good_answer(packet, transport)
        with servers(socket.AF_INET, fixture) as (endpoint, _), ThreadPoolExecutor(max_workers=1) as pool:
            with self.assertRaises(TimeoutError):
                dns.exchange(question(1), endpoint, timeout=0.1)
            received.clear()
            pending = pool.submit(dns.exchange, question(1), endpoint, cancelled=stopped)
            self.assertTrue(received.wait(0.5))
            stopped.set()
            with self.assertRaises(InterruptedError):
                pending.result(timeout=0.5)
            self.assertEqual(dns.exchange(question(2), endpoint)[1], "udp")

    def test_parallel_same_id_distinguishes_questions_during_index_publication(self):
        old = SuffixIndex([], Policy())
        fresh = SuffixIndex([Rule("ads.example", "exact", category="ads")], Policy())
        loaded = threading.Event()
        continue_old = threading.Event()
        def active_index():
            loaded.set()
            if not continue_old.wait(1):
                raise TimeoutError("index publication control")
            return old
        with servers(socket.AF_INET, good_answer) as (endpoint, observed), ThreadPoolExecutor(max_workers=4) as pool:
            old_query = pool.submit(dns.resolve, question(42, "ads.example"), endpoint, active_index)
            self.assertTrue(loaded.wait(1))
            self.assertEqual(dns.resolve(question(42, "ads.example"), endpoint, lambda: fresh)[1], "local_policy")
            continue_old.set()
            queries = [question(42, f"node{index}.example") for index in range(3)]
            futures = [pool.submit(dns.resolve, packet, endpoint, lambda: fresh) for packet in queries]
            self.assertEqual(old_query.result(timeout=2)[1], "udp")
            for query, future in zip(queries, futures, strict=True):
                self.assertEqual(future.result(timeout=2), (resolved_answer(query), "udp"))
            self.assertEqual(len(observed), 4)

    def test_compare_local_cost_without_and_with_filtering_under_useful_traffic(self):
        transport = mixed_fixture()
        for family in (socket.AF_INET, socket.AF_INET6):
            cpu = time.process_time_ns()
            baseline = transport.direct_series(family, mixed=True)
            print(json.dumps({"family": transport.FAMILIES[family][0], "mode": "useful_only",
                              "processCpuNs": time.process_time_ns() - cpu,
                              "wallNs": baseline["mixed"]["windowNs"][1] - baseline["mixed"]["windowNs"][0],
                              "usefulTcpFlows": len(baseline["downstream"]["flows"]),
                              "usefulUdp": len(baseline["datagrams"]) // 2}), flush=True)
            for mode in ("unfiltered_exchange", "index_allow", "index_deny"):
                for queries in (8, 128):
                    with self.subTest(family=family, mode=mode, queries=queries):
                        proof, requests, fixture, metrics = cost_profile(transport, family, queries, mode)
                        overlap = verify_dns_overlap(transport, proof, requests, fixture, queries)
                        self.assertEqual(metrics["upstream"], queries - (queries // 4 if mode == "index_deny" else 0))
                        print(json.dumps({**metrics, **overlap, "times": [
                            [key, *row[:3], fixture.get(key)] for key, row in sorted(requests.items())]}), flush=True)

    def test_mixed_dns_rejects_real_sequential_and_inconsistent_evidence(self):
        transport = mixed_fixture()
        for family in (socket.AF_INET, socket.AF_INET6):
            with self.subTest(family=family):
                proof, requests, fixture, metrics = cost_profile(
                    transport, family, 8, "unfiltered_exchange", sequential=True)
                self.assertLess(max(row[1] for row in requests.values()), proof["mixed"]["windowNs"][0])
                with self.assertRaisesRegex(ValueError, "no complete DNS upstream exchange"):
                    verify_dns_overlap(transport, proof, requests, fixture, 8)
                with self.assertRaisesRegex(ValueError, "incomplete DNS"):
                    verify_dns_overlap(transport, proof, requests, {}, 8)
                fixture[0] = requests[0][1] + 1
                with self.assertRaisesRegex(ValueError, "contradictory DNS fixture"):
                    verify_dns_overlap(transport, proof, requests, fixture, 8)
                print(json.dumps({"family": metrics["family"], "realSequentialRejected": True,
                                  "missingRejected": True, "contradictoryRejected": True}), flush=True)
