"""Проверка TCP-фикстуры на подставных сокетах, без сетевых вызовов."""

from concurrent.futures import ThreadPoolExecutor
import importlib.util
from pathlib import Path
import re
from threading import Barrier, Lock
from types import SimpleNamespace
import unittest
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location("transport_fixture", Path(__file__).with_name("transport-fixture.py"))
FIXTURE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(FIXTURE)


def matching_host_socket(lines, phase, attempt):
    """Минимальная модель правила целостности строк для синтетического контроля."""
    matches = []
    for line in lines:
        if "Repeated TCP host" not in line:
            continue
        row = re.fullmatch(
            r"Repeated TCP host: phaseSlot=(\d+) attemptSlot=(\d+) socket=(\d+) "
            r"echoed=[0-5] result=(?:eof|(?:recv|sendall|log)_[A-Za-z][A-Za-z0-9_]*)", line,
        )
        if row is None:
            return "UNKNOWN"
        row_phase, row_attempt, socket_id = map(int, row.groups())
        if (row_phase, row_attempt) == (phase, attempt):
            matches.append(socket_id)
    return matches[0] if len(matches) == 1 else "UNKNOWN"


class FakeSocket:
    def __init__(self, chunks, *, send_error=None, barrier=None):
        self.chunks = iter(chunks)
        self.send_error = send_error
        self.barrier = barrier
        self.calls = []

    def settimeout(self, value):
        self.calls.append(("timeout", value))

    def recv(self, size):
        self.calls.append(("recv", size))
        if self.barrier is not None:
            self.barrier.wait(timeout=5)
            self.barrier = None
        item = next(self.chunks, b"")
        if isinstance(item, Exception):
            raise item
        return item

    def sendall(self, data):
        self.calls.append(("sendall", data))
        if data == self.send_error:
            raise ConnectionResetError


class RepeatedTcpFixtureTest(unittest.TestCase):
    def setUp(self):
        self.server = SimpleNamespace(observe_repeated_tcp=True, repeated_tcp_socket=0, repeated_tcp_lock=Lock())
        self.messages = []
        output = patch.object(FIXTURE, "print", side_effect=lambda line, **_: self.messages.append(line), create=True)
        self.addCleanup(output.stop)
        output.start()

    def handle(self, request):
        FIXTURE.TcpEcho.handle(SimpleNamespace(server=self.server, request=request))
        return request.calls

    def evidence(self):
        return [line for line in self.messages if line.startswith("Repeated TCP host:")]

    def test_only_128_scenario_slots_are_valid(self):
        prefix = FIXTURE.REPEATED_TCP_PREFIX
        expected = {
            (phase, 16 * worker + exchange)
            for phase in range(1, 13)
            for worker in range(1, 5)
            for exchange in range(1, 2 if phase <= 2 else 4)
        }
        accepted = {
            slots for phase in range(256) for attempt in range(256)
            if (slots := FIXTURE.repeated_tcp_slots(prefix + bytes((phase, attempt)))) is not None
        }
        self.assertEqual(len(expected), 128)
        self.assertEqual(accepted, expected)

    def test_fragmented_concurrent_connections_echo_each_chunk(self):
        prefix = FIXTURE.REPEATED_TCP_PREFIX
        barrier = Barrier(2)
        a = FakeSocket([prefix[:1], prefix[1:] + bytes((10, 49)), ConnectionResetError()], barrier=barrier)
        b = FakeSocket([prefix + bytes((10, 50))], barrier=barrier)
        with ThreadPoolExecutor(max_workers=2) as pool:
            result_a, result_b = pool.map(self.handle, (a, b))
        self.assertEqual(result_a, [
            ("timeout", 10), ("recv", 4096), ("sendall", prefix[:1]), ("recv", 4096),
            ("sendall", prefix[1:] + bytes((10, 49))), ("recv", 4096),
        ])
        self.assertEqual(result_b, [
            ("timeout", 10), ("recv", 4096), ("sendall", prefix + bytes((10, 50))), ("recv", 4096),
        ])
        rows = [dict(field.split("=") for field in line.split()[3:]) for line in self.evidence()]
        self.assertEqual({row["socket"] for row in rows}, {"1", "2"})
        self.assertEqual({(row["attemptSlot"], row["echoed"], row["result"]) for row in rows},
                         {("49", "5", "recv_ConnectionResetError"), ("50", "5", "eof")})

    def test_partial_overlong_and_legacy_frames_have_no_evidence(self):
        prefix = FIXTURE.REPEATED_TCP_PREFIX
        for request in (
            FakeSocket([prefix + bytes((10,)), ConnectionResetError()]),
            FakeSocket([prefix + bytes((10, 49)), b"extra"]),
            FakeSocket([prefix + bytes((1, 50))]),
            FakeSocket([bytes((1, 2, 3, 4, 97))]),
        ):
            self.handle(request)
        self.assertEqual(self.evidence(), [])
        self.server.observe_repeated_tcp = False
        self.handle(FakeSocket([prefix + bytes((10, 49))]))
        self.assertEqual(self.evidence(), [])

    def test_send_error_and_duplicate_slots_remain_visible(self):
        prefix = FIXTURE.REPEATED_TCP_PREFIX
        suffix = bytes((10, 49))
        self.handle(FakeSocket([prefix, suffix], send_error=suffix))
        self.handle(FakeSocket([prefix + suffix]))
        self.assertEqual(self.evidence(), [
            "Repeated TCP host: phaseSlot=10 attemptSlot=49 socket=1 echoed=3 result=sendall_ConnectionResetError",
            "Repeated TCP host: phaseSlot=10 attemptSlot=49 socket=2 echoed=5 result=eof",
        ])

    def test_embedded_or_merged_marker_invalidates_capture_before_matching(self):
        first = "Repeated TCP host: phaseSlot=10 attemptSlot=49 socket=1 echoed=5 result=eof"
        duplicate = first.replace("socket=1", "socket=2")
        self.assertEqual(matching_host_socket(["TCP echo: 5 bytes", first], 10, 49), 1)
        for damaged in ("TCP echo: 5 bytes" + duplicate, duplicate + "TCP", duplicate + first):
            with self.subTest(damaged=damaged):
                self.assertEqual(matching_host_socket([first, damaged], 10, 49), "UNKNOWN")
        self.assertEqual(matching_host_socket([first, duplicate], 10, 49), "UNKNOWN")


if __name__ == "__main__":
    unittest.main()
