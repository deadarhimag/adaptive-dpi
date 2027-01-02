"""Verify the single addressed system export case and its result marker."""
import argparse
import importlib.util
from pathlib import Path

from hosted_export_stage import addressed_failure_stage, _completed_status

SUITE = "org.adaptivedpi.android.HostedExportInstrumentedTest"
METHOD = "restoresReportAtLargeFontAndExportsThroughSystemApps"
KEY = "INSTRUMENTATION_STATUS: hostedExportEvidence="
FAILURE = "INSTRUMENTATION_STATUS: hostedExportFailure="
STATUS = "INSTRUMENTATION_STATUS_CODE: "
RESULT = "COMPOSE_LARGE_TEXT_CHOOSER_READ_DOWNLOADS_SAVE_CANCEL"
LIMIT = 65536
SAF_SUITE = "org.adaptivedpi.android.HostedSafProcessInstrumentedTest"
SAF_METHOD = "returnsFromOpenTransportPickerAfterProcessDeath"
SAF_KEY = "INSTRUMENTATION_STATUS: hostedSafProcessEvidence="
SAF_RESULT = "RETURNED_TO_NEW_PROCESS_OLD_SNAPSHOT_UNAVAILABLE_FRESH_SAVE"


def verify_saf_registration(capture):
    if len(capture) > LIMIT or not capture.endswith(b"\n") or b"\0" in capture:
        raise ValueError("Invalid instrumentation registration capture")
    app = "org.adaptivedpi.android"
    test_app = app + ".test"
    prefix = f"instrumentation:{test_app}/".encode("ascii")
    expected = [
        f"instrumentation:{test_app}/androidx.test.runner.AndroidJUnitRunner (target={app})",
        f"instrumentation:{test_app}/org.adaptivedpi.android.HostedSafObserverRunner (target={test_app})",
    ]
    actual = [line.removesuffix(b"\r").decode("ascii") for line in capture.split(b"\n")
              if line.startswith(prefix)]
    if sorted(actual) != sorted(expected):
        raise ValueError("Expected two independently targeted runner registrations")


def verify(capture, *, saf_process=False):
    suite, method, key, result = (
        (SAF_SUITE, SAF_METHOD, SAF_KEY, SAF_RESULT) if saf_process else (SUITE, METHOD, KEY, RESULT)
    )
    if len(capture) > LIMIT or not capture.endswith(b"\n") or b"\0" in capture:
        raise ValueError("Invalid instrumentation capture")
    lines = capture.decode("utf-8").splitlines()
    other_key = KEY if saf_process else SAF_KEY
    if any(line.startswith((FAILURE, other_key)) for line in lines):
        raise ValueError("An addressed failure cannot qualify export")
    markers = [index for index, line in enumerate(lines) if line.startswith(key)]
    codes = [(index, line.removeprefix(STATUS)) for index, line in enumerate(lines) if line.startswith(STATUS)]
    if len(markers) != 1 or [code for _, code in codes] != ["1", "2", "0"]:
        raise ValueError("Expected one export marker in one completed method")
    index = markers[0]
    if lines[index] != key + result or not codes[0][0] < index or codes[1][0] != index + 1:
        raise ValueError("Export marker is outside its expected result")
    # The progress bundle belongs to status 2. Stripping it must not carry
    # identity fields from that bundle over to the terminal status 0.
    if any(line.strip() for line in lines[codes[0][0] + 1:index]):
        raise ValueError("The export marker must be the only field in its status")
    path = Path(__file__).with_name("verify-extended-transport-results.py")
    spec = importlib.util.spec_from_file_location("transport_protocol", path)
    parser = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(parser)
    completed, _ = parser.read_protocol("\n".join(lines[:index] + lines[index + 2:]), suite, {method})
    if completed != {method: 0}:
        raise ValueError("The addressed export method did not pass")
    return result


def negative_kind(capture, *, saf_process=False):
    """Distinguish a closed crash or method failure from an unusable protocol."""
    if len(capture) > LIMIT or not capture.endswith(b"\n"):
        return "protocol"
    try:
        text = capture.replace(b"\r\n", b"\n").decode("utf-8")
        if any(ord(char) < 32 and char not in "\t\n" or 127 <= ord(char) <= 159
               or char in "\u2028\u2029" for char in text):
            return "protocol"
        lines = text.split("\n")
        if [line for line in lines if line] in (
            ["INSTRUMENTATION_RESULT: shortMsg=Process crashed", "INSTRUMENTATION_CODE: 0"],
            ["INSTRUMENTATION_RESULT: shortMsg=Process crashed.", "INSTRUMENTATION_CODE: 0"],
        ):
            return "process-crashed"
        suite, method = (SAF_SUITE, SAF_METHOD) if saf_process else (SUITE, METHOD)
        codes = [line.removeprefix(STATUS) for line in lines if line.startswith(STATUS)]
        if codes not in (["1", "-1"], ["1", "-2"]):
            return "protocol"
        if any(line.startswith((KEY, SAF_KEY, FAILURE)) for line in lines):
            return "protocol"
        completed = _completed_status(lines, suite, method)
        summary = [line.strip() for line in lines[lines.index("INSTRUMENTATION_RESULT: stream=") + 1:]]
        if (completed in (-1, -2) and summary.count("FAILURES!!!") == 1
                and [line for line in summary if line.startswith("Tests run:")]
                    == ["Tests run: 1,  Failures: 1"]
                and not any(line.startswith("OK (") for line in summary)):
            return "test-result"
    except (OSError, ValueError):
        pass
    return "protocol"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--failure-stage", action="store_true")
    mode.add_argument("--saf-process", action="store_true")
    mode.add_argument("--saf-diagnosis", action="store_true")
    mode.add_argument("--saf-registration", action="store_true")
    parser.add_argument("--command-status", type=int, default=0)
    parser.add_argument("--capture-to-eof", action="store_true")
    parser.add_argument("capture", type=Path)
    args = parser.parse_args()
    try:
        with args.capture.open("rb") as source:
            capture = source.read(LIMIT + 1)
        if args.saf_registration:
            verify_saf_registration(capture)
            return
        if args.saf_diagnosis:
            result = "saf-" + negative_kind(capture, saf_process=True)
        elif args.failure_stage:
            result = addressed_failure_stage(capture, SUITE, METHOD, KEY, FAILURE,
                                             {"compose", "chooser", "save", "cancel", "cleanup"},
                                             command_status=args.command_status, capture_to_eof=args.capture_to_eof)
            if result == "unknown" and args.command_status == 0 and args.capture_to_eof:
                result = "export-" + negative_kind(capture)
        else:
            result = verify(capture, saf_process=args.saf_process)
    except (OSError, ValueError):
        if args.saf_registration:
            parser.exit(1, "The hosted SAF runner registrations were not verified.\n")
        if not args.failure_stage:
            parser.exit(1, "The addressed export result was not verified.\n")
        result = "unknown"
    print(result)


if __name__ == "__main__":
    main()
