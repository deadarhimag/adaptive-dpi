"""Небольшая статистика по метаданным GitHub Actions или локальным JUnit XML."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

REPO = "deadarhimag/adaptive-dpi"
STEPS = {"Basic": "Проверить системное согласие,",
         "Extended": "Проверить длительные TCP-соединения,",
         "D01": "Проверить освобождение исходящего сокета"}
STATES = {"success", "failure", "skipped", "cancelled", "timed_out", "neutral"}


def extract(job):
    if job["status"] != "completed" or job["conclusion"] not in STATES:
        raise ValueError("Нужен завершённый job.")
    result = {}
    for key, prefix in STEPS.items():
        matches = [s for s in job["steps"] if s["name"].startswith(prefix)]
        if len(matches) != 1 or matches[0]["conclusion"] not in STATES:
            raise ValueError("Проверьте версию workflow — нет однозначного шага " + key)
        result[key] = matches[0]["conclusion"]
    return result


def gh(*args):
    res = subprocess.run(["gh", "api", *args], capture_output=True, timeout=40, check=True)
    return res.stdout.decode("utf-8").strip()


def collect(run_id, attempt, dest):
    if min(run_id, attempt) < 1:
        raise ValueError("Неверный номер запуска или попытки.")
    if gh("user", "--jq", ".login") != "deadarhimag":
        raise ValueError("Логин не совпадает. Профиль не менялся.")
    path = f"repos/{REPO}/actions/runs/{run_id}/attempts/{attempt}"
    item = json.loads(gh(path, "--jq", "{id,run_attempt,event,path,head_sha,status,conclusion}"))
    if (item["id"] != run_id or item["run_attempt"] != attempt or item["status"] != "completed"
            or item["event"] not in ("pull_request", "push")
            or item["path"] != ".github/workflows/android-build.yml"
            or not re.fullmatch("[0-9a-f]{40}", item["head_sha"])):
        raise ValueError("Неподходящий запуск Android CI.")
    payload = json.loads(gh(path + "/jobs", "--jq",
                            "{total_count,jobs:[.jobs[]|{id,run_id,status,conclusion,steps:[.steps[]|{name,conclusion}]}]}"))
    if payload["total_count"] != 1 or len(payload["jobs"]) != 1:
        raise ValueError("В workflow изменилось количество jobs.")
    job = payload["jobs"][0]
    if job["run_id"] != run_id:
        raise ValueError("Другая попытка.")
    result = {"run": run_id, "attempt": attempt, "event": item["event"], "head": item["head_sha"],
              "job": job["id"], "outcome": item["conclusion"], "steps": extract(job)}
    with Path(dest).open("x", encoding="utf-8") as file:
        json.dump(result, file, ensure_ascii=False, indent=2)
        file.write("\n")


def stages(paths):
    rows = {}
    for path in paths:
        obj = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        for row in obj if isinstance(obj, list) else [obj]:
            key = row["run"], row["attempt"]
            if (not all(type(v) is int and v > 0 for v in key) or row["event"] not in ("pull_request", "push")
                    or set(row["steps"]) != set(STEPS) or not set(row["steps"].values()) <= STATES):
                raise ValueError("Неверная запись CI.")
            if key in rows and (rows[key]["steps"], rows[key]["event"]) != (row["steps"], row["event"]):
                raise ValueError("Противоречие для одной попытки.")
            rows[key] = row
    if not rows:
        raise ValueError("Нет попыток.")
    print("Событие       Этап      PASS  FAIL  Пропуск  Прочие")
    for event in ("pull_request", "push"):
        group = [r for r in rows.values() if r["event"] == event]
        if group:
            for stage in STEPS:
                c = Counter(r["steps"][stage] for r in group)
                other = len(group) - c["success"] - c["failure"] - c["skipped"]
                print(f"{event:<13} {stage:<10}{c['success']:4}{c['failure']:6}{c['skipped']:9}{other:8}")
    return len(rows)


def junit(paths):
    counts = defaultdict(Counter)
    seen = set()
    for path in paths:
        report = Path(path)
        # Один каталог — одна попытка. Копии одной попытки не подавайте дважды.
        files = sorted(report.rglob("TEST-*.xml")) if report.is_dir() else [report]
        if not files:
            raise ValueError("Не найдено TEST-*.xml.")
        current = {}
        for file in files:
            if file.resolve() in seen or file.stat().st_size > 8 * 1024 * 1024:
                raise ValueError("Повторный или слишком большой файл.")
            seen.add(file.resolve())
            data = file.read_bytes().decode("utf-8-sig")
            if "<!DOCTYPE" in data or "<!ENTITY" in data:
                raise ValueError("DTD не поддерживается.")
            root = ET.fromstring(data)
            if root.tag not in ("testsuite", "testsuites"):
                raise ValueError("Неверный корень JUnit.")
            for case in root.iter("testcase"):
                name = (case.attrib["classname"], case.attrib["name"])
                if not all(name) or name in current:
                    raise ValueError("Повторный или пустой класс/метод в одной попытке.")
                bad = case.find("error") is not None or case.find("failure") is not None
                skip = case.find("skipped") is not None or case.get("status") in ("notrun", "disabled", "skipped")
                if bad and skip:
                    raise ValueError("Противоречивый результат метода.")
                current[name] = "fail" if bad else "skip" if skip else "pass"
        if not current:
            raise ValueError("В отчёте нет методов.")
        for name, result in current.items():
            counts[name][result] += 1
    print("ID метода         PASS FAIL SKIP  Нет данных")
    for name in sorted(counts, key=lambda n: (-counts[n]["fail"], n)):
        c = counts[name]
        tag = hashlib.sha256("\0".join(name).encode()).hexdigest()[:16]
        print(f"{tag} {c['pass']:5}{c['fail']:5}{c['skip']:5}{len(paths)-sum(c.values()):11}")
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ("stages", "junit"):
        sub.add_parser(name).add_argument("inputs", nargs="+")
    get = sub.add_parser("collect")
    get.add_argument("run", type=int)
    get.add_argument("attempt", type=int)
    get.add_argument("output")
    args = parser.parse_args()
    if args.action == "collect":
        collect(args.run, args.attempt, args.output)
    elif args.action == "stages":
        stages(args.inputs)
    else:
        junit(args.inputs)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, ET.ParseError, subprocess.SubprocessError) as exc:
        sys.exit("Нет сводки. Проверьте вход и доступ. " + type(exc).__name__)
