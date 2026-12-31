"""Loopback controls for the proposed ADAPT-REQ-001 observation contract."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import select
import socket
import struct
import sys
from threading import Event
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from network_observation_research import NetworkObservations


@contextmanager
def pair():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(2)
        with socket.create_connection(listener.getsockname(), timeout=2) as client:
            peer, _ = listener.accept()
            with peer:
                peer.settimeout(2)
                yield client, peer


class TransportProgressTests(unittest.TestCase):
    def expect(self, destination, expected):
        actual = bytearray()
        while len(actual) < len(expected):
            fragment = destination.recv(len(expected) - len(actual))
            self.assertTrue(fragment, "peer closed before complete payload")
            actual.extend(fragment)
        self.assertEqual(actual, expected)

    def transfer(self, source, destination, payload):
        source.sendall(payload)
        self.expect(destination, payload)

    def no_progress(self, destination, timeout=0.05):
        previous = destination.gettimeout()
        try:
            destination.settimeout(timeout)
            with self.assertRaises(TimeoutError):
                destination.recv(1)
        finally:
            destination.settimeout(previous)

    def test_partial_success_before_peer_end(self):
        with pair() as (client, server):
            self.transfer(server, client, b"start")
            server.shutdown(socket.SHUT_WR)
            self.assertEqual(client.recv(1), b"")
            self.transfer(client, server, b"still-open")

    def test_periodic_reply_gaps(self):
        with pair() as (client, server):
            for token in (b"a", b"b", b"c"):
                self.transfer(client, server, token)
                self.no_progress(client)
                self.transfer(server, client, token)

    def test_no_progress_within_three_bounded_windows(self):
        with pair() as (client, server):
            self.transfer(server, client, b"initial")
            for _ in range(3):
                self.no_progress(client)

    def test_resumption_keeps_order_and_transaction_identity(self):
        with pair() as (client, server):
            self.transfer(client, server, b"one-request")
            self.transfer(server, client, b"before")
            self.no_progress(client)
            self.transfer(server, client, b"after")
            self.no_progress(server)  # No replay arrived at the server.

    def test_one_way_stall_while_opposite_direction_continues(self):
        with pair() as (client, server):
            for expected in (b"step1", b"step2", b"step3"):
                self.transfer(client, server, expected)
                self.no_progress(client)

    def test_slow_fixture_is_an_independent_negative_control(self):
        with pair() as (client, server):
            self.transfer(client, server, b"query")
            self.no_progress(client)
            # The fixture knows it withheld the response. The socket gap alone has no cause field.
            self.transfer(server, client, b"known-server-delay")

    def test_local_relay_withholds_bytes_already_received_from_server(self):
        with pair() as (client, relay_client), pair() as (relay_server, server):
            self.transfer(server, relay_server, b"initial")
            self.transfer(relay_client, client, b"initial")
            self.transfer(server, relay_server, b"withheld-by-relay")
            self.no_progress(client)
            relay_client.shutdown(socket.SHUT_WR)
            self.assertEqual(client.recv(1), b"")

    def test_eight_simultaneous_stalls_keep_independent_identity(self):
        with ExitStack() as stack:
            connections = [stack.enter_context(pair()) for _ in range(8)]
            for index, (client, server) in enumerate(connections):
                self.transfer(client, server, bytes([index]))
            for client, _ in connections:
                self.no_progress(client)
            for index, (client, server) in reversed(list(enumerate(connections))):
                self.transfer(server, client, bytes([index]))

    def series_before_end(self, client, server):
        upstream = bytes(range(251)) * 64
        downstream = upstream[::-1]
        started = time.monotonic_ns()
        for index in range(8):
            self.transfer(client, server, bytes([index]) + upstream)
            self.transfer(server, client, bytes([index]) + downstream)
            time.sleep(0.030)
        return {"upBytes": 8 * (1 + len(upstream)), "downBytes": 8 * (1 + len(downstream)),
                "exchangingNs": time.monotonic_ns() - started}

    def abort(self, peer):
        peer.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                        struct.pack("HH" if os.name == "nt" else "ii", 1, 0))
        peer.close()

    def test_cancel_pending_progress_during_generation_cutover(self):
        context = NetworkObservations()
        first = context.select("fixture-before-cutover")
        self.assertTrue(context.update_link(first, [4], ["192.0.2.1"]))
        with pair() as (previous, previous_peer), pair() as (neighbor, neighbor_peer):
            self.transfer(previous, previous_peer, b"old-generation-request")
            self.transfer(previous_peer, previous, b"old-generation-first-progress")
            self.transfer(neighbor, neighbor_peer, b"neighbor-before")
            reading, cancelled = Event(), Event()

            def remaining_progress():
                if select.select([previous], [], [], 0)[0]:
                    raise AssertionError("there must be no pending response at the cancellation boundary")
                reading.set()
                end = time.monotonic() + 2
                while not cancelled.is_set():
                    if time.monotonic() >= end:
                        raise TimeoutError("cancellation was never observed")
                    if select.select([previous], [], [], 0.02)[0]:
                        return previous.recv(1)
                return "cancelled"

            with ThreadPoolExecutor(max_workers=1) as reader:
                pending = reader.submit(remaining_progress)
                self.assertTrue(reading.wait(2))
                self.assertFalse(pending.done())
                second = context.select("fixture-after-cutover")
                self.assertTrue(context.update_link(second, [4], ["192.0.2.2"]))
                cancelled.set()
                self.assertEqual(pending.result(timeout=2), "cancelled")
                previous.shutdown(socket.SHUT_WR)
                self.assertEqual(previous_peer.recv(1), b"")
                self.assertFalse(context.update_link(first, [4], ["192.0.2.1"]))
                self.assertEqual(context.observation.generation, second)
            self.transfer(neighbor_peer, neighbor, b"neighbor-continued")
            with pair() as (current, current_peer):
                self.no_progress(current_peer)
                self.transfer(current, current_peer, b"explicit-new-generation-request")
                self.transfer(current_peer, current, b"new-generation-progress")
        print(json.dumps({"cancelledPendingRead": True, "oldProgressObserved": True,
                          "lateOldGenerationRejected": True, "neighborContinued": True,
                          "newApplicationExchange": True}), flush=True)

    def test_sustained_exchange_then_reset_while_neighbor_remains_healthy(self):
        with pair() as (client, server), pair() as (neighbor, neighbor_peer):
            self.transfer(neighbor, neighbor_peer, b"neighbor-before")
            facts = self.series_before_end(client, server)
            self.abort(server)
            with self.assertRaises(ConnectionResetError):
                client.recv(1)
            self.transfer(neighbor_peer, neighbor, b"neighbor-after")
            print(json.dumps({"fixture": "abortive_close", "observed": "reset",
                              "neighbor": "continued", **facts}), flush=True)

    def test_sustained_exchange_then_orderly_eof(self):
        with pair() as (client, server):
            facts = self.series_before_end(client, server)
            server.shutdown(socket.SHUT_WR)
            self.assertEqual(client.recv(1), b"")
            self.transfer(client, server, b"opposite-direction-until-finish")
            client.shutdown(socket.SHUT_WR)
            self.assertEqual(server.recv(1), b"")
            print(json.dumps({"fixture": "orderly_finish", "observed": "two_eof", **facts}), flush=True)

    def test_reduced_directional_payload_with_progress_and_recovery(self):
        with pair() as (client, server):
            samples = []
            for down, marker in ((16384, 1), (1024, 2), (1024, 3), (16384, 4)):
                started = time.monotonic_ns()
                self.transfer(client, server, bytes([marker]) * 4096)
                self.transfer(server, client, bytes([marker]) * down)
                self.no_progress(client)
                samples.append({"upBytes": 4096, "downBytes": down, "windowNs": time.monotonic_ns() - started})
            speeds = [item["downBytes"] * 1_000_000_000 / item["windowNs"] for item in samples]
            # The oracle knows the imposed payload budget. Wall-clock rates are reported without a timing threshold.
            self.assertEqual([item["downBytes"] for item in samples], [16384, 1024, 1024, 16384])
            print(json.dumps({"fixture": "limited_downstream_payload", "samples": samples,
                              "downBytesPerSecond": speeds}), flush=True)

    def test_application_reconnect_is_a_new_exchange(self):
        with pair() as (old_client, old_server):
            self.transfer(old_client, old_server, b"first-request")
            self.transfer(old_server, old_client, b"first-response")
            self.abort(old_server)
            with self.assertRaises(ConnectionResetError):
                old_client.recv(1)
            with pair() as (new_client, new_server):
                self.assertNotEqual(old_client.getsockname(), new_client.getsockname())
                self.no_progress(new_server)
                self.transfer(new_client, new_server, b"explicit-new-request")
                self.transfer(new_server, new_client, b"new-response")

    def test_same_resource_on_new_generation_rejects_late_old_context(self):
        context = NetworkObservations()
        first = context.select("path-A")
        self.assertTrue(context.update_link(first, [4], ["192.0.2.1"]))
        with pair() as (previous, previous_peer):
            self.transfer(previous_peer, previous, b"resource-before")
            second = context.select("path-B")
            self.assertNotEqual(first, second)
            self.assertTrue(context.update_link(second, [4], ["192.0.2.2"]))
            with pair() as (current, current_peer):
                self.assertEqual(previous.getpeername()[0], current.getpeername()[0])
                self.no_progress(current)
                self.assertFalse(context.update_link(first, [4], ["192.0.2.1"]))
                self.assertEqual(context.observation.generation, second)
                self.transfer(previous_peer, previous, b"late-old-context")
                self.transfer(current_peer, current, b"resource-now")
