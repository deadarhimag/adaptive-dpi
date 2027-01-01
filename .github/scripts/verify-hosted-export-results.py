"""Verify the single addressed system export case and its result marker."""
import argparse
import importlib.util
from pathlib import Path

from hosted_export_stage import addressed_failure_stage

SUITE = "org.adaptivedpi.android.HostedExportInstrumentedTest"
METHOD = "restoresReportAtLargeFontAndExportsThroughSystemApps"
KEY = "INSTRUMENTATION_STATUS: hostedExportEvidence="
FAILURE = "INSTRUMENTATION_STATUS: hostedExportFailure="
STATUS = "INSTRUMENTATION_STATUS_CODE: "
RESULT = "COMPOSE_LARGE_TEXT_CHOOSER_READ_DOWNLOADS_SAVE_CANCEL"
LIMIT = 65536


def verify(capture):
    if len(capture) > LIMIT or not capture.endswith(b"\n") or b"\0" in capture:
        raise ValueError("Invalid instrumentation capture")
    lines = capture.decode("utf-8").splitlines()
    if any(line.startswith(FAILURE) for line in lines):
        raise ValueError("An addressed failure cannot qualify export")
    markers = [index for index, line in enumerate(lines) if line.startswith(KEY)]
    codes = [(index, line.removeprefix(STATUS)) for index, line in enumerate(lines) if line.startswith(STATUS)]
    if len(markers) != 1 or [code for _, code in codes] != ["1", "2", "0"]:
        raise ValueError("Expected one export marker in one completed method")
    index = markers[0]
    if lines[index] != KEY + RESULT or not codes[0][0] < index or codes[1][0] != index + 1:
        raise ValueError("Export marker is outside its expected result")
    path = Path(__file__).with_name("verify-extended-transport-results.py")
    spec = importlib.util.spec_from_file_location("transport_protocol", path)
    parser = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(parser)
    completed, _ = parser.read_protocol("\n".join(lines[:index] + lines[index + 2:]), SUITE, {METHOD})
    if completed != {METHOD: 0}:
        raise ValueError("The addressed export method did not pass")
    return RESULT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--failure-stage", action="store_true")
    parser.add_argument("--command-status", type=int, default=0)
    parser.add_argument("--capture-to-eof", action="store_true")
    parser.add_argument("capture", type=Path)
    args = parser.parse_args()
    try:
        with args.capture.open("rb") as source:
            capture = source.read(LIMIT + 1)
        if args.failure_stage:
            result = addressed_failure_stage(capture, SUITE, METHOD, KEY, FAILURE,
                                             {"compose", "chooser", "save", "cancel", "cleanup"},
                                             command_status=args.command_status, capture_to_eof=args.capture_to_eof)
        else:
            result = verify(capture)
    except (OSError, ValueError):
        if not args.failure_stage:
            parser.exit(1, "The addressed export result was not verified.\n")
        result = "unknown"
    print(result)


if __name__ == "__main__":
    main()
