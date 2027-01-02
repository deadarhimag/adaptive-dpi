#!/usr/bin/env python3
"""Collect only safe checkpoints for the ordinary Gradle CI invocation."""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import tempfile
import uuid

import stage1b_method_events as method_events


SCRIPTS = Path(__file__).resolve().parent
PREFIX = "adpi-jvm-methods-"
PHASES = ("unit-tests", "lint-apk", "cleanup")
ATTRIBUTIONS = {
    "unit-tests": {"unknown", "test-engine", "test-app", "test-vpn", "test-designsystem"},
    "lint-apk": {"unknown", "lint-debug", "lint-release", "apk-debug", "apk-release", "apk-android-test",
                 "native-debug-arm64-v8a", "native-debug-x86_64", "native-release-arm64-v8a",
                 "native-release-x86_64"},
}
UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
MAX_TIMELINE_BYTES = 8192
EXPECTED_ERRORS = (OSError, ValueError, TypeError, KeyError)


def context():
    patterns = {
        "GITHUB_RUN_ID": r"[0-9]{1,20}",
        "GITHUB_RUN_ATTEMPT": r"[0-9]{1,10}",
        "GITHUB_JOB": r"[A-Za-z0-9_-]{1,100}",
        "GITHUB_SHA": r"[a-f0-9]{40}",
    }
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise ValueError("missing CI context")
    values = {}
    for key, pattern in patterns.items():
        value = os.environ.get(key, "")
        if not re.fullmatch(pattern, value):
            raise ValueError("invalid CI context")
        values[key] = value
    return dict(runId=values["GITHUB_RUN_ID"], runAttempt=values["GITHUB_RUN_ATTEMPT"],
                job=values["GITHUB_JOB"], commit=values["GITHUB_SHA"])


def runner_temp():
    path = Path(os.environ["RUNNER_TEMP"])
    if not path.is_absolute() or path.is_symlink() or not path.is_dir():
        raise ValueError("invalid runner temporary directory")
    return path.resolve(strict=True)


def output(**values):
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as file:
        for key, value in values.items():
            text = str(value)
            if "\n" in text or "\r" in text:
                raise ValueError("invalid step output")
            file.write(f"{key}={text}\n")


def prepare():
    identity = context()
    root = Path(tempfile.mkdtemp(prefix=PREFIX, dir=runner_temp()))
    attempt = root.name.removeprefix(PREFIX)
    # The UUID is the same in the producer and consumer, independent of the path nonce.
    identity["experimentId"] = uuid.uuid4().hex
    (root / "method-events").mkdir()
    (root / "phases.tsv").touch(exist_ok=False)
    (root / "identity.json").write_text(json.dumps(identity), encoding="utf-8")
    if not re.fullmatch(r"[a-z0-9_]+", attempt):
        raise ValueError("invalid directory nonce")
    output(attempt_name=root.name, experiment_id=identity["experimentId"])


def current_attempt():
    name = os.environ["ADPI_CI_JVM_ATTEMPT_NAME"]
    if not re.fullmatch(re.escape(PREFIX) + r"[a-z0-9_]+", name):
        raise ValueError("unbound attempt directory")
    root = runner_temp() / name
    if root.is_symlink() or not root.is_dir():
        raise ValueError("unbound attempt directory")
    identity_file = root / "identity.json"
    if identity_file.is_symlink() or not identity_file.is_file() or identity_file.stat().st_size > 2048:
        raise ValueError("invalid identity source")
    identity = json.loads(identity_file.read_text(encoding="utf-8"), object_pairs_hook=method_events.unique_record)
    experiment = os.environ["ADPI_CI_JVM_EXPERIMENT"]
    if (not method_events.ATTEMPT.fullmatch(experiment)
            or identity != dict(context(), experimentId=experiment)):
        raise ValueError("wrong attempt identity")
    return root, identity


