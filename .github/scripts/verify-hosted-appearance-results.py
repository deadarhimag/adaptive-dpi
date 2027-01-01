"""Verify one addressed startup appearance invocation on the selected guest."""
import argparse
import importlib.util
from pathlib import Path
import re

SUITE = "org.adaptivedpi.android.HostedAppearanceInstrumentedTest"
METHOD = "observesStartupBarsAndNavigationDirection"
RECEIPT = "INSTRUMENTATION_STATUS: hostedAppearanceEvidence="
FAILURE = "INSTRUMENTATION_STATUS: hostedAppearanceFailure="
CHECKPOINTS = ("first-window", "live-bars", "direction")
STATUS = "INSTRUMENTATION_STATUS_CODE: "
MAX_CAPTURE = 65536


def capture_lines(capture):
    if len(capture) > MAX_CAPTURE:
        raise ValueError("Instrumentation capture exceeds its limit")
    return capture.decode("utf-8").splitlines()


def completed_status(lines):
    parser_path = Path(__file__).with_name("verify-extended-transport-results.py")
    spec = importlib.util.spec_from_file_location("transport_protocol", parser_path)
    parser = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(parser)
    completed, _ = parser.read_protocol("\n".join(lines), SUITE, {METHOD})
    return completed[METHOD]


def verify(capture, direction):
    lines = capture_lines(capture)
    if any(line.startswith(FAILURE) for line in lines):
        raise ValueError("A failure checkpoint cannot qualify appearance")
    markers = [index for index, line in enumerate(lines) if line.startswith(RECEIPT)]
    codes = [(index, line.removeprefix(STATUS)) for index, line in enumerate(lines) if line.startswith(STATUS)]
    if len(markers) != 1 or [code for _, code in codes] != ["1", "2", "0"]:
        raise ValueError("Expected one appearance marker in one completed method")
    index = markers[0]
    match = re.fullmatch(rf"{direction},nav=([012]),APP_WINDOW", lines[index].removeprefix(RECEIPT))
    if not match or not codes[0][0] < index or codes[1][0] != index + 1:
        raise ValueError("Appearance marker is not bound to the selected method and profile")
    if completed_status(lines[:index] + lines[index + 2:]) != 0:
        raise ValueError("The addressed appearance method did not pass")
    return match.group(1)


def failure_stage(capture, direction):
    if not capture.endswith(b"\n") or b"\0" in capture:
        return "unknown"
    lines = capture_lines(capture)
    if any(line.startswith(RECEIPT) for line in lines):
        return "unknown"
    markers = [index for index, line in enumerate(lines) if line.startswith(FAILURE)]
    codes = [(index, line.removeprefix(STATUS)) for index, line in enumerate(lines) if line.startswith(STATUS)]
    statuses = [code for _, code in codes]
    if not markers and statuses == ["1", "0"] and completed_status(lines) == 0:
        return "verification"
    if len(markers) != 1 or statuses not in (["1", "2", "-1"], ["1", "2", "-2"]):
        return "unknown"
    index = markers[0]
    # The checkpoint is a distinct Bundle between the start and terminal bundles,
    # never a line recovered from the failure stack or the test summary.
    if codes[0][0] + 1 != index or codes[1][0] != index + 1:
        return "unknown"
    value = lines[index].removeprefix(FAILURE)
    if value not in {f"{direction}:{checkpoint}" for checkpoint in CHECKPOINTS}:
        return "unknown"
    terminal = completed_status(lines[:index] + lines[index + 2:])
    summary_index = lines.index("INSTRUMENTATION_RESULT: stream=")
    summary = [line.strip() for line in lines[summary_index + 1:]]
    if (terminal not in (-1, -2) or summary.count("FAILURES!!!") != 1
            or summary.count("Tests run: 1,  Failures: 1") != 1
            or any(line.startswith("OK (") for line in summary)):
        return "unknown"
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--failure-stage", action="store_true")
    parser.add_argument("direction", choices=("ltr", "rtl"))
    parser.add_argument("capture", type=Path)
    args = parser.parse_args()
    try:
        with args.capture.open("rb") as source:
            capture = source.read(MAX_CAPTURE + 1)
        result = failure_stage(capture, args.direction) if args.failure_stage else verify(capture, args.direction)
    except (OSError, ValueError):
        if not args.failure_stage:
            parser.exit(1, "The addressed appearance result was not verified.\n")
        result = "unknown"
    print(result)


if __name__ == "__main__":
    main()
