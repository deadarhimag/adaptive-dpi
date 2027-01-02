#!/usr/bin/env python3
"""Read an existing app Test Worker attempt without starting Gradle."""

import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
from xml.etree import ElementTree

import stage1b_junit as junit


TASK = ":app:testDebugUnitTest"
REPORTS = Path("app/build/test-results/testDebugUnitTest")
CATALOG = Path(__file__).with_name("app-jvm-expected.json")


def read(path):
    if path.is_symlink() or path.stat().st_size > 1024 * 1024:
        raise ValueError("invalid receipt")
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError("invalid receipt")
    return value


def inspect(worktree, evidence, tree):
    summary = {"task": TASK, "tree": tree, "exitCode": None, "result": "unconfirmed"}
    try:
        if not re.fullmatch(r"[a-f0-9]{40}", tree):
            raise ValueError("invalid tree")
        expected = {(klass, method) for klass, methods in read(CATALOG)["classes"].items()
                    for method in methods}
        started_path = evidence / "started.json"
        if not started_path.is_file():
            return {**summary, "result": "start-missing"}
        started = read(started_path)
        source = evidence.parent / "source-receipt.json"
        source_identity = read(source)
        source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
        targets = started.get("targets")
        aggregate = isinstance(targets, list) and "testDebugUnitTest" in targets
        if source_identity.get("tree") != tree or started.get("tree") != tree:
            return {**summary, "result": "identity-mismatch"}
        if aggregate:
            pair_hash = started.get("pairReceiptSha256")
            if not isinstance(pair_hash, str) or not re.fullmatch(r"[a-f0-9]{64}", pair_hash):
                return {**summary, "result": "identity-mismatch"}
            summary["scope"] = "aggregate"
        elif (started.get("task"), started.get("sourceReceiptSha256")) != (TASK, source_hash):
            return {**summary, "result": "identity-mismatch"}
        start = datetime.fromisoformat(started["startedUtc"].replace("Z", "+00:00"))
        if start.utcoffset() is None or start.utcoffset().total_seconds() != 0:
            raise ValueError("invalid UTC start")
        summary["startedUtc"] = started["startedUtc"]
        terminal_path = evidence / "result.json"
        if not terminal_path.is_file():
            return {**summary, "result": "terminal-missing"}
        terminal = read(terminal_path)
        if (terminal.get("tree"), terminal.get("sourceReceiptSha256")) != (tree, source_hash):
            return {**summary, "result": "identity-mismatch"}
        if aggregate:
            if (terminal.get("tasks"), terminal.get("pairReceiptSha256")) != (targets, pair_hash):
                return {**summary, "result": "identity-mismatch"}
            if terminal.get("normalWorker") is not True or terminal.get("testFilters") not in (None, []):
                return {**summary, "result": "task-unconfirmed"}
        elif terminal.get("task") != TASK:
            return {**summary, "result": "identity-mismatch"}
        if type(terminal.get("exitCode")) is not int:
            raise ValueError("invalid exit")
        finished = datetime.fromisoformat(terminal["utc"].replace("Z", "+00:00"))
        if finished.utcoffset() is None or finished.utcoffset().total_seconds() != 0 or finished < start:
            raise ValueError("invalid UTC terminal")
        summary.update(exitCode=terminal["exitCode"], terminalUtc=terminal["utc"],
                       elapsedFromUtcMs=int((finished - start).total_seconds() * 1000))

        if aggregate:
            actual = terminal["actualTasks"]
            if not isinstance(actual, list) or not any(
                task in actual for task in (f"> Task {TASK}", f"> Task {TASK} FAILED")
            ):
                return {**summary, "result": "task-unconfirmed"}
            app = terminal["modules"]["app"]
            if app.get("xmlDirectory") != REPORTS.as_posix():
                return {**summary, "result": "xml-inventory-mismatch"}
            records = app["suites"]
        else:
            records = terminal["junitFiles"]
        directory = worktree / REPORTS
        files = junit.inventory(directory)
        if not files:
            return {**summary, "result": "xml-missing"}
        recorded = {}
        for record in records:
            name = Path(record["path"]).name if aggregate else record["file"]
            if aggregate and record["path"] != (REPORTS / name).as_posix():
                return {**summary, "result": "xml-inventory-mismatch"}
            if name in recorded:
                raise ValueError("duplicate receipt XML")
            recorded[name] = {"size": record["bytes"], "sha256": record["sha256"]}
        if files != recorded:
            return {**summary, "result": "xml-inventory-mismatch"}
        by_case = Counter()
        outcomes = Counter()
        nonpassing = []
        for name in files:
            path = directory / name
            if not start.timestamp() <= path.stat().st_mtime <= finished.timestamp():
                return {**summary, "result": "xml-stale"}
            suite, cases = junit.parse_suite(path)
            if name != f"TEST-{suite}.xml":
                raise ValueError("invalid suite filename")
            for key, status in cases:
                by_case[key] += 1
                outcomes[status] += 1
                if status != "passed" and key in expected:
                    nonpassing.append({"class": key[0], "method": key[1], "outcome": status})
        summary.update(expected=len(expected), counts=dict(outcomes), nonpassing=nonpassing)
        if set(by_case) != expected or set(by_case.values()) != {1}:
            return {**summary, "result": "xml-coverage-mismatch"}
        if outcomes["failures"] or outcomes["errors"]:
            return {**summary, "result": "test-failure"}
        if outcomes["skipped"]:
            return {**summary, "result": "skipped"}
        if summary["exitCode"] == 0:
            return {**summary, "result": "passed"}
        return {**summary, "result": "invocation-failure" if aggregate else "task-failure"}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ElementTree.ParseError):
        return {**summary, "result": "invalid-evidence"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("worktree", type=Path)
    parser.add_argument("evidence", type=Path, help="directory with the saved app start and result")
    parser.add_argument("tree")
    args = parser.parse_args()
    result = inspect(args.worktree, args.evidence, args.tree)
    print(json.dumps(result, sort_keys=True))
    raise SystemExit(0 if result["result"] == "passed" else 1)
