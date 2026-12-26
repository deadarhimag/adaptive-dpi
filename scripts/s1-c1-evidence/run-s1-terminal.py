"""План и проверка одного адресного S1 или C-1. Команды не исполняются."""

import argparse
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import sys
import uuid


COMMIT = "1eae69e82e4a5246ced81f9c3bd4a37011808b6a"
TREE = "a35428ac187dd7db8ed559d367dde2d13e1da3b9"
CI_RUN_ID = 51952834142
CI_ATTEMPT = 1
CHECKER_SHA = "43b92c968364400cd4f89dc17de190aab21868b23c4952861e580305da68b4ef"
FIXTURE_BLOB = "9380962da83e3520bbf2c85ca68e911cc0650654"
HISTORIC_APP = "3469ffdb5e71c99f9e1faa1686c169fdcf985588b42e1d1b72484a06cfdc1dde"
APP = "org.adaptivedpi.android"
TEST = f"{APP}.test"
RUNNER = "androidx.test.runner.AndroidJUnitRunner"
CLASS = f"{APP}.ExtendedTunTransportInstrumentedTest"
METHOD = "blockedSocketCleanupDoesNotHoldVpnRouteOrAdmitAnotherSession"
C1_CLASS = f"{APP}.TunTransportInstrumentedTest"
C1_METHOD = "tcpUdpAndDnsTraverseTunAcrossTwoSessions"
C1_PROGRESS = tuple(f"session{session}={step}" for session in (1, 2)
                    for step in ("TCP:5/5", "UDP:5/5", "DNS/UDP:30/46", "closed"))
