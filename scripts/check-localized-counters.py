"""Проверка подписей счётчиков по ресурсам и аргументам Compose в указанной ревизии."""

import argparse
from pathlib import Path
import re
import subprocess
import sys
import xml.etree.ElementTree as ET


REPO = Path(__file__).resolve().parents[1]
APP = "app/src/main"
COUNTER_KEY = "vpn_transport_counters"
DROPS_KEY = "vpn_journal_drops"
COUNTER_LABELS = {
    # Имя каталога, подпись пакетов, единица и порядок направлений в подписи байтов.
    "EN": ("values", "TUN packets sent/received", "Bytes", "sent/received on the direct path"),
    "RU": ("values-ru", "Пакеты TUN (отправлено/получено)", "Байты", "прямого тракта (отправлено/получено)"),
    "ES": ("values-es", "Paquetes de TUN enviados/recibidos", "Bytes", "enviados/recibidos por la ruta directa"),
    "DE": ("values-de", "TUN-Pakete gesendet/empfangen", "Byte", "auf dem direkten Pfad gesendet/empfangen"),
}
COUNTER_VALUES = (11, 22, 33, 44, 55, 66)


def git(*args):
    return subprocess.check_output(["git", "-C", str(REPO), *args], encoding="utf-8")


def render(template, numbers):
    return re.sub(r"%([1-9][0-9]*)\$d", lambda match: str(numbers[int(match[1]) - 1]), template)


def words(label):
    return re.findall(r"\w+", label.casefold())


def counter_pair(field):
    match = re.fullmatch(r"(.+?)\s*(\d+\s*/\s*\d+)", field)
    if not match:
        return field, ""
    return match[1].rstrip(": "), match[2]


def transport_issues(locale, template):
    _, packets, unit, byte_direction = COUNTER_LABELS[locale]
    if sorted(re.findall(r"%(\d+)\$d", template)) != list("123456"):
        return [f"{locale} {COUNTER_KEY}: ожидались шесть разных целочисленных аргументов"]

    fields = [field.strip() for field in render(template, COUNTER_VALUES).rstrip(".").split(".")]
    if len(fields) != 4:
        return [f"{locale} {COUNTER_KEY}: ожидались четыре поля счётчиков"]

    issues = []
    packet_label, packet_count = counter_pair(fields[0])
    byte_label, byte_count = counter_pair(fields[1])
    if words(packet_label) != words(packets):
        issues.append(f"{locale} пакеты: потеря или перестановка направлений в «{packet_label}»")
    if words(byte_label)[:1] != words(unit):
        issues.append(f"{locale} байты: ожидалась единица «{unit}», получено «{byte_label}»")
    elif words(byte_label) != words(f"{unit} {byte_direction}"):
        issues.append(f"{locale} байты: потеря или перестановка направлений в «{byte_label}»")

    for label, count, pair in (
        ("пакеты", packet_count, COUNTER_VALUES[:2]),
        ("байты", byte_count, COUNTER_VALUES[2:4]),
    ):
        expected = "/".join(map(str, pair))
        if re.sub(r"\s+", "", count) != expected:
            issues.append(f"{locale} {label}: ожидался порядок отправлено/получено {expected}, получено «{count.strip()}»")
    return issues


def german_drop_issues(template):
    if sorted(re.findall(r"%(\d+)\$d", template)) != ["1", "2"]:
        return [f"DE {DROPS_KEY}: ожидались два разных целочисленных аргумента"]

    issues = []
    for ordinary, critical, kind in (
        (1, 23, "обычных"),
        (23, 1, "критических"),
    ):
        rendered = render(template, (ordinary, critical))
        ordinary_count = rf"\bverworfene reguläre ereignisse[\s:–—-]+{ordinary}\b"
        critical_count = rf"\bverworfene kritische ereignisse[\s:–—-]+{critical}\b"
        if not re.search(ordinary_count, rendered, re.IGNORECASE) or not re.search(critical_count, rendered, re.IGNORECASE):
            issues.append(f"DE потери {kind} событий = 1: «{rendered}»")
    return issues


def verify(revision):
    def read(path):
        return git("show", f"{revision}:{path}")

    transport_ui = read(f"{APP}/kotlin/org/adaptivedpi/android/ui/AdaptiveDpiApp.kt")
    journal_ui = read(f"{APP}/kotlin/org/adaptivedpi/android/ui/VpnEventJournalUi.kt")
    issues = []
    for source, key, arguments in (
        (transport_ui, COUNTER_KEY, (
            "transport.tunSentPackets", "transport.tunReceivedPackets",
            "transport.sentBytes", "transport.receivedBytes", "transport.connections", "transport.errors",
        )),
        (journal_ui, DROPS_KEY, ("history.droppedInformational", "history.droppedCritical")),
    ):
        call = re.search(rf"\bstringResource\(\s*R\.string\.{key},([^)]*)\)", source)
        actual = tuple(arg.strip() for arg in call[1].split(",") if arg.strip()) if call else ()
        if actual != arguments:
            issues.append(f"Compose {key}: порядок аргументов изменён или вызов ресурса отсутствует")

    for locale, (directory, *_) in COUNTER_LABELS.items():
        resource = ET.fromstring(read(f"{APP}/res/{directory}/strings.xml"))
        templates = {entry.get("name"): entry.text for entry in resource.findall("string")}
        issues.extend(transport_issues(locale, templates.get(COUNTER_KEY) or ""))
        if locale == "DE":
            issues.extend(german_drop_issues(templates.get(DROPS_KEY) or ""))
    return issues


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision", nargs="?", default="HEAD", help="проверяемый коммит Git")
    args = parser.parse_args()
    try:
        revision = git("rev-parse", "--verify", "--end-of-options", f"{args.revision}^{{commit}}").strip()
        tree = git("rev-parse", f"{revision}^{{tree}}").strip()
        issues = verify(revision)
    except (OSError, subprocess.CalledProcessError, ET.ParseError) as error:
        print(f"Не удалось прочитать входы: {error}", file=sys.stderr)
        return 2

    print(f"Коммит {revision}, дерево {tree}")
    for issue in issues:
        print(f"FAIL {issue}")
    if not issues:
        print("PASS RU/EN/ES/DE: направления, байты и порядок пар. DE: оба вида потерь при значении 1.")
    return int(bool(issues))


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="backslashreplace")
    sys.exit(main())
