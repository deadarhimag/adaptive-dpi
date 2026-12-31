"""Перенос Android CI. Только стандартная библиотека Python 3.11+."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tomllib

HERE = Path(__file__).resolve().parent
LOCK = json.loads((HERE / "baseline.json").read_text(encoding="utf-8"))
PROFILES = {"dev": ["build"], "host": ["emulator"], "both": ["build", "emulator"]}
BIN = ".exe" if os.name == "nt" else ""
MANAGER = "sdkmanager.bat" if os.name == "nt" else "sdkmanager"


def write_new(path, data):
    with Path(path).open("x", encoding="utf-8", newline="\n") as out:
        json.dump(data, out, indent=2, ensure_ascii=False, sort_keys=True)
        out.write("\n")


def bind(default, *names):
    value = default or next((os.environ[x] for x in names if os.environ.get(x)), None)
    return Path(value).expanduser().resolve() if value else None


def packages(profile):
    return [key for group in PROFILES[profile] for key in LOCK["sdk"][group]]


def field(file, key):
    if not file or not file.is_file():
        return ""
    text = file.read_text(encoding="utf-8", errors="replace")
    found = re.search(r'(?m)^' + re.escape(key) + r'[ \t]*=[ \t]*"?([0-9A-Za-z._+-]+)"?[ \t]*$', text)
    return found[1] if found else ""


def java_version(jdk):
    if jdk and all((jdk / "bin" / (x + BIN)).is_file() for x in ("java", "javac")):
        return field(jdk / "release", "JAVA_VERSION")
    return ""


def manager_dir(sdk):
    return sdk / "cmdline-tools" / "latest" / "bin"


def environment(jdk, sdk):
    env = os.environ.copy()
    env.update(JAVA_HOME=str(jdk), ANDROID_HOME=str(sdk), ANDROID_SDK_ROOT=str(sdk))
    env["PATH"] = str(jdk / "bin") + os.pathsep + env.get("PATH", "")
    return env


def sdk_plan(profile):
    return ["sdkmanager", *packages(profile)]


def revision(repo):
    if not (repo / ".git").exists() or not shutil.which("git"):
        return ""
    p = subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "HEAD"],
                       capture_output=True, timeout=15, check=False)
    val = p.stdout.decode("ascii", "ignore").strip()
    return val if p.returncode == 0 and re.fullmatch("[0-9a-f]{40}", val) else ""


def install(args, jdk, sdk):
    print("План SDK:", " ".join(sdk_plan(args.profile)))
    if not args.apply:
        print("Показан план. Установка отключена.")
        return 0
    if not args.sdk or not sdk or not args.jdk or java_version(jdk).split(".")[0] != "17":
        raise ValueError("Для установки явно укажите --sdk и --jdk с JDK 17.")
    tool = manager_dir(sdk) / MANAGER
    if not tool.is_file():
        raise ValueError("Установите Android Command-line Tools в cmdline-tools/latest.")
    if os.name == "nt" and re.search(r'[&|<>^%!()\r\n"]', str(sdk) + str(jdk)):
        raise ValueError("Для sdkmanager.bat нужен простой путь без метасимволов cmd.")
    # Лицензии обрабатывает сам sdkmanager. Удалений пакетов нет.
    result = subprocess.run([str(tool), "--sdk_root=" + str(sdk), *packages(args.profile)],
                            env=environment(jdk, sdk), check=False)
    if result.returncode:
        return result.returncode
    return doctor(args, jdk, sdk)


def compare(old, new):
    return sorted(k for k in old.keys() | new.keys() if old.get(k) != new.get(k))


def doctor(args, jdk, sdk):
    failures, warnings, facts = [], [], {}
    def check(key, value, expected=None, required=True):
        facts[key] = value
        ok = bool(value) and (expected is None or value == expected)
        if not ok:
            (failures if required else warnings).append(key)
        message = "OK" if ok else ("FAIL" if required else "INFO")
        print(message, key, value or "отсутствует", "" if ok or expected is None else "ожидается " + str(expected))

    check("profile", args.profile)
    check("system", platform.system())
    check("arch", platform.machine())
    check("python", platform.python_version())
    java = java_version(jdk)
    check("jdk", java)
    check("jdk.major", java.split(".")[0], str(LOCK["jdk"]))
    check("sdkmanager", bool(sdk and (manager_dir(sdk) / MANAGER).is_file()))
    for pkg in ["cmdline-tools;latest", *packages(args.profile)]:
        base = sdk.joinpath(*pkg.split(";")) if sdk else None
        version = field(base / "source.properties", "Pkg.Revision") if base else ""
        check("sdk." + pkg, version, pkg.split(";")[1] if pkg.startswith(("ndk;", "build-tools;")) else None)
        probe = {"platforms": "android.jar", "ndk": "build/cmake/android.toolchain.cmake",
                 "build-tools": "aapt2" + BIN, "emulator": "emulator" + BIN,
                 "platform-tools": "adb" + BIN, "system-images": "system.img"}.get(pkg.split(";")[0])
        if probe:
            check("file." + pkg, bool(base and (base / probe).is_file()))
    if args.profile != "host":
        check("git", bool(shutil.which("git")))
        repo = bind(args.repo, "ADPI_REPO")
        if not repo:
            check("repo", False)
        else:
            check("head", revision(repo), LOCK["ref"], False)
            check("gradlew", (repo / ("gradlew.bat" if os.name == "nt" else "gradlew")).is_file())
            check("wrapper.jar", (repo / "gradle/wrapper/gradle-wrapper.jar").is_file())
            version_file = repo / "gradle/libs.versions.toml"
            versions = tomllib.loads(version_file.read_text(encoding="utf-8"))["versions"] if version_file.is_file() else {}
            for key, value in LOCK["versions"].items():
                check("lib." + key, versions.get(key), value, key in ("agp", "android-compile", "kotlin"))
            wrapper = repo / "gradle/wrapper/gradle-wrapper.properties"
            body = wrapper.read_text(encoding="utf-8") if wrapper.is_file() else ""
            check("gradle.url", LOCK["distribution"] in body.replace("\\:", ":").splitlines())
            check("gradle.sha256", field(wrapper, "distributionSha256Sum"), LOCK["gradle_sha256"])
            for rel, expected in LOCK["sources"].items():
                f = repo / rel
                value = hashlib.sha256(f.read_bytes().replace(b"\r\n", b"\n")).hexdigest() if f.is_file() else ""
                check("source/" + rel, value, expected, False)
                if not value:
                    failures.append(rel)
    if args.compare:
        baseline = json.loads(Path(args.compare).read_text(encoding="utf-8"))
        if (baseline.get("format") != 1 or baseline.get("errors") != []
                or baseline["facts"].get("profile") != args.profile):
            raise ValueError("Для сравнения нужна успешная квитанция doctor.")
        drift = compare(baseline["facts"], facts)
        for key in drift:
            print("ИЗМЕНЕНО", key)
        if drift:
            warnings.append("сравнение")
    if args.out:
        write_new(args.out, {"format": 1, "facts": facts, "errors": failures, "warnings": warnings})
    print("Ошибок:", len(failures), "отклонений:", len(warnings))
    return 1 if failures else (2 if warnings and args.strict else 0)


def quick(repo, full=False):
    if not repo:
        raise ValueError("Укажите --repo или ADPI_REPO.")
    script = repo / ".github/scripts/test-vpn-process-recovery-host.py"
    if not script.is_file():
        raise ValueError("Отсутствует штатный сценарий проверки.")
    if full and (not sys.platform.startswith("linux") or not shutil.which("bash")):
        raise ValueError("Полный host-набор запускается в Linux с Bash.")
    # Только в доверенной рабочей копии. Вывод дочернего процесса не попадает в сводку.
    cmd = [sys.executable, "-I", "-B", "-X", "utf8", str(script)]
    if not full:
        cmd.append("ResultValidatorTest")
    proc = subprocess.run(cmd, cwd=repo, capture_output=True, timeout=300 if full else 60)
    match = re.search(rb"Ran (\d+) tests? in ", proc.stderr)
    count = int(match[1]) if match else 0
    ok = (proc.returncode == 0 and count >= (17 if full else 4)
          and re.search(rb"(?m)^OK\r?$", proc.stderr) is not None)
    print("host" if full else "ResultValidatorTest", "PASS" if ok else "FAIL", count)
    return 0 if ok else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ("doctor", "setup", "quick", "host"):
        p = sub.add_parser(name)
        p.add_argument("--repo")
        if name in ("doctor", "setup"):
            p.add_argument("--profile", choices=PROFILES, required=True)
            p.add_argument("--sdk")
            p.add_argument("--jdk")
            p.add_argument("--out")
            p.add_argument("--compare")
            p.add_argument("--strict", action="store_true")
        if name == "setup":
            p.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.action in ("quick", "host"):
        return quick(bind(args.repo, "ADPI_REPO"), args.action == "host")
    jdk = bind(args.jdk, "ADPI_JDK", "JAVA_HOME")
    sdk = bind(args.sdk, "ANDROID_HOME", "ANDROID_SDK_ROOT")
    return (doctor if args.action == "doctor" else install)(args, jdk, sdk)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
        print("Ошибка проверки:", exc, file=sys.stderr)
        sys.exit(1)
