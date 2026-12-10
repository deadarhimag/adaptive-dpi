#!/usr/bin/env python3
"""Один разрешённый C-1 на уже установленной паре; анализ протокола доступен без устройства."""
import argparse
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from ipaddress import IPv4Address
import json
from pathlib import Path
import re
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from uuid import UUID

ROOT = Path(__file__).resolve().parents[2]
APP = "org.adaptivedpi.android"
TEST = APP + ".test"
SUITE = APP + ".TunTransportInstrumentedTest"
METHOD = "tcpUdpAndDnsTraverseTunAcrossTwoSessions"
RUNNER = TEST + "/androidx.test.runner.AndroidJUnitRunner"
APP_SHA = "84eb1e3749f0cb393a319ab23c0d6423213f8730e7c994e790ad4e1af8f49262"
TEST_SHA = "98ae2de0ab8536e3b2cb53c791f3804b801a4184a7fd25570131376f46413e4f"
CERT = "22f9a4ed6b1bfea5cbededc52d89e3a5597bd166370862ec773a4afaa7d61140"
TEST_TREE = "c817d829cdcb1ac8d384d6b26fbfd133d92a7324"
PIN = {"app": APP_SHA, "androidTest": TEST_SHA, "signer": CERT, "testTree": TEST_TREE,
       "method": f"{SUITE}#{METHOD}"}

PORTS = ((socket.SOCK_STREAM, 39052), (socket.SOCK_DGRAM, 39052), (socket.SOCK_DGRAM, 39053))
PROGRESS = [f"session{index}={value}" for index in (1, 2)
            for value in ("TCP:5/5", "UDP:5/5", "DNS/UDP:30/46", "closed")]
DEADLINE = 360  # существующая граница физического раннера, включая штатное согласие VPN


def validator():
    spec = spec_from_file_location("transport_result", ROOT / ".github/scripts/verify-extended-transport-results.py")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def read(path):
    return decode(path.read_bytes())


def decode(raw):
    def object_fields(pairs):
        fields = dict(pairs)
        require(len(fields) == len(pairs), "Повтор поля паспорта или квитанции")
        return fields

    return json.loads(raw, object_pairs_hook=object_fields)


