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
import xml.etree.ElementTree as ET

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
    script = (repo / "scripts/test_runner.py").resolve()
    if not script.is_file():
        raise ValueError("В этой рабочей копии отсутствует общий раннер scripts/test_runner.py.")
    try:
        catalog = json.loads((repo / "scripts/test-checks.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError("Не удалось прочитать реестр проверок scripts/test-checks.json.") from None
    if (not isinstance(catalog, dict) or type(catalog.get("schemaVersion")) is not int
            or catalog["schemaVersion"] != 1 or not isinstance(catalog.get("checks"), list)):
        raise ValueError("Несовместимый формат реестра проверок.")
    checks = [check for check in catalog["checks"] if isinstance(check, dict) and check.get("id") == "CHECK-1B-HOST"]
    if (len(checks) != 1 or checks[0].get("kind") != "unittest"
            or not isinstance(checks[0].get("portableQuickClass"), str)
            or not checks[0]["portableQuickClass"].isidentifier()):
        raise ValueError("В этой ревизии отсутствует регистрация общего host-набора CHECK-1B-HOST для portable.")
    command = [sys.executable, "-I", "-B", "-X", "utf8", str(script), "--portable-host", "host" if full else "quick"]
    return subprocess.run(command, cwd=repo, check=False).returncode


def _git(repo, *args):
    if not repo:
        raise ValueError("Укажите доверенный репозиторий.")
    result = subprocess.run(["git", "-C", str(repo), *args], timeout=30, capture_output=True)
    if result.returncode:
        raise ValueError("Не удалось прочитать локальный объект Git.")
    return result.stdout


def changed(repo, base, head):
    trees = []
    for oid in (base, head):
        if not re.fullmatch(r"[a-fA-F0-9]{40}", oid):
            raise ValueError("Требуется полный SHA коммита или дерева.")
        trees.append(_git(repo, "rev-parse", "--verify", oid + "^{tree}").decode("ascii").strip())
    data = _git(repo, "diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                "--name-only", "-z", *trees, "--")
    return trees, [p.decode("utf-8") for p in data.split(b"\0") if p]


def plan(paths):
    """Результат только расширяет подбор проверок. Матрица TESTING сохраняет приоритет."""
    layers = {f"L{i}": set() for i in range(5)}
    if not paths:
        return layers
    layers["L0"].add("diff-check и сверка зависимостей")
    layers["L4"].add("матрица TESTING для PR и push")
    for path in paths:
        if path == "docs/ANDROID_PHYSICAL_TESTING_RU.md":
            layers["L2"].add("состав debug-поставки")
        elif path.endswith(".md") or path.startswith("docs/") or path == "LICENSE":
            layers["L0"].add("ссылки и соответствие документации")
            continue
        elif path.startswith("tools/android-ci-portable/"):
            layers["L1"].add("tools/android-ci-portable/selftest.py")
            continue
        elif path.startswith("scripts/tests/"):
            layers["L1"].add("scripts/tests")
            continue
        elif path.startswith(".github/"):
            layers["L1"].add("portable quick и host")
        module = path.split("/", 1)[0]
        if module not in {"app", "designsystem", "vpn", "engine"}:
            layers["L1"].add("проверить полный охват по матрице")
        else:
            layers["L1"].add(":engine:test" if module == "engine" else f":{module}:testDebugUnitTest")
        layers["L0"].add("scripts/tests/test_architecture_contract.py")
        layers["L1"].add("testDebugUnitTest :engine:test")
        layers["L2"].update(("lint и сборка APK", "AndroidTest XML и проверка DEX"))
        if path.endswith((".c", ".h", ".cpp", ".mk")) or "CMakeLists" in path:
            layers["L2"].add("NDK для целевых ABI")
        layers["L3"].add("проверить применимые сценарии AVD")
        if "Export" in path or "Saf" in path or "Diagnostic" in path:
            layers["L3"].add("проверить экспорт и SAF")
    return layers


def verify_manifest(source, packaged, gradle):
    """Сверка declared instrumentation и основной регистрации, которую добавляет AGP."""
    def setting(key):
        values = re.findall(r'(?m)^\s*' + key + r'\s*=\s*"([^"]+)"\s*$', gradle)
        if len(values) != 1:
            raise ValueError("Неоднозначная настройка Android Gradle.")
        return values[0]

    def read(data):
        try:
            root = ET.fromstring(data)
        except ET.ParseError:
            raise ValueError("Повреждён AndroidTest XML.") from None
        if root.tag != "manifest":
            raise ValueError("Ожидался manifest.")
        ns = "{http://schemas.android.com/apk/res/android}"
        registrations = {}
        for element in root.findall("instrumentation"):
            name, target = (element.get(ns + key) for key in ("name", "targetPackage"))
            if not name or not target or name in registrations:
                raise ValueError("Неполная или повторная регистрация.")
            registrations[name] = target
        return root.get("package"), registrations

    app, runner = setting("applicationId"), setting("testInstrumentationRunner")
    _, expected = read(source)
    if expected.setdefault(runner, app) != app:
        raise ValueError("Целевой пакет основного runner расходится с Gradle.")
    package, actual = read(packaged)
    if package != app + ".test" or actual != expected:
        raise ValueError("Регистрации итогового AndroidTest XML расходятся с исходниками.")
    return len(actual)


def check_output(repo, head, output):
    if not re.fullmatch(r"[a-fA-F0-9]{40}", head):
        raise ValueError("Требуется полный SHA.")
    tree = _git(repo, "rev-parse", "--verify", head + "^{tree}").decode("ascii").strip()
    source = _git(repo, "show", tree + ":app/src/androidTest/AndroidManifest.xml")
    gradle = _git(repo, "show", tree + ":app/build.gradle.kts").decode("utf-8")
    return tree, verify_manifest(source, Path(output).read_bytes(), gradle)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("plan", "manifest"):
        p = sub.add_parser(action)
        p.add_argument("--repo")
        p.add_argument("--head", required=True)
        p.add_argument("--base" if action == "plan" else "--xml", required=True)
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
    if args.action == "plan":
        trees, paths = changed(bind(args.repo, "ADPI_REPO"), args.base, args.head)
        print(json.dumps({"trees": trees, "count": len(paths), "suggested": {
            k: sorted(v) for k, v in plan(paths).items()}}, ensure_ascii=False))
        return 0
    if args.action == "manifest":
        tree, count = check_output(bind(args.repo, "ADPI_REPO"), args.head, args.xml)
        print("AndroidTest XML", tree, "PASS", count)
        return 0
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
