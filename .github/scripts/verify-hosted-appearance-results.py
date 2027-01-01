"""Verify one addressed startup appearance invocation on the selected guest."""
import argparse
import importlib.util
from pathlib import Path
import re

SUITE = "org.adaptivedpi.android.HostedAppearanceInstrumentedTest"
METHOD = "observesStartupBarsAndNavigationDirection"
RECEIPT = "INSTRUMENTATION_STATUS: hostedAppearanceEvidence="
STATUS = "INSTRUMENTATION_STATUS_CODE: "
MAX_CAPTURE = 65536


def verify(capture, direction):
    if len(capture) > MAX_CAPTURE:
        raise ValueError("Instrumentation capture exceeds its limit")
    lines = capture.decode("utf-8").splitlines()
    markers = [index for index, line in enumerate(lines) if line.startswith(RECEIPT)]
    codes = [(index, line.removeprefix(STATUS)) for index, line in enumerate(lines) if line.startswith(STATUS)]
    if len(markers) != 1 or [code for _, code in codes] != ["1", "2", "0"]:
        raise ValueError("Expected one appearance marker in one completed method")
    index = markers[0]
    match = re.fullmatch(rf"{direction},nav=([012]),APP_WINDOW", lines[index].removeprefix(RECEIPT))
    if not match or not codes[0][0] < index or codes[1][0] != index + 1:
        raise ValueError("Appearance marker is not bound to the selected method and profile")
    parser_path = Path(__file__).with_name("verify-extended-transport-results.py")
    spec = importlib.util.spec_from_file_location("transport_protocol", parser_path)
    parser = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(parser)
    completed, _ = parser.read_protocol("\n".join(lines[:index] + lines[index + 2:]), SUITE, {METHOD})
    if completed != {METHOD: 0}:
        raise ValueError("The addressed appearance method did not pass")
    return match.group(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("direction", choices=("ltr", "rtl"))
    parser.add_argument("capture", type=Path)
    args = parser.parse_args()
    try:
        with args.capture.open("rb") as source:
            navigation_mode = verify(source.read(MAX_CAPTURE + 1), args.direction)
    except (OSError, ValueError):
        parser.exit(1, "The addressed appearance result was not verified.\n")
    print(navigation_mode)


if __name__ == "__main__":
    main()
