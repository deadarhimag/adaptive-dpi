"""Validate and project source method checkpoints from the existing JVM worker."""

from datetime import datetime
import json
from pathlib import Path
import re

import stage1b_junit as junit


VOCABULARY = Path(__file__).with_name("stage1b-method-events.json")
MAX_BYTES = 512 * 1024
MAX_FILES = 1024
UUID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")
UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?Z")
ATTEMPT = re.compile(r"[0-9a-f]{32}")
APP_TASK = ":app:testDebugUnitTest"
INDEX = re.compile(r"(.*)\[([0-9]+)(?::.*)?\]")
REQUIRED = {"schemaVersion", "experimentId", "module", "task", "methodId", "instanceId",
            "sequence", "operationSequence", "operation", "phase", "at"}
OPTIONAL = {"limitMs", "elapsedMs", "expectedFailure", "expected", "observed", "assertion",
            "failureType", "skipReason"}
FAILURE_TYPES = {"assertion", "future-failed", "interrupted", "timeout", "AssertionError",
                 "IOException", "InterruptedException", "TimeoutException", "SocketTimeoutException",
                 "IllegalStateException", "IllegalArgumentException", "CancellationException", "other"}


def unique_record(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("duplicate event field")
    return record


def method_identity(classname, name):
    numbered = INDEX.fullmatch(name)
    return (f"{classname}#{numbered[1]}[{numbered[2]}]" if numbered else f"{classname}#{name}")


def number(value, lower=0):
    return type(value) is int and lower <= value <= 2**53 - 1


def observations(value, permitted):
    if (not isinstance(value, dict) or set(value) - permitted
            or any(item is not None and type(item) is not bool and not number(item, -(2**53 - 1))
                   for item in value.values())):
        raise ValueError("invalid observations")
    return value


def event_record(line, experiment, module, task, instance, known_methods, rules, sequence):
    record = json.loads(line.decode("utf-8"), object_pairs_hook=unique_record)
    if (not isinstance(record, dict) or not REQUIRED <= record.keys() or record.keys() - REQUIRED - OPTIONAL
            or type(record["schemaVersion"]) is not int or record["schemaVersion"] != 1
            or record["experimentId"] != experiment or record["module"] != module
            or record["task"] != task or record["instanceId"] != instance
            or not isinstance(record["methodId"], str) or record["methodId"] not in known_methods
            or not number(record["sequence"], 1) or record["sequence"] != sequence
            or not number(record["operationSequence"], 1)
            or record["operation"] not in rules["operations"]
            or not isinstance(record["at"], str) or not UTC.fullmatch(record["at"])
            or ("expectedFailure" in record and type(record["expectedFailure"]) is not bool)
            or ("limitMs" in record and not number(record["limitMs"]))):
        raise ValueError("invalid event identity or checkpoint")
    datetime.fromisoformat(record["at"])
    for key in ("expected", "observed"):
        if key in record:
            values = observations(record[key], set(rules["observationKeys"]))
            if "unknownPolicyFlag" in values and (
                    record["operation"] != "reject-blocked-startup-policy-flag"
                    or type(values["unknownPolicyFlag"]) is not bool):
                raise ValueError("invalid VPN startup policy observation")
    phase = record["phase"]
    if phase == "start":
        if (record["operationSequence"] != sequence
                or {"elapsedMs", "observed", "assertion", "failureType", "skipReason"} & record.keys()):
            raise ValueError("invalid start checkpoint")
    elif (phase not in ("passed", "failed", "skipped") or not number(record.get("elapsedMs"))
          or ("assertion" in record and (phase != "failed" or record["assertion"] not in rules["assertions"]))
          or ("failureType" in record and (phase != "failed" or not isinstance(record["failureType"], str)))
          or (phase == "skipped") != ("skipReason" in record)
          or ("skipReason" in record and record["skipReason"] not in rules["skipReasons"])):
        raise ValueError("invalid terminal checkpoint")
    if module == "app" and record["operation"] != "method":
        expected = record.get("expected")
        observed = record.get("observed")
        if phase == "start":
            valid = isinstance(expected, dict) and expected.keys() == {"matches"} and expected["matches"] is True
        elif phase == "passed":
            valid = isinstance(observed, dict) and observed.keys() == {"matches"} and observed["matches"] is True
        elif phase == "failed" and record.get("failureType") == "other":
            valid = "observed" not in record and "assertion" not in record
        elif phase == "failed":
            valid = (isinstance(observed, dict) and observed.keys() == {"matches"} and observed["matches"] is False
                     and record.get("assertion") == "check-passed" and record.get("failureType") == "assertion")
        else:
            valid = False
        if not valid:
            raise ValueError("invalid app assertion checkpoint")
    return record


def read_instance(path, experiment, module, task, known_methods, rules):
    if not UUID.fullmatch(path.stem) or path.is_symlink() or not path.is_file():
        raise ValueError("invalid instance source")
    with path.open("rb") as stream:
        contents = stream.read(MAX_BYTES + 1)
    if not contents or len(contents) > MAX_BYTES:
        raise ValueError("invalid method evidence size")
    pieces = contents.split(b"\n")
    method, last_at = None, None
    opened, operations, failures = {}, [], []
    for sequence, line in enumerate(pieces[:-1], 1):
        event = event_record(line, experiment, module, task, path.stem, known_methods, rules, sequence)
        if method is not None and event["methodId"] != method:
            raise ValueError("different methods in one instance")
        method, last_at = event["methodId"], event["at"]
        key = event["operationSequence"]
        phase = event["phase"]
        if phase == "start":
            operation = {"sequence": key, "id": event["operation"], "startedAt": last_at,
                         "limitMs": event.get("limitMs"), "expected": event.get("expected"),
                         "expectedFailure": event.get("expectedFailure", False),
                         "outcome": "unknown", "finishedAt": None, "elapsedMs": None,
                         "observed": None}
            opened[key] = operation
            operations.append(operation)
            continue
        operation = opened.pop(key, None)
        if (operation is None or operation["id"] != event["operation"]
                or operation["limitMs"] != event.get("limitMs")
                or operation["expectedFailure"] != event.get("expectedFailure", False)
                or ("expected" in event and operation["expected"] is not None
                    and event["expected"] != operation["expected"])):
            raise ValueError("unbound terminal checkpoint")
        operation.update(outcome=phase, finishedAt=last_at, elapsedMs=event["elapsedMs"],
                         terminalSequence=sequence, observed=event.get("observed"),
                         expected=event.get("expected", operation["expected"]))
        for key in ("assertion", "skipReason"):
            if key in event:
                operation[key] = event[key]
        if "failureType" in event:
            operation["failureType"] = event["failureType"] if event["failureType"] in FAILURE_TYPES else "other"
        if phase == "failed" and not operation["expectedFailure"]:
            failures.append(operation["sequence"])
    if method is None:
        raise ValueError("no complete record")
    return {"instanceId": path.stem, "methodId": method, "lastObservedAt": last_at,
            "incompleteTail": bool(pieces[-1]), "openOperations": list(opened),
            "firstObservedFailure": failures[0] if failures else None,
            "laterFailures": failures[1:], "operations": operations}


def app_methods(catalog):
    if (catalog.get("schemaVersion") != 1 or catalog.get("task") != APP_TASK
            or not isinstance(catalog.get("classes"), dict) or not catalog["classes"]):
        raise ValueError("invalid app method catalogue")
    cases = set()
    for classname, methods in catalog["classes"].items():
        if not isinstance(classname, str) or not isinstance(methods, list) or not methods:
            raise ValueError("invalid app method identities")
        for name in methods:
            if not isinstance(name, str) or not name or (classname, name) in cases:
                raise ValueError("invalid app method identities")
            cases.add((classname, name))
    return cases


def method_coverage(known, methods, rejected):
    observed_ids = {method["methodId"] for method in methods}
    terminal_ids = {method["methodId"] for method in methods
                    if any(operation["id"] == "method" and operation["outcome"] != "unknown"
                           for operation in method["operations"])}
    open_instances = sum(bool(method["openOperations"] or method["incompleteTail"]) for method in methods)
    missing = sorted(known - observed_ids)
    unclosed = sorted(observed_ids - terminal_ids)
    return {"expectedMethods": len(known), "observedMethods": len(observed_ids), "terminalMethods": len(terminal_ids),
            "missingMethodEvents": missing, "withoutMethodTerminal": unclosed, "openInstances": open_instances,
            "additionalInstances": len(methods) - len(observed_ids),
            "complete": bool(known) and not (missing or unclosed or open_instances or rejected)}


def collect(root, identity, catalog, *, app_catalog=None):
    experiment = identity["experimentId"]
    if not isinstance(experiment, str) or not ATTEMPT.fullmatch(experiment) or root.is_symlink():
        raise ValueError("unbound method evidence")
    vocabulary = json.loads(VOCABULARY.read_text(encoding="utf-8"), object_pairs_hook=unique_record)
    modules = {}
    tasks = {**junit.TASKS, "app": APP_TASK} if app_catalog is not None else junit.TASKS
    for module, task in tasks.items():
        directory = root / module
        expected = app_methods(app_catalog) if module == "app" else junit.expected_cases(catalog, module)
        known = {method_identity(*test) for test in expected}
        if len(known) != len(expected):
            raise ValueError("ambiguous normalized JVM method identities")
        methods, rejected = [], 0
        if directory.is_symlink():
            modules[module] = {"task": task, "status": "invalid-path", "methods": [], "rejected": 0,
                               "coverage": method_coverage(known, [], 0)}
            continue
        names = sorted(directory.glob("*.jsonl")) if directory.is_dir() else []
        if len(names) > MAX_FILES:
            modules[module] = {"task": task, "status": "too-many-instances", "methods": [], "rejected": 0,
                               "coverage": method_coverage(known, [], 0)}
            continue
        for path in names:
            try:
                methods.append(read_instance(path, experiment, module, task, known, vocabulary[module]))
            except (OSError, ValueError, TypeError):
                rejected += 1
        modules[module] = {"task": task, "status": "observed" if methods else "unavailable",
                           "methods": methods, "rejected": rejected,
                           "coverage": method_coverage(known, methods, rejected)}
    return {"schemaVersion": 1, "identity": identity, "oracle": "junit-xml", "modules": modules}