def save(path, data):
    with path.open("x", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
        file.write("\n")


def local_lan(address):
    # IPv4 RFC 1918; loopback, link-local и документационные сети сюда не входят.
    first, second, _, _ = address.packed
    return first == 10 or (first == 172 and 16 <= second <= 31) or (first, second) == (192, 168)


def authorization(value):
    required = {"schema": 1, "profile": "C-1", "identity": PIN, "independentReview": True,
                "physicalRunAuthorized": True, "isolatedLanConfirmed": True}
    require(isinstance(value, dict) and type(value.get("schema")) is int and all(value.get(key) == item for key, item in required.items()) and
            all(value[key] is True for key in ("independentReview", "physicalRunAuthorized", "isolatedLanConfirmed")) and type(value.get("consentDialogAuthorized")) is bool,
            "Отсутствует точное разрешение C-1 для проверенной пары и изолированной LAN")
    run_id = value.get("runId", "")
    require(isinstance(run_id, str) and re.fullmatch(r"[a-f0-9]{32}", run_id) and UUID(run_id).version == 4,
            "Нужен новый UUIDv4 без дефисов")
    require(isinstance(value.get("adbSerial"), str) and re.fullmatch(r"[A-Za-z0-9._:\[\]%-]+", value["adbSerial"]),
            "Неверная идентичность ADB")
    require(type(value.get("transportId")) is int and value["transportId"] > 0 and
            type(value.get("user")) is int and value["user"] >= 0, "Неверный транспорт ADB или пользователь")
    addresses = []
    for key in ("fixtureAddress", "deviceAddress"):
        address = IPv4Address(value.get(key, ""))
        require(value[key] == str(address) and local_lan(address),
                "Адрес вне разрешённого локального профиля")
        addresses.append(address)
    require(addresses[0] != addresses[1], "Стенд и Android должны быть различимы")
    return value


def transport_row(text, serial, transport):
    rows = [line.split() for line in text.splitlines() if line.split()[:1] == [serial]]
    require(len(rows) == 1 and rows[0][1:2] == ["device"] and
            [field for field in rows[0] if field.startswith("transport_id:")] == [f"transport_id:{transport}"],
            "Точный ADB-транспорт отсутствует или изменился")


def direct_route(text, fixture, peer):
    fields = text.split()
    if not fields or fields[0] != fixture or "via" in fields:
        return False
    devices = [value for name, value in zip(fields, fields[1:]) if name == "dev"]
    return (len(devices) == 1 and re.fullmatch(r"wlan\d+", devices[0]) is not None and
            [value for name, value in zip(fields, fields[1:]) if name == "src"] == [peer])


def active_vpn(text):
    section = re.search(r"(?ms)^Current Networks:[ \t]*\r?\n(.+?)^Status for known UIDs:[ \t]*$", text)
    require(section is not None, "Нет подтверждённого раздела активных сетей")
    agents = [line for line in section[1].splitlines() if line.lstrip().startswith("NetworkAgentInfo{")]
    transports = [re.search(r"\bTransports:\s+([A-Z0-9_&|]+)(?=\s|\])", line) for line in agents]
    require(transports and all(transports), "Активные типы сети не подтверждены")
    return any("VPN" in re.split(r"[&|]", match[1]) for match in transports)


def active_instrumentation(text):
    section = re.search(r"(?ms)^ACTIVITY MANAGER RUNNING PROCESSES \(dumpsys activity processes\)[ \t]*\r?\n"
                        r"(.*?)^[ \t]*UID states:", text)
    require(section is not None and not re.search(r"(?mi)(?:DUMP TIMEOUT|^\s*(?:permission denial|unknown command))", text),
            "Нет полной квитанции активности instrumentation")
    return bool(re.search(r"(?mi)^\s*Active instrumentation:", section[1]))


def vpn_owner(report, user, network_active, users):
    # vpn_management печатает подготовленный пакет и отдельный тип активного VPN для каждого пользователя.
    rows = re.findall(r"(?m)^[ \t]*(\d+):[ \t]*([^\r\n]+)\r?\n"
                      r"[ \t]*Active package name:[ \t]*([^\r\n]+)\r?\n"
                      r"[ \t]*Active vpn type:[ \t]*(-1|[1-6])[ \t]*$", report)
    active_packages = re.findall(r"(?m)^[ \t]*Active package name:", report)
    require(len(active_packages) == len(rows) == len({row[0] for row in rows}) and
            all(row[0] in users for row in rows), "Чтение VPN разных профилей неполно")
    current = [row for row in rows if row[0] == user]
    require(len(current) == 1 and all(row[3] == "-1" for row in rows if row[0] != user),
            "VPN относится к другому профилю или владелец не подтверждён")
    _, prepared, owner, raw_type = current[0]
    vpn_type = int(raw_type)
    owner = owner.strip()
    require(prepared.strip() == owner and (vpn_type != -1) == network_active and
            re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)*|\[Legacy VPN\]", owner),
            "Системная сеть и владелец VPN не согласуются")
    return owner, vpn_type


def analyze(text, process_exit):
    markers = re.findall(r"(?m)^INSTRUMENTATION_STATUS: transportProgress=([^\r\n]+)$", text)
    phases = re.findall(r"(?m)^INSTRUMENTATION_STATUS: transportPhase=([^\r\n]+)$", text)
    try:
        completed, elapsed = validator().read_protocol(text, suite=SUITE, tests={METHOD}, allow_transport_progress=True)
    except ValueError:
        verdict, status, elapsed = "INCOMPLETE", None, None
    else:
        status = completed[METHOD]
        verdict = "PASS" if process_exit == 0 and status == 0 and markers == PROGRESS else (
            "FAIL" if type(process_exit) is int and status in (-1, -2) else "INCOMPLETE")
    return {"scenario": verdict, "methodStatus": status, "adbExit": process_exit, "elapsed": elapsed,
            "orderedProgress": markers == PROGRESS, "progressCount": len(markers), "phaseCount": len(phases)}


