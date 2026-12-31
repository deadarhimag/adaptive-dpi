"""Сверка уже полученных квитанций AVD по §5.5 ROADMAP."""

import argparse
from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
from runpy import run_path


REQUIRED = {"29-basic", "34-basic", "34-extended", "36-basic"}
OPTIONAL = "37-basic"
SHA256 = r"[0-9a-f]{64}"
ABI = "x86_64"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique_fields(pairs):
    fields = dict(pairs)
    require(len(fields) == len(pairs), "Повтор поля JSON")
    return fields


def read_object(path, digest=None):
    payload = path.read_bytes()
    if digest is not None:
        require(matches(SHA256, digest) and sha256(payload).hexdigest() == digest,
                f"{path.name}: SHA-256 не совпадает")
    value = json.loads(payload.decode("utf-8"), object_pairs_hook=unique_fields)
    require(isinstance(value, dict), f"{path.name}: ожидается объект JSON")
    return value


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def image_matches(api, image):
    target = r"android-37(?:\.0)?" if api == 37 else f"android-{api}"
    return matches(rf"system-images;{target};[a-z0-9_]+;{ABI}", image)


def validate_identity(identity):
    require(isinstance(identity, dict) and set(identity) == {
        "revision", "tree", "runId", "runAttempt", "appSha256", "androidTestSha256",
    }, "Неполная идентичность матрицы")
    require(all(matches(r"[0-9a-f]{40}", identity[key]) for key in ("revision", "tree")),
            "Неверная идентичность ревизии")
    require(all(type(identity[key]) is int and identity[key] > 0 for key in ("runId", "runAttempt")),
            "Неверная идентичность запуска")
    require(all(matches(SHA256, identity[key]) for key in ("appSha256", "androidTestSha256")),
            "Неверная идентичность пары APK")


def read_api37(directory, digest):
    # Квитанция официального источника поступает от проверяющего входы матрицы.
    require(matches(SHA256, digest), "Нужна привязка к проверке официального образа API 37")
    evidence = read_object(directory / "api37-image.json", digest)
    require(type(evidence.get("api")) is int and evidence["api"] == 37 and evidence.get("abi") == ABI,
            "Неверный профиль проверки образа API 37")
    catalogs = evidence.get("catalogs")
    require(isinstance(catalogs, list) and catalogs and all(
        isinstance(catalog, dict)
        and matches(r"https://dl\.google\.com/android/repository/[a-zA-Z0-9_./-]+\.xml", catalog.get("source"))
        and matches(SHA256, catalog.get("sha256")) for catalog in catalogs),
            "Ожидается привязка к официальному каталогу Android SDK")
    checked_at = evidence.get("checkedAt")
    require(matches(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", checked_at),
            "Отсутствует время проверки официального каталога")
    datetime.fromisoformat(checked_at.replace("Z", "+00:00"))
    status = evidence.get("status")
    image = evidence.get("image")
    require((status == "available" and image_matches(37, image))
            or (status == "unavailable" and "image" in evidence and image is None
                and evidence.get("coverage") == "all-compatible-official-images"),
            "Доступность официального образа API 37 не определена")
    return evidence


def expected_summaries(scripts):
    basic = run_path(str(scripts / "verify-android-test-results.py"))
    extended = run_path(str(scripts / "verify-extended-transport-results.py"))
    methods = basic["selected_methods"]()
    classes = Counter(selector.partition("#")[0] for selector in methods)
    classes[basic["CONSENT_CLASS"]] = 1
    return {
        "basic": {"executed": len(methods) + 1, "failed": 0, "skipped": 0,
                  "mainSuite": len(methods), "systemVpnConsent": 1, "classes": dict(classes)},
        "extended": {"executed": len(extended["TESTS"]), "failed": 0, "errors": 0, "skipped": 0,
                     "tests": sorted(extended["TESTS"])},
    }


def verify_matrix(path, scripts):
    matrix = read_object(path)
    require(type(matrix.get("schemaVersion")) is int and matrix["schemaVersion"] == 1,
            "Неизвестная версия контракта матрицы")
    identity = matrix.get("identity")
    validate_identity(identity)
    evidence_digest = matrix.get("api37ImageSha256")
    api37 = read_api37(path.parent, evidence_digest)
    expected_slots = REQUIRED | ({OPTIONAL} if api37["status"] == "available" else set())
    receipts = matrix.get("receipts")
    require(isinstance(receipts, dict), "Отсутствует ведомость квитанций")
    missing = expected_slots - receipts.keys()
    extra = receipts.keys() - expected_slots
    require(not missing and not extra, f"Состав матрицы: отсутствуют {sorted(missing)}, лишние {sorted(extra)}")

    summaries = expected_summaries(scripts)
    verified = {}
    for slot, digest in sorted(receipts.items()):
        api_text, suite = slot.split("-")
        api = int(api_text)
        require(matches(SHA256, digest), f"{slot}: ожидается SHA-256 квитанции")
        receipt = read_object(path.parent / f"{slot}.json", digest)
        require(type(receipt.get("api")) is int and receipt["api"] == api
                and image_matches(api, receipt.get("image"))
                and (api != 37 or receipt["image"] == api37["image"]),
                f"{slot}: неверная идентичность API или образа")
        require(receipt.get("variant") == "debug" and receipt.get("suite") == suite,
                f"{slot}: неверная идентичность варианта или набора")
        received_identity = receipt.get("identity")
        validate_identity(received_identity)
        for key in identity:
            require(received_identity[key] == identity[key], f"{slot}: расходится {key}")
        require(receipt.get("outcome") == "success", f"{slot}: нет успешного итога всего шага")
        require(json.dumps(receipt.get("result"), sort_keys=True) == json.dumps(summaries[suite], sort_keys=True),
                f"{slot}: итог набора расходится со штатной квитанцией")
        verified[slot] = {"sha256": digest, "image": receipt["image"], "executed": summaries[suite]["executed"]}

    return {"schemaVersion": 1, "identity": identity, "receipts": verified,
            "api37Image": {**api37, "sha256": evidence_digest}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("matrix", type=Path, help="доверенная ведомость квитанций и их SHA-256")
    args = parser.parse_args()
    try:
        result = verify_matrix(args.matrix, Path(__file__).resolve().parent)
    except (OSError, ValueError) as error:
        parser.exit(1, f"AVM01: {error}\n")
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
