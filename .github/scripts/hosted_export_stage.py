"""Project one fixed stage from one complete failed Android export invocation."""

import importlib.util
import re
from pathlib import Path


MAX_CAPTURE = 65536
STATUS = "INSTRUMENTATION_STATUS_CODE: "


def addressed_failure_stage(capture, suite, method, evidence, failure, allowed, *, command_status=0, capture_to_eof=False):
    # The bounded command exited, but an empty capture establishes no test start.
    if capture_to_eof and not capture and 0 < command_status < 124:
        return "instrument-command"
    if len(capture) > MAX_CAPTURE or not capture.endswith(b"\n") or b"\0" in capture:
        return "unknown"
    try:
        capture = capture.replace(b"\r\n", b"\n")
        if re.search(rb"[\x00-\x08\x0b-\x1f\x7f]", capture):
            return "unknown"
        text = capture.decode("utf-8")
        if any(separator in text for separator in ("\u0085", "\u2028", "\u2029")):
            return "unknown"
        lines = text.split("\n")
        if any(line.startswith("INSTRUMENTATION_STATUS_CODE:") and not line.startswith(STATUS) for line in lines):
            return "unknown"
        if any(line.startswith(evidence) for line in lines):
            return "unknown"
        markers = [index for index, line in enumerate(lines) if line.startswith(failure)]
        codes = [(index, line.removeprefix(STATUS)) for index, line in enumerate(lines) if line.startswith(STATUS)]
        statuses = [code for _, code in codes]
        if not markers and statuses == ["1", "0"]:
            if command_status == 0 and _completed_status(lines, suite, method) == 0:
                return "verification"
            return "unknown"
        if len(markers) != 1 or statuses not in (["1", "2", "-1"], ["1", "2", "-2"]):
            return "unknown"
        index = markers[0]
        # Only a one-field Bundle immediately after the known method start is evidence.
        if codes[0][0] + 1 != index or codes[1][0] != index + 1:
            return "unknown"
        stage = lines[index].removeprefix(failure)
        if stage not in allowed:
            return "unknown"
        terminal = _completed_status(lines[:index] + lines[index + 2:], suite, method)
        summary = [line.strip() for line in lines[lines.index("INSTRUMENTATION_RESULT: stream=") + 1:]]
        if (terminal not in (-1, -2) or summary.count("FAILURES!!!") != 1
                or [line for line in summary if line.startswith("Tests run:")] != ["Tests run: 1,  Failures: 1"]
                or any(line.startswith("OK (") for line in summary)):
            return "unknown"
        return stage
    except (OSError, ValueError):
        return "unknown"


def _completed_status(lines, suite, method):
    parser_path = Path(__file__).with_name("verify-extended-transport-results.py")
    spec = importlib.util.spec_from_file_location("transport_protocol", parser_path)
    protocol = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(protocol)
    completed, _ = protocol.read_protocol("\n".join(lines), suite, {method})
    return completed[method]