class Device:
    def __init__(self, adb, scope, archive, scope_sha):
        self.adb = adb
        self.scope = scope
        self.archive = archive
        self.scope_sha = scope_sha
        self.user = str(scope["user"])
        self.transport = str(scope["transportId"])

    def invoke(self, *args):
        result = subprocess.run([self.adb, *args], capture_output=True, timeout=16)
        require(result.returncode == 0, "ADB не подтвердил операцию чтения")
        return result.stdout.decode("utf-8", errors="strict").replace("\r\n", "\n").strip()

    def shell(self, *args):
        return self.invoke("-t", self.transport, "shell", *args)

    def verify_target(self):
        transport_row(self.invoke("devices", "-l"), self.scope["adbSerial"], self.transport)
        require(self.shell("am", "get-current-user") == self.user, "Активный пользователь изменился")
        profile = tuple(self.shell("getprop", prop) for prop in
                        ("ro.product.model", "ro.build.version.sdk", "ro.product.cpu.abi"))
        require(profile == ("Pixel 7", "37", "arm64-v8a"), "Устройство вне проверяемого профиля")

    def apk_sha(self, package, version):
        entries = self.shell("pm", "list", "packages", "--show-versioncode", "--user", self.user, package)
        versions = re.findall(rf"(?m)^package:{re.escape(package)} versionCode:(\d+)$", entries)
        require(versions == [version], "Версия установленного APK не совпала")
        path = self.shell("pm", "path", "--user", self.user, package)
        require(re.fullmatch(r"package:/[A-Za-z0-9._=/+~-]+/base\.apk", path), "Нужен один проверяемый base.apk")
        with TemporaryDirectory(dir=self.archive) as folder:
            apk = Path(folder) / "base.apk"
            self.invoke("-t", self.transport, "pull", path.removeprefix("package:"), apk)
            return sha256(apk.read_bytes()).hexdigest()

    def installed_only_in_profile(self):
        users = re.findall(r"UserInfo\{(\d+):", self.shell("pm", "list", "users"))
        require(self.user in users and len(users) == len(set(users)), "Список пользователей не подтверждён")
        for package in (APP, TEST):
            results = re.findall(r"(?m)^\s*User (\d+):[^\r\n]*\binstalled=(true|false)\b",
                                 self.shell("dumpsys", "package", package))
            require(sorted(user for user, _ in results) == sorted(users) and
                    [user for user, installed in results if installed == "true"] == [self.user],
                    "Установленный пакет выходит за согласованный профиль")
        return users

    def snapshot(self):
        self.verify_target()
        identity = [self.apk_sha(APP, "115"), self.apk_sha(TEST, "0")]
        require(identity == [APP_SHA, TEST_SHA], "Установленные APK отличаются от подписанных оригиналов")
        users = self.installed_only_in_profile()
        active = active_vpn(self.shell("dumpsys", "connectivity"))
        owner, vpn_type = vpn_owner(self.shell("dumpsys", "vpn_management"), self.user, active, users)
        fixture, peer = self.scope["fixtureAddress"], self.scope["deviceAddress"]
        require(self.shell("settings", "--user", self.user, "get", "secure", "always_on_vpn_app") in ("", "null") and
                self.shell("settings", "--user", self.user, "get", "secure", "always_on_vpn_lockdown") in ("null", "0"),
                "Активная политика always-on или lockdown препятствует допуску")
        permission = self.shell("cmd", "appops", "get", "--user", self.user, APP, "ACTIVATE_VPN")
        require(permission == "No operations." or re.search(r"(?m)^\s*ACTIVATE_VPN:", permission),
                "Состояние согласия VPN не прочитано")
        return {"sameTargetAndUser": True, "appSha256": identity[0], "androidTestSha256": identity[1],
                "stockConsent": bool(re.search(r"(?m)^\s*ACTIVATE_VPN:\s+allow\b", permission)),
                "owner": owner, "vpnActive": active, "vpnType": vpn_type, "alwaysOn": False, "lockdown": False,
                "directRoute": direct_route(self.shell("ip", "-4", "route", "get", fixture), fixture, peer),
                "instrumentationActive": active_instrumentation(self.shell("dumpsys", "activity", "-a", "processes"))}

    def instrument_args(self):
        wait_for_consent = "true" if self.scope["consentDialogAuthorized"] else "false"
        return [self.adb, "-t", self.transport, "shell", "am", "instrument", "-w", "-r", "--user", self.user,
                "-e", "class", PIN["method"], "-e", "transportTarget", self.scope["fixtureAddress"],
                "-e", "requireTransportFixture", "true", "-e", "waitForVpnConsent", wait_for_consent, RUNNER]


def fixture_ready(fixture, output):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline and fixture.poll() is None:
        if output.read_bytes().splitlines() == [b"ready"]:
            return
        time.sleep(0.1)
    raise ValueError("Штатная синтетическая фикстура не подтвердила готовность")


