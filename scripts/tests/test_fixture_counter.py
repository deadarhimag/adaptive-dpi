"""Preserve the extended fixture's bounded four-byte, server-first counter."""

import importlib.util
from pathlib import Path
import struct
from threading import Lock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call


path = Path(__file__).resolve().parents[1] / "transport-fixture.py"
spec = importlib.util.spec_from_file_location("transport_fixture", path)
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


class CounterTest(unittest.TestCase):
    def test_sends_before_waiting_for_passive_client(self):
        client = Mock()
        client.recv.return_value = b""
        fixture.FixtureCounter(client, None, SimpleNamespace(long_tcp=SimpleNamespace(counter_lock=Lock(), accepted=37)))
        self.assertEqual(client.mock_calls, [call.settimeout(4), call.sendall(struct.pack("!I", 37)), call.recv(1)])

    def test_inactive_client_is_bounded_after_sending_counter(self):
        client = Mock()
        client.recv.side_effect = TimeoutError
        fixture.FixtureCounter(client, None, SimpleNamespace(long_tcp=SimpleNamespace(counter_lock=Lock(), accepted=0)))
        self.assertEqual(client.mock_calls, [call.settimeout(4), call.sendall(bytes(4)), call.recv(1)])

    def test_send_failure_is_not_reported_as_successful_delivery(self):
        client = Mock()
        client.sendall.side_effect = ConnectionResetError
        with self.assertRaises(ConnectionResetError):
            fixture.FixtureCounter(client, None, SimpleNamespace(long_tcp=SimpleNamespace(counter_lock=Lock(), accepted=0)))
        client.recv.assert_not_called()


if __name__ == "__main__":
    unittest.main()
