import os
from hashlib import md5
from pathlib import Path
from urllib.parse import urlsplit


def wrapper_installation(home, properties):
    settings = dict(line.split("=", 1) for line in properties.read_text(encoding="utf-8").splitlines()
                    if line and not line.startswith("#"))
    if any(settings[key] != "GRADLE_USER_HOME" for key in ("distributionBase", "zipStoreBase")) or any(
        settings[key] != "wrapper/dists" for key in ("distributionPath", "zipStorePath")
    ):
        raise ValueError("Размещение Gradle Wrapper не соответствует сохраняемому кэшу")
    url = settings["distributionUrl"].replace(r"\:", ":")
    archive = Path(urlsplit(url).path).name
    # Gradle Wrapper PathAssembler использует MD5 URL в base36 для имени каталога.
    number = int.from_bytes(md5(url.encode("ascii"), usedforsecurity=False).digest(), "big")
    digits = ""
    while number:
        number, digit = divmod(number, 36)
        digits = "0123456789abcdefghijklmnopqrstuvwxyz"[digit] + digits
    return home / "wrapper" / "dists" / Path(archive).stem / (digits or "0"), archive


def verify(home, properties):
    installation, archive = wrapper_installation(home, properties)
    distributions = [path for path in installation.iterdir() if path.is_dir()] if installation.is_dir() else []
    if (not (installation / (archive + ".ok")).is_file() or len(distributions) != 1
            or not (distributions[0] / "bin" / "gradle").is_file()
            or len(list(distributions[0].glob("lib/gradle-launcher-*.jar"))) != 1):
        raise ValueError("В кэше нет установленного дистрибутива Gradle Wrapper")
    modules = home / "caches" / "modules-2"
    if not (modules / "files-2.1").is_dir() or not any(p.is_dir() for p in modules.glob("metadata-2.*")):
        raise ValueError("В кэше нет артефактов или метаданных модулей Gradle")


if __name__ == "__main__":
    try:
        verify(Path(os.environ["GRADLE_USER_HOME"]), Path("gradle/wrapper/gradle-wrapper.properties"))
    except (OSError, KeyError, ValueError) as error:
        raise SystemExit(f"Кэш Gradle непригоден: {error}") from None
    print("Структура кэша Gradle подтверждена. Полноту проверяют штатные задачи.")