FILES = ("instrumentation.log", "android.log", "fixture.log")
BUILD_EVIDENCE = {
    "ciProvenance", "gitTree", "appApksigner", "testApksigner",
    "appManifest", "testManifest", "dex",
}
TERMINAL = {
    "terminal": "true", "cleanupFailed": "false", "pendingMask": "0",
    "socketConfirmed": "true", "nativeReleased": "true", "tunClosed": "true",
    "active": "0", "pending": "0",
}
ANDROID_LINE = re.compile(r"\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d{3}\s+([1-9]\d*)\s+\d+\s+I\s+(\w+): (.*)")
PRIVATE = tuple(ipaddress.ip_network(prefix) for prefix in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


class Rejected(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise Rejected(message)


def fields(item, keys, name):
    require(isinstance(item, dict) and item.keys() == set(keys.split()), f"{name}: неверный набор полей")
    return item


def hex_id(value, size=64):
    return isinstance(value, str) and re.fullmatch(rf"[a-f0-9]{{{size}}}", value) is not None


def number(value, minimum=1):
    return type(value) is int and value >= minimum


def label(value):
    return isinstance(value, str) and 0 < len(value.strip()) <= 160 and value == value.strip()


def run_id(value):
    if not isinstance(value, str):
        return False
    try:
        return str(uuid.UUID(value)) == value
    except ValueError:
        return False


def digest(data):
    return hashlib.sha256(data).hexdigest()


def unique_json(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "JSON содержит повторяющееся поле")
    return result


def trusted_bytes(path, expected):
    require(hex_id(expected), f"{path.name}: нужен отдельно закреплённый SHA-256")
    data = path.read_bytes()
    require(digest(data) == expected, f"{path.name}: SHA-256 не совпал")
    return data


def trusted_json(path, expected):
    return json.loads(trusted_bytes(path, expected), object_pairs_hook=unique_json)


def canonical(item):
    return (json.dumps(item, sort_keys=True, indent=2) + "\n").encode()


def validate_pair(pair):
    pair = fields(pair, "schema result producer verifier commit tree ci evidence app androidTest", "Ведомость пары")
    require(pair["schema"] == "s1-verified-debug-pair/v1" and pair["result"] == "PASS",
            "Нужна независимо проверенная подписанная пара")
    require(label(pair["producer"]) and label(pair["verifier"]) and pair["producer"] != pair["verifier"],
            "Сборщик и независимый проверяющий должны различаться")
    require(pair["commit"] == COMMIT and pair["tree"] == TREE,
            "Ведомость относится к другому коммиту или дереву")
    ci = fields(pair["ci"], "repository workflow runId attempt artifactId artifactSha256", "Происхождение сборки")
    require(ci["repository"] == "deadarhimag/adaptive-dpi" and ci["workflow"] == ".github/workflows/android-build.yml"
            and all(number(ci[key]) for key in ("runId", "attempt", "artifactId"))
            and hex_id(ci["artifactSha256"]), "Неполное происхождение штатной сборки")
    require(ci["runId"] == CI_RUN_ID and ci["attempt"] == CI_ATTEMPT,
            "Ведомость относится к другому запуску CI или попытке")
    evidence = fields(pair["evidence"], " ".join(sorted(BUILD_EVIDENCE)), "Материалы независимой проверки")
    require(all(hex_id(value) for value in evidence.values()), "Отсутствует SHA-256 материала проверки пары")
    app = fields(pair["app"], "package sha256 certificateSha256 versionCode versionName signature debuggable", "Debug APK")
    test = fields(pair["androidTest"], "package sha256 certificateSha256 targetPackage runner signature", "AndroidTest APK")
    for apk, package in ((app, APP), (test, TEST)):
        require(apk["package"] == package and apk["signature"] == "PASS"
                and hex_id(apk["sha256"]) and hex_id(apk["certificateSha256"]),
                "Пакет, подписанный APK или сертификат не подтверждены")
    require(app["sha256"] != HISTORIC_APP and app["sha256"] != test["sha256"] and app["debuggable"] is True
            and number(app["versionCode"]) and label(app["versionName"]), "Нужен новый подтверждённый debug APK")
    require(app["certificateSha256"] == test["certificateSha256"] and test["targetPackage"] == APP
            and test["runner"] == RUNNER, "APK должны иметь общий сертификат и точную instrumentation-цель")
    return {"app": {key: app[key] for key in ("package", "sha256", "certificateSha256", "versionCode", "versionName")},
            "androidTest": {key: test[key] for key in ("package", "sha256", "certificateSha256", "targetPackage", "runner")}}


def validate_approval(approval, pair_pin, scenario="s1-terminal"):
    approval = fields(approval, "schema approved approver launchId pairSha256 target", "Допуск запуска")
    require(approval["schema"] == f"{scenario}-launch-approval/v1" and approval["approved"] is True
            and label(approval["approver"]) and run_id(approval["launchId"])
            and approval["pairSha256"] == pair_pin, "Нет допуска одного запуска для точной пары")
    target = fields(approval["target"], "serial androidUser isolatedFrom122 dedicatedVpn transportTarget", "Среда")
    require(isinstance(target["serial"], str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,126}", target["serial"])
            and number(target["androidUser"], 0) and target["isolatedFrom122"] is True
            and target["dedicatedVpn"] is True, "Требуется выделенная цель, независимая от установленного 122")
    address = ipaddress.IPv4Address(target["transportTarget"])
    require(str(address) == target["transportTarget"] and any(address in subnet for subnet in PRIVATE),
            "Требуется согласованный частный IPv4 фикстуры")
    return target


def build_plan(pair, pair_pin, approval, approval_pin, c1=False):
    installed = validate_pair(pair)
    scenario = "c1-trace" if c1 else "s1-terminal"
    target = validate_approval(approval, pair_pin, scenario)
    test_class, method = (C1_CLASS, C1_METHOD) if c1 else (CLASS, METHOD)
    flags = ["-e", "c1CounterTrace", "true"] if c1 else [
        "-e", "s1OwnedEcho", "true", "-e", "s1TerminalReceipt", "true",
    ]
    log_tags = ["TunTransportTest:I", "AdaptiveHev:I", "AdaptiveTun:I"] if c1 else [
        "ExtendedTunTest:I", "AdaptiveTun:I", "RelayWaitDiag:I",
    ]
    runner = [
        "adb", "-s", target["serial"], "shell", "am", "instrument", "-w", "-r", "--user", str(target["androidUser"]),
        "-e", "class", f"{test_class}#{method}", "-e", "transportTarget", target["transportTarget"],
        "-e", "requireTransportFixture", "true", *flags,
        f"{TEST}/{RUNNER}",
    ]
    return {
        "schema": f"{scenario}-plan/v1",
        "launchId": approval["launchId"],
        "pairSha256": pair_pin,
        "approvalSha256": approval_pin,
        "tree": TREE,
        "commit": pair["commit"],
        "target": target,
        "installedPair": installed,
        "instrumentationArgv": runner,
        "logcatArgv": ["adb", "-s", target["serial"], "logcat", "-T", "1", "-v", "threadtime", *log_tags, "*:S"],
        **({} if c1 else {"checkerSha256": CHECKER_SHA}),
        "fixtureGitBlob": FIXTURE_BLOB,
        "fixtureArgv": ["python", "-X", "utf8", "-u", "scripts/transport-fixture.py",
                        "--bind", target["transportTarget"], *([] if c1 else ["--extended"])],
        "rawFiles": list(FILES),
    }


def verify_instrumentation(text):
    wanted = {"class": CLASS, "test": METHOD, "id": "AndroidJUnitRunner", "current": "1", "numtests": "1"}
    block = {}
    counts = []
    endings = []
    success = []
    for line_index, line in enumerate(text.splitlines()):
        status = re.fullmatch(r"INSTRUMENTATION_STATUS: ([^=]+)=(.*)", line)
        code = re.fullmatch(r"INSTRUMENTATION_STATUS_CODE: (-?\d+)\s*", line)
        end = re.fullmatch(r"INSTRUMENTATION_CODE: (-?\d+)\s*", line)
        if status and status[1] in wanted:
            require(status[1] not in block, "Повтор поля AndroidTest")
            block[status[1]] = status[2].strip()
        elif code:
            require(block == wanted, "AndroidTest выполнил иной метод или неполный набор")
            counts.append((code[1], line_index))
            block = {}
        elif end:
            endings.append((end[1], line_index))
        elif re.fullmatch(r"OK \(1 test\)\s*", line):
            success.append(line_index)
        elif re.search(r"^INSTRUMENTATION_(?:STATUS|RESULT): (?:stack|shortMsg|longMsg)="
                       r"|^INSTRUMENTATION_(?:ABORTED|FAILED):|^FAILURES!!!", line):
            raise Rejected("AndroidTest сообщил сбой")
    require(not block and [item[0] for item in counts] == ["1", "0"] and len(endings) == len(success) == 1
            and endings[0][0] == "-1" and counts[1][1] < success[0] < endings[0][1],
            "Нужен ровно один AndroidTest PASS с итогом OK (1 test)")


def verify_capture(capture, plan, plan_pin, actual_digests, c1=False):
    identity = "" if c1 else "pid owner session "
    schema = "c1-trace-capture/v1" if c1 else "s1-terminal-capture/v1"
    capture = fields(capture, "schema launchId planSha256 pairSha256 target executor cleanWindow invocation "
                             "startedNs testStartedNs testFinishedNs endedNs installedBefore installedAfter "
                             f"noPackageChanges apk122Untouched exitCode {identity}logSha256 "
                             "fixtureGitBlob fixtureArgv logcatArgv", "Квитанция сбора")
    require(canonical(capture["target"]) == canonical(plan["target"])
            and capture["schema"] == schema and capture["launchId"] == plan["launchId"]
            and capture["planSha256"] == plan_pin and capture["pairSha256"] == plan["pairSha256"],
            "Квитанция другого плана, запуска, пары или цели")
    require(label(capture["executor"]) and capture["cleanWindow"] is True and capture["noPackageChanges"] is True
            and capture["apk122Untouched"] is True
            and capture["invocation"] == [plan["instrumentationArgv"]], "Ожидается один адресный запуск без установки")
    require(capture["fixtureGitBlob"] == plan["fixtureGitBlob"] and capture["fixtureArgv"] == plan["fixtureArgv"]
            and capture["logcatArgv"] == plan["logcatArgv"], "Параметры фикстуры или Android-журнала отличаются от плана")
    times = [capture[name] for name in ("startedNs", "testStartedNs", "testFinishedNs", "endedNs")]
    require(all(number(value, 0) for value in times) and all(a < b for a, b in zip(times, times[1:])),
            "Нарушены границы первичного захвата")
    require(canonical(capture["installedBefore"]) == canonical(plan["installedPair"])
            and canonical(capture["installedAfter"]) == canonical(plan["installedPair"]),
            "Установленная пара до или после отличается от проверенной")
    require(capture["logSha256"] == actual_digests and number(capture["exitCode"], 0),
            "Не совпали журналы или отсутствует код процесса")
    if c1:
        return
    require(capture["exitCode"] == 0 and number(capture["pid"]) and run_id(capture["session"])
            and isinstance(capture["owner"], str), "Не совпали результат процесса или идентичность S1")
    epoch, sep, child = capture["owner"].partition(":")
    require(sep == ":" and run_id(epoch) and child == capture["session"], "Неверный полный owner")


def record_fields(text):
    pairs = [word.split("=", 1) for word in text.split()]
    require(all(len(pair) == 2 and all(pair) for pair in pairs), "Повреждённая запись S1")
    names = dict(pairs)
    require(len(names) == len(pairs), "Неоднозначная запись S1")
    return names


def verify_android_owner(android, capture):
    phases = []
    terminals = []
    flows = []
    released = []
    for line in android.splitlines():
        require("S1_DIRECT_HOLD" not in line, "В новом захвате не должно быть Direct Hold")
        match = ANDROID_LINE.fullmatch(line)
        for prefix, tag, output in (
            ("Blocked Stop:", "ExtendedTunTest", phases), ("S1_FLOW ", "ExtendedTunTest", flows),
            ("S1_RELEASE ", "ExtendedTunTest", released), ("S1_TERMINAL_V1 ", "RelayWaitDiag", terminals),
        ):
            if prefix not in line:
                continue
            require(match is not None and int(match[1]) == capture["pid"]
                    and match[2] == tag and match[3].startswith(prefix), "Чужой PID или неверный заголовок S1")
            payload = match[3][len(prefix):]
            if output is phases:
                # snapshot и cleanupDelay могут содержать пробелы. Здесь используются только поля привязки.
                data = record_fields(" ".join(re.findall(r"(?<!\S)(?:session|phase|sequence)=\S+", payload)))
            else:
                data = record_fields(payload)
            if output is not flows or data.get("role") != "direct":
                require(data.get("session") == capture["session"], "Чужое поколение S1")
            output.append(data)
    require([(entry.get("phase"), entry.get("sequence")) for entry in phases]
            == [("before", "1"), ("held", "2"), ("after", "3"), ("journal", None)], "Неоднозначные фазы опыта")
    require([flow.get("role") for flow in flows] == ["direct", "tun"] and len(released) == 1,
            "Неоднозначный обмен или освобождение S1")
    require(terminals == [TERMINAL | {"owner": capture["owner"], "session": capture["session"]}],
            "Нет единственной терминальной записи с нулевыми остатками")
    return terminals[0]



def verify_run(plan, plan_pin, capture, raw, checker_bytes):
    require(plan["checkerSha256"] == CHECKER_SHA and digest(checker_bytes) == CHECKER_SHA,
            "Использован другой внешний чекер")
    require(raw.keys() == set(FILES), "Нужны три отдельных первичных журнала")
    verify_capture(capture, plan, plan_pin, {name: digest(data) for name, data in raw.items()})
    instrumentation, android, fixture = [raw[name].decode("utf-8-sig") for name in FILES]
    verify_instrumentation(instrumentation)
    terminal = verify_android_owner(android, capture)
    scope = {"__name__": "_reviewed_checker"}
    exec(compile(checker_bytes, "check-s1.py", "exec"), scope)
    report = scope["check"](android, fixture, terminal=True)
    require(report.get("terminalReceiptStatus") == "PASS" and report.get("terminalReceipt") == terminal
            and report.get("directMatchedWindow") is None, "Принятый checker не подтвердил один адресный результат")
    return {
        "schema": "s1-terminal-run-result/v1",
        "status": "PASS",
        "launchId": plan["launchId"],
        "planSha256": plan_pin,
        "pairSha256": plan["pairSha256"],
        "pid": capture["pid"], "owner": capture["owner"], "session": capture["session"],
        "junit": "PASS(1)",
        "logSha256": capture["logSha256"],
        "terminalReceipt": terminal,
    }


def c1_instrumentation(text):
    wanted = {"class": C1_CLASS, "test": C1_METHOD, "id": "AndroidJUnitRunner", "current": "1", "numtests": "1"}
    block = {}
    junit, ending, summaries, progress, trace = [], [], [], [], []
    error_marker = False
    for line in text.splitlines():
        status = re.fullmatch(r"INSTRUMENTATION_STATUS: ([^=]+)=(.*)", line)
        code = re.fullmatch(r"INSTRUMENTATION_STATUS_CODE: (-?\d+)\s*", line)
        end = re.fullmatch(r"INSTRUMENTATION_CODE: (-?\d+)\s*", line)
        if re.match(r"^INSTRUMENTATION_(?:STATUS|RESULT): (?:stack|shortMsg|longMsg)=", line):
            error_marker = True
        elif status and status[1] in (wanted.keys() | {"transportPhase", "transportProgress"}):
            require(not ending and status[1] not in block, "Неоднозначное поле AndroidTest C-1")
            block[status[1]] = status[2].strip()
        elif code:
            require(not ending, "Запись AndroidTest после итога")
            if code[1] == "2":
                require(junit == ["1"] and block.keys() in ({"transportPhase"}, {"transportProgress"}),
                        "Диагностика вне одного точного метода C-1")
                if "transportProgress" in block:
                    progress.append(block["transportProgress"])
                elif block["transportPhase"].startswith("C1Trace/v1|"):
                    trace.append((len(progress), block["transportPhase"]))
            else:
                require(block == wanted, "Выполнен другой метод или набор AndroidTest C-1")
                junit.append(code[1])
            block = {}
        elif end:
            require(len(junit) == 2 and not ending and not block, "Неоднозначный итог AndroidTest C-1")
            ending.append(end[1])
        elif line.strip() in ("OK (1 test)", "FAILURES!!!"):
            require(len(junit) == 2 and not ending, "Итог JUnit вне точного AndroidTest C-1")
            summaries.append(line.strip())
        elif line.startswith(("INSTRUMENTATION_ABORTED:", "INSTRUMENTATION_FAILED:")):
            raise Rejected("AndroidTest C-1 не дошёл до полного захвата")
    require(not block and ending == ["-1"] and len(junit) == 2 and junit[0] == "1",
            "Нужен один однозначный запуск AndroidTest C-1")
    require(tuple(progress) == C1_PROGRESS[:len(progress)], "Неоднозначный прогресс двух сеансов C-1")
    end_code = junit[1]
    if end_code == "0":
        require(summaries == ["OK (1 test)"], "Отсутствует итог успешного JUnit C-1")
        result = "CONTRADICTORY" if error_marker else "PASS"
    elif end_code in ("-1", "-2"):
        require(summaries == ["FAILURES!!!"], "Отсутствует итог неуспешного JUnit C-1")
        result = "FAIL"
    else:
        require(end_code in ("-3", "-4") and not summaries, "Неизвестный исход AndroidTest C-1")
        result = "SKIPPED"
    return result, progress, trace


C1_EVENT = {
    "raw": r"sample=[1-9]\d* sent=\d+ received=\d+ openedTcp=\d+ closedTcp=\d+ pending=\d+",
    "offer": r"sample=[1-9]\d* sent=\d+ received=\d+ tunSent=\d+ tunReceived=\d+ "
             r"openedTcp=\d+ closedTcp=\d+ running=(?:true|false) finalized=(?:true|false)",
    "publication": r"sample=[1-9]\d* currentAtPostCheck=(?:true|false)",
    "read": r"point=(?:baseline|predicate|timeout-current|after-stop) sample=(?:[1-9]\d*|UNKNOWN) own=(?:true|false)",
}


def c1_diagnostics(lines, progress):
    windows = {1: [], 2: []}
    run = None
    last_session = 1
    session1_end = len(C1_PROGRESS) // 2
    for progress_count, line in lines:
        entry = re.fullmatch(r"C1Trace/v1\|([12])\|run=([0-9a-f-]+)(?: (.+)|\|(coverage=UNAVAILABLE))", line)
        require(entry is not None and run_id(entry[2]), "Некорректная запись трассы C-1")
        require(run is None or run == entry[2], "Смешаны синтетические запуски трассы C-1")
        run = entry[2]
        session = int(entry[1])
        require(session >= last_session, "Смешан порядок поколений трассы C-1")
        if session == 1:
            require(progress_count == min(len(progress), session1_end),
                    "Трасса первого поколения вне конца его прогресса")
        else:
            require(progress_count >= session1_end and progress_count == len(progress),
                    "Трасса второго поколения вне прогресса завершённого первого поколения")
        last_session = session
        windows[session].append(entry[3] or entry[4])

    report = {}
    for session, entries in windows.items():
        stages_by_sample = {}
        if not entries or entries == ["coverage=UNAVAILABLE"]:
            report[str(session)] = {"window": "ABSENT" if not entries else "UNAVAILABLE", "linkedSamples": []}
            continue
        end = re.fullmatch(r"stage=end truncated=(true|false) count=(\d+)", entries[-1])
        events = entries[:-1] if end else entries
        require(len(events) <= 96 and (not end or end[2] == str(len(events))), "Не совпал объём трассы C-1")
        for sequence, event in enumerate(events, 1):
            item = re.fullmatch(r"event=([1-9]\d*) stage=(\w+) (.+)", event)
            require(item is not None and item[1] == str(sequence) and item[2] in C1_EVENT
                    and re.fullmatch(C1_EVENT[item[2]], item[3]), "Повреждённое событие трассы C-1")
            sample = re.search(r"(?:^| )sample=([1-9]\d*)", item[3])
            if sample:
                sample_id = int(sample[1])
                stage = item[2]
                stages = stages_by_sample.setdefault(sample_id, {})
                if stage in ("raw", "offer", "publication"):
                    require(stage not in stages, "Повтор этапа одного снимка C-1")
                if stage == "raw":
                    require(not stages, "Сырой снимок C-1 записан после публикации")
                if stage == "publication":
                    require("offer" in stages, "Публикация C-1 без предшествующего offer")
                if stage == "read":
                    require(item[3].endswith("own=true") and "offer" in stages,
                            "Чтение C-1 без предшествующего offer того же снимка")
                metrics = None
                if stage in ("raw", "offer"):
                    fields = dict(part.split("=", 1) for part in item[3].split())
                    metrics = tuple(fields[key] for key in ("sent", "received", "openedTcp", "closedTcp"))
                    if stage == "offer" and "raw" in stages:
                        require(metrics == stages["raw"], "Расходятся общие поля raw и offer одного снимка C-1")
                stages[stage] = metrics
        linked = sorted(sample_id for sample_id, stages in stages_by_sample.items()
                        if stages.keys() == C1_EVENT.keys())
        state = "INCOMPLETE" if end is None else "TRUNCATED" if end[1] == "true" else "CLOSED"
        report[str(session)] = {"window": state, "linkedSamples": linked}
    linked = any(window["linkedSamples"] for window in report.values())
    return {"run": run, "status": "LINKED_SAMPLES" if linked else "NO_LINKED_SAMPLES",
            "sessions": report, "specificTcpOwner": "UNKNOWN"}


def verify_c1(plan, plan_pin, capture, raw):
    require(raw.keys() == set(FILES), "Нужны три отдельных первичных журнала")
    verify_capture(capture, plan, plan_pin, {name: digest(data) for name, data in raw.items()}, c1=True)
    instrumentation, android, fixture = [raw[name].decode("utf-8-sig") for name in FILES]
    require(android.strip() and fixture.splitlines().count("ready") == 1,
            "Нужны Android-журнал и один сигнал готовности фикстуры C-1")
    require(not any(marker in android or marker in fixture for marker in ("S1_DIRECT_HOLD", "S1_TERMINAL_V1", "S1_PEER ")),
            "Захват C-1 содержит свидетельства другого сценария")
    junit, progress, lines = c1_instrumentation(instrumentation)
    complete = tuple(progress) == C1_PROGRESS
    scenario = "FAIL" if junit == "FAIL" else "UNKNOWN"
    if junit == "PASS" and complete and capture["exitCode"] == 0:
        scenario = "PASS"
    return {
        "schema": "c1-trace-run-result/v1",
        "evidenceIntegrity": "VERIFIED",
        "launchId": plan["launchId"],
        "planSha256": plan_pin,
        "pairSha256": plan["pairSha256"],
        "logSha256": capture["logSha256"],
        "junit": junit,
        "exitCode": capture["exitCode"],
        "progress": {"status": "COMPLETE" if complete else "PARTIAL", "observed": progress},
        "scenario": scenario,
        "diagnostics": c1_diagnostics(lines, progress),
        "r2": "UNKNOWN",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("plan", "verify", "c1-plan", "c1-verify"):
        command = commands.add_parser(name)
        command.add_argument("--pair", type=Path, required=True)
        command.add_argument("--pair-sha256", required=True)
        command.add_argument("--approval", type=Path, required=True)
        command.add_argument("--approval-sha256", required=True)
    for name in ("verify", "c1-verify"):
        verify = commands.choices[name]
        verify.add_argument("--plan", type=Path, required=True)
        verify.add_argument("--capture", type=Path, required=True)
        verify.add_argument("--capture-sha256", required=True)
        verify.add_argument("--logs", type=Path, required=True)
    commands.choices["verify"].add_argument("--checker", type=Path, required=True)
    args = parser.parse_args()
    c1 = args.command.startswith("c1-")
    try:
        pair = trusted_json(args.pair, args.pair_sha256)
        approval = trusted_json(args.approval, args.approval_sha256)
        plan = build_plan(pair, args.pair_sha256, approval, args.approval_sha256, c1=c1)
        expected_plan = canonical(plan)
        if args.command in ("plan", "c1-plan"):
            sys.stdout.buffer.write(expected_plan)
            return
        require(args.plan.read_bytes() == expected_plan, "План отличается от утверждённых входов")
        capture = trusted_json(args.capture, args.capture_sha256)
        require(capture["executor"] != approval["approver"], "Требуются отдельный допуск и первичный захват")
        raw = {name: (args.logs / name).read_bytes() for name in FILES}
        plan_pin = digest(expected_plan)
        result = (verify_c1(plan, plan_pin, capture, raw) if c1 else
                  verify_run(plan, plan_pin, capture, raw, trusted_bytes(args.checker, CHECKER_SHA)))
        result["captureSha256"] = args.capture_sha256
        sys.stdout.buffer.write(canonical(result))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"{'C-1' if c1 else 'S1'}: доказательства не подтверждены. {error}\n")


if __name__ == "__main__":
    main()
