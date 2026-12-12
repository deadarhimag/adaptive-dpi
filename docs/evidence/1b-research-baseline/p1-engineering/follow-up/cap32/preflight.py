"""Read-only preflight for the known emulator-only AndroidTest and its source."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import subprocess
import zipfile

BUILD = "4475683ab436f1c7cfea4ba7ecbd08cb4e1907a9"
REVIEW = "4d94803bf984d585780a46907b1e481f697613ba"
ARCHIVE = "02b95db71c07e7c757f998f2599347b27dbd35c77d953c2655efdbfbc476eff8"
APK = "c19fac7477040fd95a5b4650adcbf98563b142fd02b6e98eae3d7d8aba521b7e"
BASE = "app/src/androidTest/"
TEST = BASE + "kotlin/org/adaptivedpi/android/ApplicationTransportInstrumentedTest.kt"
HELPER = BASE + "java/org/adaptivedpi/android/"
MIXED = "researchMixedCapacityRetainsUdpAtBoundary"
ALIAS = ".".join(map(str, (10, 0, 2, 2)))

def sha(data):
    return hashlib.sha256(data).hexdigest()

def verify(condition, detail):
    if not condition:
        raise ValueError(detail)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--archive", type=Path, required=True)
    args = parser.parse_args()
    repo = args.repo.resolve()
    data = args.archive.read_bytes()
    verify(sha(data) == ARCHIVE, "archive identity")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        apk = archive.read("artifacts/common/app-debug-androidTest.apk")
        accepted = json.loads(archive.read("evidence/HEV-ANDROID-SOURCE.json"))
    verify(sha(apk) == APK, "instrumentation APK identity")
    with zipfile.ZipFile(io.BytesIO(apk)) as app:
        dex = [app.read(name) for name in app.namelist() if name.endswith(".dex")]
        verify(dex and any(b"comparesHevAppCapacityAt32" in x for x in dex), "missing TCP reference method")
        verify(all(MIXED.encode() not in x for x in dex), "mixed method name unexpectedly present")
    rows = []
    for rev, path, required in [
        (BUILD, TEST, [f'assertEquals("{ALIAS}", target)']),
        (BUILD, HELPER + "HevCapacityProbe.java", [f'"{ALIAS}".equals(ip.getHostAddress())']),
        (REVIEW, TEST, [f'assertEquals("{ALIAS}", target)', f'assertEquals("{ALIAS}", it)', "fun " + MIXED]),
        (REVIEW, HELPER + "AppTransportProbe.java", [f'"{ALIAS}".equals(ip.getHostAddress())']),
    ]:
        blob = subprocess.check_output(["git", "-c", "safe.directory=" + repo.as_posix(),
                    "-C", str(repo), "show", rev + ":" + path])
        lines = blob.decode().splitlines()
        hits = [[n for n, line in enumerate(lines, start=1) if s in line] for s in required]
        verify(all(hits), "required source anchors")
        rows.append({"revision_or_tree": rev, "path": path, "sha256": sha(blob), "anchor_lines":hits})
    generated = json.loads((Path(__file__).parent / "source/checks.json").read_bytes())
    for arm in "AB":
        verify(generated["native_" + arm + "_sha256"] == accepted["derived" + arm + "Sha256"], "historical native input hash")
    print(json.dumps({"historical_archive": ARCHIVE, "common_test": APK, "dex_count":len(dex),
        "historical_tcp_method_present":True, "historical_mixed_method_name_present":False,
        "actual_source_anchors":rows, "generated_inputs_match_accepted":True,
        "physical_LAN_preflight":"BLOCKED_KNOWN_EMULATOR_ONLY",
        "accepted_candidate_B_source":accepted}, indent=2))

if __name__ == "__main__":
    main()
