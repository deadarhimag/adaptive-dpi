"""Перенос готового закрытого контейнера. Не создаёт шифрование, не читает содержимое архива."""
import argparse
import hashlib
from pathlib import Path
import os
import re
import stat
import sys


def regular(file):
    mode = file.lstat()
    if not stat.S_ISREG(mode.st_mode) or getattr(mode, "st_file_attributes", 0) & 0x400:
        raise ValueError("Нужен обычный файл без ссылки.")


def sha(file):
    regular(file)
    with file.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def transfer(source, dest):
    regular(source)
    if dest.exists() or dest.is_symlink() or source.resolve() == dest.resolve():
        raise FileExistsError("Место назначения занято.")
    mark = source.stat()
    if not mark.st_size:
        raise ValueError("Пустой вход.")
    checksum = hashlib.sha256()
    with source.open("rb") as src, dest.open("xb") as dst:
        while block := src.read(1024 * 1024):
            checksum.update(block)
            dst.write(block)
        dst.flush()
        os.fsync(dst.fileno())
    # На ошибке неполная копия остаётся для проверки владельцем.
    if (source.stat().st_mtime_ns != mark.st_mtime_ns or dest.stat().st_size != mark.st_size
            or source.stat().st_size != mark.st_size or sha(dest) != checksum.hexdigest()):
        raise ValueError("Копия не подтверждена.")
    return checksum.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    copy = sub.add_parser("copy")
    copy.add_argument("source", type=Path)
    copy.add_argument("destination", type=Path)
    verify = sub.add_parser("verify")
    verify.add_argument("file", type=Path)
    verify.add_argument("digest")
    args = parser.parse_args()
    if args.action == "copy":
        print(transfer(args.source, args.destination))
    else:
        if not re.fullmatch("[0-9a-fA-F]{64}", args.digest) or sha(args.file) != args.digest.lower():
            raise ValueError("Несовпадение.")
        print("SHA-256 OK")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as exc:
        sys.exit("Копия не подтверждена. Исходник сохранён. " + type(exc).__name__)
