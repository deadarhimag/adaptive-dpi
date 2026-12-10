"""Independent loopback controls and bounded native experiment."""

import importlib.util
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
import socket
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location("transport_native", Path(__file__).resolve().parents[1]
                                             / "test-lab/transport-native.py")
native = importlib.util.module_from_spec(spec)
spec.loader.exec_module(native)


class NativeOracleTests(unittest.TestCase):
    def test_tcp_preserves_concurrent_write_failure_with_primary_read_evidence(self):
        for write_fails in (False, True):
            with self.subTest(write_fails=write_fails):
                primary = TimeoutError("read deadline")
                primary.evidence = {"waitingFor": "eof"}
                secondary = BrokenPipeError("fixture peer details must stay private") if write_fails else None
                with patch.object(native, "drain_stream", side_effect=primary), \
                     patch.object(native, "write_then_close", side_effect=secondary), \
                     self.assertRaises(TimeoutError) as failure:
                    native.tcp_exchange(object(), object())
                self.assertIs(failure.exception, primary)
                self.assertEqual(primary.evidence["waitingFor"], "eof")
                self.assertEqual(primary.evidence.get("secondaryWriteFailure"),
                                 "BrokenPipeError" if write_fails else None)
                notes = " ".join(getattr(primary, "__notes__", []))
                self.assertNotIn("fixture peer details", notes)
                self.assertEqual("BrokenPipeError" in notes, write_fails)
        write_timeout = TimeoutError("fixture write expired")
        with patch.object(native, "drain_stream"), patch.object(native, "write_then_close", side_effect=write_timeout), \
             self.assertRaises(TimeoutError) as failed_write:
            native.tcp_exchange(object(), object())
        self.assertIs(failed_write.exception, write_timeout)
        self.assertEqual(write_timeout.evidence, {"writePhase": "operation"})
        with patch.object(native, "drain_stream"), patch.object(native, "write_then_close"), \
             patch.object(native, "wait", return_value=SimpleNamespace(not_done=True)), \
             self.assertRaises(TimeoutError) as join:
            native.tcp_exchange(object(), object())
        self.assertEqual(join.exception.evidence, {"writePhase": "completion-wait",
                                                  "timeoutSeconds": native.TIMEOUT_SECONDS})

    def test_tcp_series_retains_first_resource_mismatch_and_successful_prefix(self):
        good = {"resources": {"before": {"fds": 4, "threads": 1}, "after": {"fds": 4, "threads": 1},
                              "childExits": []}}
        bad = {"resources": {"before": {"fds": 4, "threads": 1}, "after": {"fds": 4, "threads": 2},
                             "childExits": []}}
        seen = []
        with patch.object(native, "tcp_batch", side_effect=(good, bad)):
            with self.assertRaisesRegex(ValueError, "fixture resources"):
                native.tcp_series(2, True, rounds=2, observe=seen.append)
        self.assertEqual([(row["family"], row["round"], row["mismatches"]) for row in seen],
                         [("IPv4", 1, []), ("IPv4", 2, ["threads"])])

    def test_bounded_udp_associations_preserve_tagged_payloads_under_interleaving(self):
        for family in (socket.AF_INET, socket.AF_INET6):
            for count in (2, 8):
                with self.subTest(family=family, count=count):
                    rows = native.udp_associations(family, count)
                    self.assertEqual(len(rows), count)
                    for index, row in enumerate(rows):
                        self.assertEqual(row["association"], index)
                        hashes = [sha256(bytes((index, direction, round_id)) * 16).hexdigest()
                                  for round_id in range(2) for direction in (0, 1)]
                        self.assertEqual(row["payloads"], [{"bytes": 48, "sha256": value} for value in hashes])
                    print(f"UDP family={family.name} associations={count} datagrams={4 * count}")
        for invalid in (1, 9):
            with self.assertRaisesRegex(ValueError, "2 to 8"):
                native.udp_associations(socket.AF_INET, invalid)

    def test_direct_tcp_batch_uses_one_oracle_for_every_connection(self):
        for family in (socket.AF_INET, socket.AF_INET6):
            for count in (1, 8):
                with self.subTest(family=family, count=count):
                    report = native.tcp_batch(family, count)
                    self.assertEqual(report["payloadBytes"], count * sum(map(len, native.TCP_PAYLOADS)))
                    seen = report["connectionsEvidence"]
                    self.assertEqual([row["pair"] for row in seen], list(range(count)))
                    for index, row in enumerate(seen):
                        expected = [{"bytes": len(data), "sha256": sha256(data[:-1] + bytes([index])).hexdigest()}
                                    for data in native.TCP_PAYLOADS]
                        self.assertEqual(row["directions"], expected)
                    self.assertGreater(report["exchangeWallNs"], 0)
        for count in (0, 9):
            with self.assertRaisesRegex(ValueError, "1 to 8"):
                native.tcp_batch(socket.AF_INET, count)

    def test_direct_tcp_and_udp_cover_both_families_and_half_close(self):
        result = native.cases()
        self.assertEqual(set(result), {"IPv4-tcp", "IPv6-tcp", "IPv4-udp", "IPv6-udp"})
        for family in ("IPv4", "IPv6"):
            stream = result[family + "-tcp"]
            self.assertEqual([entry["bytes"] for entry in stream], [130571, 97291])
            self.assertNotEqual(stream[0]["sha256"], stream[1]["sha256"])
            packets = result[family + "-udp"]
            self.assertEqual([entry["bytes"] for entry in packets], [3, 3, 3, 3, 0, 0, 1200, 1200])
            self.assertEqual(len({entry["sha256"] for entry in packets[:4]}), 4)
        print(result)

    def test_shared_udp_receiver_preserves_peer_identity_after_one_sender_retires(self):
        for family, address in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
            with self.subTest(family=family), socket.socket(family, socket.SOCK_DGRAM) as receiver, \
                    socket.socket(family, socket.SOCK_DGRAM) as retired, socket.socket(family, socket.SOCK_DGRAM) as live:
                receiver.bind((address, 0))
                receiver.settimeout(2)
                for sender in (retired, live):
                    sender.connect(receiver.getsockname())
                    sender.settimeout(2)
                peers = {sender.getsockname(): sender for sender in (retired, live)}
                self.assertEqual(len(peers), 2)
                for sender in (retired, live):
                    sender.send(b"same")
                seen = set()
                for _ in peers:
                    data, peer = receiver.recvfrom(65535)
                    native.verify_payload(data, b"same")
                    seen.add(peer)
                    receiver.sendto(b"reply", peer)
                self.assertEqual(seen, set(peers))
                self.assertEqual(retired.recv(65535), b"reply")
                self.assertEqual(live.recv(65535), b"reply")
                retired.close()
                live.send(b"")
                self.assertEqual(receiver.recvfrom(65535), (b"", live.getsockname()))
                receiver.sendto(b"working", live.getsockname())
                self.assertEqual(live.recv(65535), b"working")
                native.require_udp_quiet(receiver, live)

    def test_oversized_result_rejects_sanitizer_and_ambiguous_exit(self):
        import contextlib
        import io
        native.require_oversized_rejection(3, native.OVERSIZED_STDERR)
        for exit_code, stderr in (
            (1, b'fixture.c: runtime error: signed integer overflow\n'),
            (3, native.OVERSIZED_STDERR + b'ERROR: AddressSanitizer\n'),
            (3, b''), (1, native.OVERSIZED_STDERR), (-6, b''),
        ):
            with self.subTest(exit_code=exit_code, stderr=stderr), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaisesRegex(ValueError, "unconfirmed oversized UDP rejection"):
                    native.require_oversized_rejection(exit_code, stderr)

    def test_payload_oracle_rejects_same_length_corruption(self):
        with self.assertRaisesRegex(ValueError, "payload mismatch"):
            native.verify_payload(b"abe", b"abc")

    def test_stream_oracle_rejects_loss_and_excess_before_eof(self):
        for payload, reason in ((b"ab", "payload mismatch"), (b"abcd", "expected EOF")):
            with self.subTest(reason=reason), native.pair(socket.AF_INET, "tcp") as (source, sink):
                source.sendall(payload)
                source.shutdown(socket.SHUT_WR)
                with self.assertRaisesRegex(ValueError, reason):
                    native.drain_stream(sink, b"abc")

    def test_udp_rejects_duplicate_last_and_additional_empty_from_either_peer(self):
        for family in (socket.AF_INET, socket.AF_INET6):
            for sender in (0, 1):
                for kind in ("duplicate", "empty"):
                    with self.subTest(family=family, sender=sender, kind=kind), native.pair(family, "udp") as peers:
                        native.udp_exchange(*peers)
                        start = 3 + 17 * sender
                        payload = bytes((start + offset) & 255 for offset in range(1200))
                        peers[sender].send(payload if kind == "duplicate" else b"")
                        with self.assertRaisesRegex(ValueError, "unexpected UDP datagram"):
                            native.require_udp_quiet(*peers)

    def test_udp_rejects_loss_corruption_truncation_and_fixture_order_violation(self):
        for family in (socket.AF_INET, socket.AF_INET6):
            for kind, packets in (("lost", ()), ("changed", (b"abx",)), ("truncated", (b"ab",)),
                                  ("reversed", (b"def", b"abc"))):
                with self.subTest(family=family, kind=kind), native.pair(family, "udp") as (sender, receiver):
                    for packet in packets:
                        sender.send(packet)
                    receiver.settimeout(0.1)
                    with self.assertRaisesRegex(ValueError, "did not arrive" if kind == "lost" else "payload mismatch"):
                        native.receive_datagram(receiver, b"abc")
