"""Автономные контроли T07 для обработчиков TCP-фикстуры."""

import errno
import importlib.util
import io
import json
from pathlib import Path
import struct
from types import SimpleNamespace
import unittest
from contextlib import redirect_stdout
from unittest.mock import Mock, patch


spec = importlib.util.spec_from_file_location(
    "transport_fixture", Path(__file__).resolve().parents[1] / "transport-fixture.py"
)
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


class FixtureInput(io.RawIOBase):
    def __init__(self, chunks, error):
        self.chunks = iter(chunks)
        self.error = error
        self.delivered = 0

    def readable(self):
        return True

    def readinto(self, target):
        chunk = next(self.chunks, b"")
        if not chunk and self.error is not None:
            raise self.error
        target[:len(chunk)] = chunk
        self.delivered += len(chunk)
        return len(chunk)


class TransportFixtureTests(unittest.TestCase):
    def assert_trace(self, handler, instance, expected, *, attempt=None):
        output = io.StringIO()
        with (
            patch("socket.socket", side_effect=AssertionError("T07 запрещает открытие сокета")),
            patch("socket.create_connection", side_effect=AssertionError("T07 запрещает соединение")),
            redirect_stdout(output),
        ):
            handler.handle(instance)

        lines = output.getvalue().splitlines()
        events = [json.loads(line.removeprefix("TCP_EVENT ")) for line in lines if line.startswith("TCP_EVENT ")]
        self.assertNotIn("synthetic-detail", output.getvalue())
        self.assertEqual(len(events), len(expected), events)
        self.assertEqual(sum(event["event"] == "finish" for event in events), 1)
        self.assertEqual(len({event["connection"] for event in events}), 1)
        stamps = [event["monotonicNs"] for event in events]
        self.assertEqual(stamps, sorted(stamps))
        for event, (name, received, payload, sent, error) in zip(events, expected):
            record = {
                "fixture": "echo" if handler is fixture.TcpEcho else "long",
                "event": name,
                "received": received,
                "payloadReceived": payload,
                "sent": sent,
                "error": type(error).__name__ if error is not None else None,
                "errno": error.errno if error is not None else None,
            }
            if attempt is not None:
                record["attempt"] = attempt
            self.assertIs(type(event["connection"]), int)
            self.assertIs(type(event["monotonicNs"]), int)
            self.assertGreater(event["connection"], 0)
            self.assertGreater(event["monotonicNs"], 0)
            self.assertEqual(
                {key: value for key, value in event.items() if key not in {"connection", "monotonicNs"}},
                record,
            )

    def echo(self, chunks, error, expected, *, write_error=None, attempt=None):
        actions = [*chunks, error if error is not None else b""]
        request = Mock()
        request.recv.side_effect = actions
        request.sendall.side_effect = write_error
        instance = SimpleNamespace(request=request, server=SimpleNamespace(trace_attempt=attempt))
        self.assert_trace(fixture.TcpEcho, instance, expected, attempt=attempt)
        request.settimeout.assert_called_once_with(10)
        self.assertEqual(request.sendall.call_count, len(chunks))
        for call, chunk in zip(request.sendall.call_args_list, chunks):
            self.assertEqual(call.args, (chunk,))

    def long(self, chunks, error, expected, reply):
        source = FixtureInput(chunks, error)
        instance = SimpleNamespace(request=Mock(), wfile=io.BytesIO())
        with io.BufferedReader(source) as instance.rfile:
            self.assert_trace(fixture.LongTcpFixture, instance, expected)
        instance.request.settimeout.assert_called_once_with(85)
        self.assertEqual(source.delivered, sum(map(len, chunks)))
        self.assertEqual(instance.wfile.getvalue(), reply)

    def echo_end(self, error):
        self.echo([], error, [
            ("handler-start", 0, 0, 0, None),
            ("finish", 0, 0, 0, error),
        ])

    def idle_end(self, error):
        self.long([b"I"], error, [
            ("handler-start", 0, 0, 0, None),
            ("command-read", 1, 0, 0, None),
            ("finish", 1, 0, 1, error),
        ], b"I")

    def upload_end(self, chunks, error, reply):
        payload = sum(map(len, chunks)) - 1
        expected = [("handler-start", 0, 0, 0, None), ("command-read", 1, 0, 0, None)]
        if payload:
            first = len(chunks[0]) - 1
            if len(chunks[0]) == 1:
                first = len(chunks[1])
            expected.append(("payload-start", first + 1, first, 0, None))
        expected.append(("finish", payload + 1, payload, len(reply), error))
        self.long(chunks, error, expected, reply)

    def test_echo_timeout(self):
        self.echo_end(TimeoutError(errno.ETIMEDOUT, "synthetic-detail"))

    def test_echo_reset(self):
        self.echo_end(ConnectionResetError(errno.ECONNRESET, "synthetic-detail"))

    def test_echo_eof(self):
        self.echo_end(None)

    def test_idle_timeout(self):
        self.idle_end(TimeoutError(errno.ETIMEDOUT, "synthetic-detail"))

    def test_idle_reset(self):
        self.idle_end(ConnectionResetError(errno.ECONNRESET, "synthetic-detail"))

    def test_idle_eof(self):
        self.idle_end(None)

    def test_upload_reset_without_payload(self):
        self.upload_end([b"U"], ConnectionResetError(errno.ECONNRESET, "synthetic-detail"), b"")

    def test_upload_reset_after_partial_payload(self):
        self.upload_end([b"U" + b"x" * 100], ConnectionResetError(errno.ECONNRESET, "synthetic-detail"), b"")

    def test_upload_timeout_after_multiple_chunks(self):
        self.upload_end([b"U", b"x" * 35, b"y" * 65], TimeoutError(errno.ETIMEDOUT, "synthetic-detail"), b"")

    def test_upload_eof_without_payload(self):
        self.upload_end([b"U"], None, b"NO")

    def test_upload_eof_after_partial_payload(self):
        self.upload_end([b"U" + b"x" * 100], None, b"NO")

    def test_upload_complete(self):
        expected = struct.pack("!281I", *range(281))
        self.upload_end([b"U" + expected[:100], expected[100:]], None, b"OK")

    def test_upload_complete_with_wrong_content(self):
        self.upload_end([b"U" + b"x" * 1124], None, b"NO")

    def test_echo_multiple_chunks(self):
        self.echo([b"abc", b"defgh"], None, [
            ("handler-start", 0, 0, 0, None),
            ("first-read", 3, 3, 0, None),
            ("finish", 8, 8, 8, None),
        ], attempt=0)

    def test_echo_write_error_preserves_input_progress(self):
        error = BrokenPipeError(errno.EPIPE, "synthetic-detail")
        self.echo([b"abc"], None, [
            ("handler-start", 0, 0, 0, None),
            ("first-read", 3, 3, 0, None),
            ("finish", 3, 3, 0, error),
        ], write_error=error)


if __name__ == "__main__":
    unittest.main()
