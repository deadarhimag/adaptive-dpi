"""Локальная квитанция. Потребитель использует read_published в каталоге одной попытки."""

from contextlib import suppress
import hashlib
import json
import os
from pathlib import Path
import tempfile


def confirmation(path):
    return path.with_name(path.name + ".published")


def publish(path, facts):
    payload = (json.dumps(facts) + "\n").encode("utf-8")
    marker = confirmation(path)
    pending = None
    published = False
    try:
        # Каждый путь принадлежит одному издателю и публикуется один раз за попытку.
        if marker.exists():
            return
        with tempfile.NamedTemporaryFile(mode="wb", dir=path.parent, prefix=f".{path.name}.",
                                         suffix=".partial", delete=False) as stream:
            pending = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(pending, path)
        published = True
        if os.name == "posix":
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    except OSError:
        with suppress(OSError):
            if published:
                path.unlink()
            elif pending is not None:
                pending.unlink()
        return
    if os.name == "posix":
        # Маркер свидетельствует об уже успешном fsync исходного имени.
        # Потеря или неполная запись маркера оставляет исход неизвестным.
        with suppress(OSError), marker.open("xb") as stream:
            stream.write(hashlib.sha256(payload).hexdigest().encode("ascii") + b"\n")


def read_published(path):
    """Вернуть квитанцию с подтверждённой публикацией или None."""
    try:
        marker = confirmation(path).read_bytes()
        payload = path.read_bytes()
        if marker != hashlib.sha256(payload).hexdigest().encode("ascii") + b"\n":
            return None
        facts = json.loads(payload)
    except (OSError, ValueError, RecursionError):
        return None
    return facts if isinstance(facts, dict) else None