def ports_released(address):
    for kind, port in PORTS:
        with socket.socket(socket.AF_INET, kind) as listener:
            try:
                if sys.platform == "win32":
                    listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                elif kind == socket.SOCK_STREAM:
                    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                listener.bind((address, port))
                if kind == socket.SOCK_STREAM:
                    listener.listen(1)
            except OSError:
                return False
    return True


def verify_before(baseline, before, *, consent_dialog=False):
    require(baseline["owner"] == before["owner"] and not before["vpnActive"] and before["directRoute"] and
            not before["instrumentationActive"], "Исходный VPN, инструментирование или прямая LAN не готовы")
    require(before["stockConsent"] or consent_dialog, "Согласие VPN отсутствует, отдельное подтверждение не разрешено")


def verify_after(snapshot):
    return not snapshot["vpnActive"] and snapshot["directRoute"] and not snapshot["instrumentationActive"]


def run_trial(device):
    path = device.archive
    baseline = read(path / "baseline.private.json")
    require(baseline["authorizationSha256"] == device.scope_sha, "Паспорт изменился после baseline")
    require(not (path / "attempt.json").exists(), "Одноразовый опыт уже зарезервирован")
    before = device.snapshot()
    verify_before(baseline, before, consent_dialog=device.scope["consentDialogAuthorized"])
    save(path / "before.private.json", before)
    save(path / "attempt.json", {"runId": device.scope["runId"], "identity": PIN, "maxInstrumentationStarts": 1})
    address = device.scope["fixtureAddress"]
    output = path / "fixture.log"
    verdict = {"scenario": "NOT_STARTED", "adbExit": None}
    fixture_ended = False
    reason = None
    stage = "fixture-start"
    try:
        with output.open("xb") as fixture_log, (path / "fixture.stderr").open("xb") as err:
            with subprocess.Popen([sys.executable, "-B", ROOT / "scripts/transport-fixture.py", "--bind", address, "--peer", device.scope["deviceAddress"]],
                                  stdout=fixture_log, stderr=err) as fixture:
                try:
                    stage = "fixture-ready"
                    fixture_ready(fixture, output)
                    stage = "admission"
                    verify_before(baseline, device.snapshot(), consent_dialog=device.scope["consentDialogAuthorized"])
                    device.verify_target()
                    stage = "instrumentation"
                    with (path / "instrumentation.log").open("xb") as raw, (path / "instrumentation.stderr").open("xb") as errors:
                        try:
                            code = subprocess.run(device.instrument_args(), stdout=raw, stderr=errors,
                                                  timeout=DEADLINE).returncode
                        except subprocess.TimeoutExpired:
                            code = "DEADLINE"
                        except KeyboardInterrupt:
                            code = "INTERRUPTED"
                    stage = "protocol"
                    text = (path / "instrumentation.log").read_text(encoding="utf-8", errors="replace")
                    verdict = analyze(text, code)
                    if fixture.poll() is not None:
                        verdict["fixtureExitedDuringTrial"] = True
                        verdict["scenario"] = "INCOMPLETE"
                finally:
                    if fixture.poll() is None:
                        fixture.terminate()
                        try:
                            fixture.wait(5)
                        except subprocess.TimeoutExpired:
                            fixture.kill()
                            fixture.wait()
                    fixture_ended = fixture.poll() is not None
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        reason = type(error).__name__
        if (path / "instrumentation.log").exists():
            verdict["scenario"] = "INCOMPLETE"
    finally:
        try:
            released = fixture_ended and ports_released(address)
        except OSError:
            released = False
        try:
            after = device.snapshot()
            save(path / "after.private.json", after)
            cleanup = verify_after(after)
        except (OSError, ValueError, subprocess.SubprocessError):
            cleanup = False
        save(path / "run.json", {**verdict, "runId": device.scope["runId"], "authorizationSha256": device.scope_sha,
                                 "fixtureProcessEnded": fixture_ended, "fixturePortsReleased": released,
                                 "postStopConfirmed": cleanup, "localErrorClass": reason, "lastStage": stage,
                                 "manualStopRequired": not cleanup, "restoration": "PENDING_OPERATOR"})
    return verdict["scenario"] == "PASS" and released and cleanup


def manual_postcheck_matches(data, run_bytes):
    run = decode(run_bytes)
    return data == {"runId": run["runId"], "authorizationSha256": run["authorizationSha256"],
                    "runSha256": sha256(run_bytes).hexdigest(),
                    "postStopConfirmed": True, "fixturePortsReleased": True} and all(
                        data[field] is True for field in ("postStopConfirmed", "fixturePortsReleased")
                    )