def read_timeline(path):
    if path.is_symlink() or not path.is_file():
        return {"stages": [], "firstFailure": None, "traceIncomplete": True}
    with path.open("rb") as stream:
        raw = stream.read(MAX_TIMELINE_BYTES + 1)
    if len(raw) > MAX_TIMELINE_BYTES:
        return {"stages": [], "firstFailure": None, "traceIncomplete": True}
    rows = raw.split(b"\n")
    incomplete = bool(rows[-1])
    stages = {}
    first_failure = None
    previous_at = None
    for line in rows[:-1]:
        try:
            phase, event, at, elapsed, result, detail = line.decode("ascii").split("\t")
            if phase not in PHASES or not UTC.fullmatch(at):
                raise ValueError("invalid stage")
            timestamp = datetime.fromisoformat(at)
            if previous_at is not None and timestamp < previous_at:
                raise ValueError("out-of-order timestamp")
            previous_at = timestamp
            if event == "start" and elapsed == result == detail == "-":
                if phase in stages or (phase == "unit-tests" and stages) or (phase == "lint-apk" and (
                    "cleanup" in stages or stages.get("unit-tests", {}).get("outcome") != "exit-0"
                )):
                    raise ValueError("invalid stage order")
                stages[phase] = {"phase": phase, "startedAt": at, "terminalAt": None, "elapsedSeconds": None,
                                 "outcome": "unknown"}
                continue
            stage = stages[phase]
            if phase != next(reversed(stages)) or stage["terminalAt"] is not None:
                raise ValueError("event outside active stage")
            if event == "terminal" and re.fullmatch(r"[0-9]{1,9}", elapsed) and detail == "-":
                if phase == "cleanup":
                    valid = result in ("done", "secondary-failure")
                else:
                    failure_code = first_failure["exitCode"] if first_failure and first_failure["phase"] == phase else 0
                    valid = result == f"exit-{failure_code}"
                if not valid:
                    raise ValueError("terminal contradicts phase evidence")
                stage.update(terminalAt=at, elapsedSeconds=int(elapsed), outcome=result)
            elif (event == "first-failure" and phase in ATTRIBUTIONS and first_failure is None
                  and re.fullmatch(r"[1-9][0-9]{0,2}", result) and int(result) <= 255
                  and detail in ATTRIBUTIONS[phase] and (result == "1" or detail == "unknown") and elapsed == "-"):
                first_failure = {"phase": phase, "at": at, "exitCode": int(result), "taskAttribution": detail}
            else:
                raise ValueError("invalid event")
        except (ValueError, KeyError):
            incomplete = True
            break
    return {"stages": list(stages.values()), "firstFailure": first_failure, "traceIncomplete": incomplete}


def project(root, identity):
    outcome = os.environ.get("ADPI_CI_GRADLE_STEP_OUTCOME")
    timeline = read_timeline(root / "phases.tsv")
    report = {"schemaVersion": 1, "identity": identity, "oracle": "junit-xml",
              "workflowStepOutcome": outcome if outcome in ("success", "failure", "cancelled") else "unknown",
              "gradleTimeline": timeline, "methodEvidence": {"status": "unavailable"}}
    try:
        catalog = json.loads((SCRIPTS / "stage1b-jvm-expected.json").read_text(encoding="utf-8"))
        app_catalog = json.loads((SCRIPTS / "app-jvm-expected.json").read_text(encoding="utf-8"))
        methods = method_events.collect(root / "method-events", identity, catalog, app_catalog=app_catalog)
        modules = methods["modules"]
        report["methodEvidence"] = {"status": "available" if any(row["methods"] for row in modules.values())
                                    else "unavailable", "modules": modules}
    except EXPECTED_ERRORS:
        report["methodEvidence"]["reason"] = "invalid-method-evidence"
    return report


def publish():
    root, identity = current_attempt()
    report = project(root, identity)
    projection = root / "method-diagnosis.json"
    with projection.open("x", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=True)
        file.write("\n")
    output(projection_path=projection.as_posix())
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with Path(summary).open("a", encoding="utf-8") as file:
            file.write("### JVM method evidence\n\n")
            for stage in report["gradleTimeline"]["stages"]:
                file.write(f'- **{stage["phase"]}** · `{stage["outcome"]}`\n')
            for name, module in report["methodEvidence"].get("modules", {}).items():
                file.write(f'- **{name}** · {len(module["methods"])} instances, {module["rejected"]} rejected\n')
            file.write("\nThe safe JSON contains observed checkpoints. JUnit XML supplies the test verdict.\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("prepare", "collect"))
    try:
        {"prepare": prepare, "collect": publish}[parser.parse_args().mode]()
    except EXPECTED_ERRORS:
        raise SystemExit("Gradle method evidence unavailable")
