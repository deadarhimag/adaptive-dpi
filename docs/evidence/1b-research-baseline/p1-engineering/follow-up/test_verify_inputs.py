"""Негативные проверки целостности и точного восстановления для локальной сверки."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
from zipfile import ZipFile

from verify_inputs import BASE, PINS, TREE, audit, tree_patch, verify_c1, verify_s1


def rejects(label, callback, reason):
    try:
        callback()
    except (ValueError, subprocess.CalledProcessError) as error:
        if reason not in str(error):
            raise
        return label
    raise AssertionError(label + ": accepted mutated input")


def check_c1_archive_pin(original, work):
    payload = "REPORT.md"
    manifest_name = "manifest.json"
    sums_name = "SHA256SUMS.txt"
    with ZipFile(original) as accepted:
        original_receipt = audit(accepted, original, PINS["c1"][1])
        files = {name: accepted.read(name) for name in accepted.namelist()}

    # Перепаковка меняет байты отчёта, но согласует все внутренние контрольные суммы.
    files[payload] += b"\narchive identity negative control\n"
    manifest = json.loads(files[manifest_name])
    sums = "".join(
        f"{hashlib.sha256(files[name]).hexdigest()}  {name}\n"
        for name in sorted(files.keys() - {manifest_name, sums_name})
    )
    files[sums_name] = sums.encode()
    for entry in manifest["files"]:
        if entry["path"] in (payload, sums_name):
            changed = files[entry["path"]]
            identity = {"size": len(changed), "sha256": hashlib.sha256(changed).hexdigest()}
            entry.update(identity)
            if entry["relation"] == "identical":
                entry["original"] = identity
    files[manifest_name] = (json.dumps(manifest, ensure_ascii=False) + "\n").encode()
    repacked = work / original.name
    with ZipFile(repacked, "w") as archive:
        for name, body in files.items():
            archive.writestr(name, body)
    with ZipFile(repacked) as archive:
        # Изолируем внешний пин от всех остальных проверок при тех же байтах.
        unpinned = audit(archive, repacked, None)
        assert unpinned["checksums"] == original_receipt["checksums"]
        assert unpinned["manifestEntries"] == original_receipt["manifestEntries"]
        assert unpinned["sha256"] != original_receipt["sha256"]
        control = rejects("c1_pinned_hash_rejects_self_consistent_repack",
                          lambda: audit(archive, repacked, PINS["c1"][1]), ": sha256")
    return control, {
        "original": original_receipt,
        "repackedWithoutPin": unpinned,
        "repackedWithPin": {"outcome": "rejected", "check": "sha256"},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--inputs", type=Path, required=True)
    args = parser.parse_args()
    original = args.inputs / PINS["s1"][0]
    with tempfile.TemporaryDirectory() as work, ZipFile(original) as exact:
        altered = Path(work) / "changed.zip"
        path = "evidence/source.json"
        raw = exact.read(path)
        old = json.loads(raw)
        forged = dict(old, producerIdentity={**old["producerIdentity"], "sha256": "0"*64})
        changed = (json.dumps(forged) + "\n").encode()
        with ZipFile(altered, "w") as archive:
            for name in exact.namelist():
                archive.writestr(name, changed if name == path else exact.read(name))
        with ZipFile(altered) as archive:
            outputs = [
                rejects("externally_pinned_hash_rejects_repacked_zip",
                        lambda: audit(archive, altered, PINS["s1"][1]), ": sha256"),
                rejects("untrusted_container_rejects_changed_member_at_current_checksum",
                        lambda: audit(archive, altered, None), ": checksum"),
                rejects("unknown_producer_rejected_even_with_consistent_input_json",
                        lambda: verify_s1(args.repo.resolve(), archive), "S1 Kotlin producer"),
            ]
        patch = exact.read("changes/qwen-avd.diff")
        prior = bytes.fromhex(old["after"]["sha256"])
        mutated = {**old["after"], "sha256": hashlib.sha256(prior).hexdigest()}
        outputs.append(rejects("exact_tree_apply_rejects_wrong_expected_candidate_sha256",
                       lambda: tree_patch(args.repo.resolve(), TREE, patch, {old["path"]: mutated}),
                       ": application"))
        c1_archive = args.inputs / PINS["c1"][0]
        apk_path = args.inputs / PINS["c1Apk"][0]
        member = "evidence/build-receipt.json"
        with ZipFile(c1_archive) as accepted, ZipFile(apk_path) as apk:
            apk_identity = audit(apk, apk_path, PINS["c1Apk"][1], is_apk=True)
            for label, slot, value, reason in [
                ("changed_signer_with_exact_apk", "verifiedPublicSignerSha256", "0" * 64, "accepted signer receipt"),
                ("changed_method_with_exact_apk", "method", "notTheAcceptedMethod", "accepted DEX method receipt"),
                ("changed_class_with_exact_apk", "class", "other.Instrumentation", "accepted DEX method receipt"),
                ("changed_signature_with_exact_apk", "proto", "(I)V", "accepted DEX method receipt"),
                ("changed_access_with_exact_apk", "publicInstance", 1, "accepted DEX method receipt"),
            ]:
                forged_receipt = json.loads(accepted.read(member))
                android = forged_receipt["androidTest"]
                target = android if slot in android else android["dexMethod"]
                target[slot] = value
                forged_archive = Path(work) / (label + ".zip")
                with ZipFile(forged_archive, "w") as archive:
                    for name in accepted.namelist():
                        archive.writestr(name, json.dumps(forged_receipt).encode() if name == member else accepted.read(name))
                with ZipFile(forged_archive) as archive:
                    outputs.append(rejects(label, lambda: verify_c1(args.repo.resolve(), archive, apk, apk_identity),
                                           reason))
        c1_control, c1_identity = check_c1_archive_pin(c1_archive, Path(work))
        outputs.append(c1_control)
    print(json.dumps({"base": BASE, "passed": len(outputs), "controls": outputs,
                      "c1ArchiveIdentity": c1_identity}, indent=2))


if __name__ == "__main__":
    main()
