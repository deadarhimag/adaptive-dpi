"""Автономные контроли закрытой квитанции UDP-фикстуры."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import io
from pathlib import Path
import re
import runpy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

fixture = runpy.run_path(str(Path(__file__).resolve().parents[1] / "transport-fixture.py"))
KINDS = {"UDP_ECHO": "UdpEcho", "DNS_UDP": "DnsFixture"}
MARKER = re.compile(r"UDP_REPLY kind=(UDP_ECHO|DNS_UDP) outcome=(OS_ACCEPTED|SEND_ERROR) sameExchange=UNKNOWN")

class UdpReplyEvidenceTests(unittest.TestCase):
    def setUp(self):
        for target in ("socket.socket", "socket.create_connection"):
            guard = patch(target, side_effect=AssertionError("нет сетевых операций"))
            guard.start()
            self.addCleanup(guard.stop)

    def serve(self, kind, receipt=None, *, failure=None, short=False, payload=None):
        data = (fixture["QUERY"] if kind == "DNS_UDP" else b"synthetic-input") if payload is None else payload
        reply = fixture["ANSWER"] if kind == "DNS_UDP" else data
        request = Mock()
        request.sendto.return_value = len(reply) - int(short)
        request.sendto.side_effect = failure
        endpoint = object()
        server = SimpleNamespace(udp_reply_evidence=receipt)
        handler = SimpleNamespace(request=(data, request), server=server, client_address=endpoint)
        if failure is None:
            fixture[KINDS[kind]].handle(handler)
        else:
            with self.assertRaises(type(failure)) as caught:
                fixture[KINDS[kind]].handle(handler)
            self.assertIs(caught.exception, failure)
        if kind == "DNS_UDP" and data != fixture["QUERY"]:
            request.sendto.assert_not_called()
        else:
            request.sendto.assert_called_once_with(reply, endpoint)

    def markers(self, output):
        rows = [line for line in output.getvalue().splitlines() if line.startswith("UDP_REPLY ")]
        self.assertTrue(all(MARKER.fullmatch(line) for line in rows), rows)
        return rows

    def test_exact_echo_and_dns_reply_without_raw_fields(self):
        with redirect_stdout(io.StringIO()) as output:
            for kind in KINDS:
                self.serve(kind, fixture["UdpReplyEvidence"](kind))
        self.assertEqual(self.markers(output), [
            "UDP_REPLY kind=UDP_ECHO outcome=OS_ACCEPTED sameExchange=UNKNOWN",
            "UDP_REPLY kind=DNS_UDP outcome=OS_ACCEPTED sameExchange=UNKNOWN",
        ])
        self.assertNotIn("synthetic-input", output.getvalue())

    def test_same_send_error_with_closed_evidence(self):
        with redirect_stdout(io.StringIO()) as output:
            for kind in KINDS:
                self.serve(kind, fixture["UdpReplyEvidence"](kind), failure=OSError("private-error"))
        self.assertEqual(len(self.markers(output)), 2)
        self.assertNotIn("OS_ACCEPTED", output.getvalue())
        self.assertNotIn("private-error", output.getvalue())

    def test_short_send_unmatched_dns_and_disabled_collection(self):
        with redirect_stdout(io.StringIO()) as output:
            self.serve("UDP_ECHO", fixture["UdpReplyEvidence"]("UDP_ECHO"), short=True)
            self.serve("DNS_UDP", fixture["UdpReplyEvidence"]("DNS_UDP"), payload=b"foreign")
            self.serve("UDP_ECHO")
        self.assertEqual(self.markers(output), [])

    def test_output_failure_preserves_send_error_and_success(self):
        def unreliable_print(*args, **kwargs):
            if args[0].startswith("UDP_REPLY "):
                raise RuntimeError("sink failed")
        with patch("builtins.print", side_effect=unreliable_print):
            self.serve("UDP_ECHO", fixture["UdpReplyEvidence"]("UDP_ECHO"), failure=OSError())
            self.serve("DNS_UDP", fixture["UdpReplyEvidence"]("DNS_UDP"))

    def test_parallel_servers_and_repeats_keep_at_most_four_records(self):
        def workload(kind):
            evidence = fixture["UdpReplyEvidence"](kind)
            for _ in range(50):
                self.serve(kind, evidence)
                self.serve(kind, evidence, failure=OSError())
        with redirect_stdout(io.StringIO()) as output, ThreadPoolExecutor(2) as pool:
            list(pool.map(workload, KINDS))
        marks = self.markers(output)
        self.assertEqual(len(marks), 4)
        self.assertEqual(len(set(marks)), 4)

    def test_same_markers_for_target_and_foreign_success(self):
        def history(calls):
            # Идентификаторы здесь принадлежат только синтетическому оракулу.
            evidence = fixture["UdpReplyEvidence"]("UDP_ECHO")
            with redirect_stdout(io.StringIO()) as output:
                for _, success in calls:
                    self.serve("UDP_ECHO", evidence, failure=None if success else OSError())
            return self.markers(output)
        self.assertEqual(history([("target", True), ("other", False)]),
                         history([("other", True), ("target", False)]))

if __name__ == "__main__":
    unittest.main()