def trial_not_started(run, attempt_exists):
    return run["scenario"] == "NOT_STARTED" if run else not attempt_exists


def no_followup(prior, current):
    return all(prior[field] == current[field] for field in ("owner", "vpnActive", "vpnType", "alwaysOn", "lockdown",
                                                            "appSha256", "androidTestSha256")) and not current["instrumentationActive"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("verify-log", "baseline", "run", "postcheck", "restored"))
    parser.add_argument("--private-scope", type=Path)
    parser.add_argument("--private-results", type=Path)
    parser.add_argument("--adb", type=Path)
    parser.add_argument("--transcript", type=Path)
    parser.add_argument("--exit-code", type=int)
    args = parser.parse_args()
    if args.phase == "verify-log":
        require(args.transcript and args.exit_code is not None, "Нужен протокол и код ADB")
        result = analyze(args.transcript.read_text(encoding="utf-8"), args.exit_code)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result["scenario"] == "PASS" else 1

    require(args.private_scope and args.private_results and args.adb and args.adb.is_file(),
            "Для устройства нужны закрытые паспорт, каталог и абсолютный путь к ADB")
    scope_path = args.private_scope.resolve()
    result_parent = args.private_results.resolve()
    require(args.adb.is_absolute() and result_parent.is_dir() and not result_parent.is_relative_to(ROOT) and
            not scope_path.is_relative_to(ROOT), "Паспорт и результаты должны быть вне исходного дерева")
    raw = scope_path.read_bytes()
    scope = authorization(decode(raw))
    out = result_parent / scope["runId"]
    require(not out.is_symlink(), "Каталог результата не должен быть ссылкой")
    if args.phase == "baseline":
        out.mkdir(mode=0o700)
    require(out.is_dir(), "Сначала нужен baseline текущего опыта")
    device = Device(args.adb, scope, out, sha256(raw).hexdigest())
    if args.phase == "baseline":
        baseline = device.snapshot()
        require(not baseline["instrumentationActive"] and
                (baseline["owner"] == APP if not baseline["vpnActive"] else
                 baseline["owner"] not in (APP, "[Legacy VPN]")),
                "Нельзя подтвердить безопасное восстановление исходного VPN")
        save(out / "baseline.private.json", {**baseline, "authorizationSha256": device.scope_sha})
        print("Baseline сохранён в закрытом каталоге")
        return 0

    baseline = read(out / "baseline.private.json")
    require(baseline["authorizationSha256"] == device.scope_sha, "Паспорт изменился после baseline")
    if args.phase == "run":
        return 0 if run_trial(device) else 1
    run_path = out / "run.json"
    run_bytes = run_path.read_bytes() if run_path.is_file() else None
    run = decode(run_bytes) if run_bytes else {}
    if run:
        require(run.get("runId") == scope["runId"] and run.get("authorizationSha256") == device.scope_sha,
                "Квитанция опыта относится к другому допуску")
    current = device.snapshot()
    if args.phase == "postcheck":
        released = run.get("fixtureProcessEnded") is True and ports_released(scope["fixtureAddress"])
        require(verify_after(current) and released, "Ручной Stop или освобождение ещё не подтверждены")
        save(out / "manual-postcheck.json", {
            "runId": scope["runId"], "authorizationSha256": device.scope_sha, "runSha256": sha256(run_bytes).hexdigest(),
            "postStopConfirmed": True, "fixturePortsReleased": True,
        })
        return 0

    manual = out / "manual-postcheck.json"
    stopped = (run.get("postStopConfirmed") is True and run.get("fixturePortsReleased") is True)
    if not stopped and run and manual.is_file():
        try:
            stopped = manual_postcheck_matches(read(manual), run_bytes)
        except (OSError, ValueError):
            stopped = False
    not_started = trial_not_started(run, (out / "attempt.json").exists())
    consent_same = baseline["stockConsent"] == current["stockConsent"]
    restored = no_followup(baseline, current) and (consent_same or scope["consentDialogAuthorized"])
    save(out / "restoration.json", {"previousVpnMatchedBaseline": restored, "sameInstalledPair": True,
                                     "stockConsentUnchanged": consent_same, "priorStopConfirmed": stopped,
                                     "scenarioNotStarted": not_started})
    return 0 if restored and (stopped or not_started) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(str(error) if type(error) is ValueError else type(error).__name__, file=sys.stderr)
        sys.exit(1)
