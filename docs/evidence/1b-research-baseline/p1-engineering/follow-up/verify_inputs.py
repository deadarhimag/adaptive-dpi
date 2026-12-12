"""Проверить идентичность ранее принятых комплектов и происхождение материалов."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from xml.etree import ElementTree
from zipfile import ZipFile

BASE = "4d94803bf984d585780a46907b1e481f697613ba"
TREE = "7dabb0633bfb93c8c5cbb4692d2c0d8fdc5d33c9"
PINS = {
    "s1": ("adaptive-dpi-review-transport-s1-engineering-solution.zip",
           "c96e15c0a9c9c6f7d86ecbb378ef518b5d77fd85ba87263e93ea1548a21d4760"),
    "cap32": ("adaptive-dpi-review-hev-cap32-engineering-solution.zip",
              "72c1a2c4cd426c76bfc61926723acd8cb6e478e70fde797d21c848e5585b2ffb"),
    "c1": ("adaptive-dpi-review-C1-two-session-accounting.zip",
           "605bd985e991e5d8a45a3527a62f37a6f10c3ae0046c87e4b50a87447bd1bcc0"),
    "c1Apk": ("adaptive-dpi-C1-two-session-androidTest.apk",
              "26b4c9f0bccef1ca4a2deea99d0878e67986ce38d09432c7ec29dff8049d0bba"),
}


C1_SIGNER = "31ad356dce8f92ae8bd936a3fd2edf77e8a1afc4ce1e2f179db4ffcacfc5c0eb"
C1_DEX = "classes3.dex"
C1_METHOD = {
    "class": "org.adaptivedpi.android.TunTransportInstrumentedTest",
    "method": "accountsForOrdinaryTcpAcrossTwoSessions",
    "proto": "()V",
    "publicInstance": True,
}


def require(ok, label):
    if not ok:
        raise ValueError(label)


def sha(body):
    return hashlib.sha256(body).hexdigest()


def git(repo, *args, env=None):
    command = ["git", "-c", f"safe.directory={repo.as_posix()}", "-C", str(repo), *args]
    return subprocess.check_output(command, env=env)


def audit(container, path, pinned, *, is_apk=False):
    checksum = sha(path.read_bytes())
    require(pinned is None or checksum == pinned, path.name + ": sha256")
    require(container.testzip() is None, path.name + ": crc")
    members = container.namelist()
    require(len(members) == len(set(members)), path.name + ": names")
    output = {"name": path.name, "size": path.stat().st_size, "sha256": checksum,
              "pinnedInputSha256": pinned, "crcMembers": len(members)}
    if is_apk:
        require(len(members) == 81 and "AndroidManifest.xml" in members, "APK structure")
        return output
    manifest = json.loads(container.read("manifest.json"))
    require(manifest["schemaVersion"] == 2, "schema")
    checks = [line.split("  ", 1) for line in container.read("SHA256SUMS.txt").decode().splitlines()]
    names = {path for _, path in checks}
    require(len(checks) == len(names) and names == set(members) - {"manifest.json", "SHA256SUMS.txt"},
            "checksum inventory")
    for checksum, name in checks:
        require(sha(container.read(name)) == checksum, name + ": checksum")
    records = manifest["files"]
    require(len(records) == len(members) - 1 and {r["path"] for r in records} == set(members) - {"manifest.json"},
            "manifest inventory")
    for record in records:
        raw = container.read(record["path"])
        require(len(raw) == record["size"] and sha(raw) == record["sha256"], record["path"] + ": manifest")
    output.update({"manifestEntries": len(records), "checksums": len(checks)})
    return output


def tree_patch(repo, start, patch, expected):
    with tempfile.TemporaryDirectory() as work:
        scratch = Path(work).resolve()
        git(scratch, "init", "--quiet")
        objects = git(repo, "rev-parse", "--path-format=absolute", "--git-path", "objects").decode().strip()
        env = dict(os.environ, GIT_ALTERNATE_OBJECT_DIRECTORIES=objects)
        git(scratch, "read-tree", start, env=env)
        patchfile = scratch / "changes.diff"
        patchfile.write_bytes(patch)
        git(scratch, "apply", "--cached", "--check", str(patchfile), env=env)
        git(scratch, "apply", "--cached", str(patchfile), env=env)
        for path, hashes in expected.items():
            body = git(scratch, "show", ":" + path, env=env)
            require(sha(body) == hashes["sha256"], path + ": application")
            wanted = hashes.get("gitBlob", hashes.get("blob"))
            require(git(scratch, "rev-parse", ":" + path, env=env).decode().strip() == wanted,
                    path + ": git blob")
        tree = git(scratch, "write-tree", env=env).decode().strip()
        git(scratch, "apply", "--cached", "--reverse", str(patchfile), env=env)
        require(git(scratch, "write-tree", env=env).decode().strip() == start, "reverse tree")
        return tree


def verify_s1(repo, archive):
    pins = json.loads(archive.read("evidence/source.json"))
    require(pins["base"] == BASE, "S1 base")
    source = git(repo, "show", BASE + ":" + pins["path"])
    require(sha(source) == pins["before"]["sha256"], "S1 preimage")
    spec = {"path": pins["producer"], **pins["producerIdentity"]}
    producer = git(repo, "show", BASE + ":" + spec["path"])
    require(sha(producer) == spec["sha256"], "S1 Kotlin producer")
    patch = archive.read("changes/qwen-avd.diff")
    require(sha(patch) == pins["patchSha256"], "S1 diff")
    tree = tree_patch(repo, TREE, patch, {pins["path"]: pins["after"]})
    with tempfile.TemporaryDirectory() as work:
        run = Path(work) / "s1"
        for name in ("changes/restore_review.py", "changes/test_reader_contract.py",
                     "changes/qwen-avd.diff", "evidence/source.json"):
            file = run / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(archive.read(name))
        done = subprocess.run([sys.executable, "-B", str(run / "changes/restore_review.py"), str(repo)],
                              check=True, capture_output=True, text=True)
    require("Ran 9 tests" in done.stderr and done.stderr.strip().endswith("OK"), "S1 restored controls")
    return {"base": BASE, "restoredTree": tree, "after": pins["after"], "producer": spec,
            "patchSha256": sha(patch), "reverseTree": TREE, "restoredControls": 9,
            "primaryResult": "both historical series partial", "upstreamTransportStatus": "OPEN P1"}


def verify_cap(repo, archive, arm_dir):
    checks = json.loads(archive.read("source/checks.json"))
    preflight = json.loads(archive.read("preflight.json"))
    arm = json.loads(archive.read("arm64/verification.json"))
    require(checks["revision"] == BASE, "cap32 revision")
    current = git(repo, "show", BASE + ":scripts/prepare-hev.py")
    old = git(repo, "show", checks["historical_tree"] + ":scripts/prepare-hev.py")
    require(current == old and sha(old) == checks["generator_A_sha256"], "cap32 generator")
    require(sha(archive.read("source/candidate-B.patch")) == checks["patch_sha256"], "cap32 patch")
    for name in "AB":
        require(checks["native_" + name + "_sha256"] == preflight["accepted_candidate_B_source"]["derived" + name + "Sha256"],
                "cap32 accepted native input " + name)
        file = arm_dir / (name + ".so") if arm_dir else None
        if file:
            require(sha(file.read_bytes()) == arm[name]["sha256"], "cap32 original arm64 bytes " + name)
    for check in preflight["actual_source_anchors"]:
        raw = git(repo, "show", check["revision_or_tree"] + ":" + check["path"])
        require(sha(raw) == check["sha256"], "cap32 test source " + check["path"])
    return {"base": BASE, "historicalTestTree": checks["historical_tree"], "candidatePatchSha256": checks["patch_sha256"],
            "derivedASha256": checks["native_A_sha256"], "derivedBSha256": checks["native_B_sha256"],
            "originalLocalElfSha256Checked": arm_dir is not None, "arm64AtEquality": {a: arm[a]["atEquality"] for a in "AB"},
            "priorGate": preflight["physical_LAN_preflight"], "physicalQualification": "open"}


def verify_c1(repo, archive, apk, apk_receipt):
    pins = json.loads(archive.read("source-identity.json"))
    receipt = json.loads(archive.read("evidence/build-receipt.json"))
    built = receipt["androidTest"]
    require(built["bytes"] == apk_receipt["size"] and built["sha256"] == apk_receipt["sha256"]
            and built["matchesStockCertificate"] is False, "C1 APK receipt")
    require(built["verifiedPublicSignerSha256"] == C1_SIGNER, "C1 accepted signer receipt")
    method = built["dexMethod"]
    require(method == C1_METHOD and method["publicInstance"] is True, "C1 accepted DEX method receipt")
    require(C1_DEX in apk.namelist() and C1_METHOD["method"].encode() in apk.read(C1_DEX),
            "C1 method name in expected DEX")
    require(pins["researchRef"] == BASE, "C1 research ref")
    for name, hashes in pins["files"].items():
        require(sha(archive.read("source/" + name)) == hashes["sha256"], "C1 exported source " + name)
    start = pins["originalAndroidTestTree"]
    patch = archive.read("androidTest.diff")
    require(sha(patch) == pins["gitPatchSha256"], "C1 diff identity")
    newtree = tree_patch(repo, start, patch, pins["files"])
    require(newtree == pins["candidateAndroidTestSourceTree"], "C1 candidate tree")
    shared = next(name for name in pins["files"] if name.endswith("/TunTransportInstrumentedTest.kt"))
    old_blob = git(repo, "rev-parse", start + ":" + shared).decode().strip()
    current_blob = git(repo, "rev-parse", BASE + ":" + shared).decode().strip()
    require(old_blob != current_blob, "C1 scoped source")
    totals = dict(xmlFiles=0, tests=0, failures=0, errors=0, skipped=0)
    for name in archive.namelist():
        if not (name.startswith("evidence/jvm/") and name.endswith(".xml")):
            continue
        xml = ElementTree.fromstring(archive.read(name))
        totals["xmlFiles"] += 1
        for key in ("tests", "failures", "errors", "skipped"):
            totals[key] += int(xml.get(key, "0"))
    require(totals == {"xmlFiles": 23, "tests": 198, "failures": 0, "errors": 0, "skipped": 0}, "C1 historical JVM")
    return {"base": BASE, "originalTree": start, "restoredTree": newtree, "reverseTree": start,
            "patchSha256": sha(patch), "originalInstrumentedTestBlob": old_blob,
            "currentInstrumentedTestBlob": current_blob, "historicalJvm": totals, "apkSignerFromAcceptedReceipt": built["verifiedPublicSignerSha256"],
            "androidTestClassMethodFromAcceptedReceipt": method, "dexWhereMethodNameChecked": C1_DEX,
            "apkSignatureCryptographicallyReverified": False, "stockSignatureCompatible": False,
            "systemExecution": "unconfirmed", "historicalC1": "FAIL/UNKNOWN"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--arm64", type=Path)
    args = parser.parse_args()
    repo = args.repo.resolve()
    require(git(repo, "rev-parse", BASE + "^{tree}").decode().strip() == TREE, "base identity")
    rows = {}
    paths = {key: args.inputs / row[0] for key, row in PINS.items()}
    for key, path in paths.items():
        with ZipFile(path) as archive:
            rows[key] = audit(archive, path, PINS[key][1], is_apk=key == "c1Apk")
    with ZipFile(paths["s1"]) as archive:
        rows["s1"]["sourceVerification"] = verify_s1(repo, archive)
    with ZipFile(paths["cap32"]) as archive:
        rows["cap32"]["sourceVerification"] = verify_cap(repo, archive, args.arm64)
    with ZipFile(paths["c1"]) as archive, ZipFile(paths["c1Apk"]) as apk:
        rows["c1"]["sourceVerification"] = verify_c1(repo, archive, apk, rows["c1Apk"])
    print(json.dumps({"base": BASE, "tree": TREE, "inputs": rows}, indent=2))


if __name__ == "__main__":
    main()
