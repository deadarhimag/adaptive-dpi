"""Bind the component receipt and the targeted JUnit outcome to one raw capture."""
import argparse
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
from xml.etree import ElementTree as ET

SUITE = "org.adaptivedpi.android.BlockingAdmissionInstrumentedTest"
METHOD = "keepsConnectionAfterInjectedPrepareFailure"
BUNDLE = "INSTRUMENTATION_STATUS: blockingAdmissionEvidence="
CODE = "INSTRUMENTATION_STATUS_CODE: "


def protocol_parser():
    path = Path(__file__).resolve().parents[2] / ".github/scripts/verify-extended-transport-results.py"
    spec = importlib.util.spec_from_file_location("transport_results", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def bind(run_id, raw):
    lines = raw.decode("utf-8").splitlines()
    receipts = [i for i, line in enumerate(lines) if line.startswith(BUNDLE)]
    statuses = [(i, line.removeprefix(CODE)) for i, line in enumerate(lines) if line.startswith(CODE)]
    if len(receipts) != 1 or [code for _, code in statuses] != ["1", "2", "0"]:
        raise ValueError("Ожидались один Bundle и статусы начала, квитанции и успеха")
    index = receipts[0]
    if not statuses[0][0] < index or statuses[1][0] != index + 1:
        raise ValueError("Квитанция должна находиться внутри активного целевого теста")
    parser = protocol_parser()
    test_lines = lines[:index] + lines[index + 2:]
    completed, elapsed = parser.read_protocol("\n".join(test_lines), SUITE, {METHOD})
    if completed != {METHOD: 0}:
        raise ValueError("Целевой тест не завершился успешно")

    qualifier = Path(__file__).with_name("t7-blocking-admission-receipt.cjs").resolve()
    outcome = subprocess.run(
        ["node", "-e",
         "const {qualifyReceipt}=require(process.argv[1]);"
         "const raw=require('node:fs').readFileSync(0,'utf8');"
         "console.log(JSON.stringify(qualifyReceipt(raw,process.argv[2])));",
         str(qualifier), run_id],
        input=lines[index].removeprefix(BUNDLE), encoding="utf-8",
        capture_output=True, check=True,
    )
    receipt = json.loads(outcome.stdout)
    if receipt.get("status") != "COMPONENT_POLICY" or receipt.get("runId") != run_id:
        raise ValueError(f"Квитанция не квалифицирована: {receipt.get('reason', 'scope')}")
    xml = io.BytesIO()
    parser.write_junit(xml, completed, elapsed, SUITE)
    root = ET.fromstring(xml.getvalue())
    properties = ET.Element("properties")
    root.insert(0, properties)
    for name, value in {
        "blockingAdmissionRunId": run_id,
        "captureId": receipt["captureId"],
        "pid": str(receipt["pid"]),
        "instrumentationSha256": hashlib.sha256(raw).hexdigest(),
    }.items():
        ET.SubElement(properties, "property", name=name, value=value)
    ET.indent(root, space="  ")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id")
    parser.add_argument("instrumentation", type=Path)
    parser.add_argument("junit", type=Path)
    args = parser.parse_args()
    try:
        junit = bind(args.run_id, args.instrumentation.read_bytes())
        with args.junit.open("xb") as output:
            output.write(junit)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        parser.exit(1, f"UNKNOWN: {error}\n")
    print("COMPONENT_POLICY")


if __name__ == "__main__":
    main()
