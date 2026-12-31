"""Проверка направления общей стрелки перехода из строки списка."""

import argparse
from pathlib import Path
import subprocess
from xml.etree import ElementTree


REPO = Path(__file__).resolve().parents[1]
CHEVRON = "designsystem/src/main/res/drawable/ic_chevron_right.xml"
ANDROID = "{http://schemas.android.com/apk/res/android}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision", nargs="?", default="HEAD")
    args = parser.parse_args()
    revision = subprocess.check_output(
        ["git", "-C", str(REPO), "rev-parse", "--verify", "--end-of-options", f"{args.revision}^{{commit}}"],
        text=True,
    ).strip()
    source = subprocess.check_output(["git", "-C", str(REPO), "show", f"{revision}:{CHEVRON}"])
    vector = ElementTree.fromstring(source)
    if vector.tag != "vector" or vector.get(ANDROID + "autoMirrored") != "true":
        print(f"FAIL {revision}: navigation chevron must mirror in RTL")
        return 1
    print(f"PASS {revision}: navigation chevron mirrors in RTL")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
