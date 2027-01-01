"""Build and verify a machine-readable projection of the test plan."""

import argparse
import ast
import json
from pathlib import Path
import re

from test_runner import CATALOG, PYTHON_CASES, ROOT, android_ci_plan, build_tasks, lab_plan, read, unittest_sources


SCENARIO = re.compile(r"\bS1-[A-Z-]+-\d+\b")
CHECK = re.compile(r"\bCHECK-[A-Z0-9-]+\b")
DEFERRED = re.compile(r"\bDV-1B-\d{3}\b")


def declarations(path):
    tree = ast.parse(path.read_bytes(), filename=path.name)
    return sorted(
        f"{group.name}.{method.name}"
        for group in tree.body if isinstance(group, ast.ClassDef)
        for method in group.body if isinstance(method, ast.FunctionDef) and method.name.startswith("test_")
    )


def unique(items, label):
    keyed = {item["id"]: item for item in items}
    if len(keyed) != len(items):
        raise ValueError(f"duplicate {label} ID")
    return keyed


def project():
    docs = ROOT / "docs"
    catalog = read(docs / "stage1-test-catalog.json")
    scenarios = unique(catalog["scenarios"], "scenario")
    profiles = unique(catalog["testProfiles"], "test profile")
    example = read(ROOT / "scripts/test-profiles.example.json")
    kinds = {"physical-device", "emulator", "mobile", "wifi", "lab", "app", "resource", "conditions"}
    if (set(profiles) != set(example["profiles"]) or {record["kind"] for record in profiles.values()} != kinds
            or sum(record["kind"] == "mobile" for record in profiles.values()) < 2
            or not all(re.fullmatch(r"[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+", key) for key in profiles)):
        raise ValueError("test profile IDs and synthetic example disagree")
    runner = read(CATALOG)
    checks = unique(runner["checks"], "check")
    if scenarios.keys() & checks.keys() or any(not SCENARIO.fullmatch(key) for key in scenarios) or any(
            not CHECK.fullmatch(key) for key in checks):
        raise ValueError("invalid or conflicting lab registry IDs")
    if "host" not in runner["labProfiles"]:
        raise ValueError("mandatory laboratory host profile missing")
    lab_profiles = {name: [check["id"] for check in lab_plan(runner, name)]
                    for name in runner["labProfiles"]}
    workflow = (ROOT / ".github/workflows/android-build.yml").read_text(encoding="utf-8")
    android_ci = android_ci_plan(runner["checks"], workflow)
    expected = read(PYTHON_CASES)["suites"]
    unittest_checks = {key for key, check in checks.items() if check["kind"] == "unittest"}
    if set(expected) != unittest_checks:
        raise ValueError("Python catalog does not match runner suites")
    for key, check in checks.items():
        if check["kind"] == "build":
            build_tasks(check)
        if key in unittest_checks:
            ids = sorted(case for source in unittest_sources(check) for case in declarations(ROOT / source))
            if ids != sorted(expected[key]) or len(set(ids)) != check["expectedTests"] or len(ids) != len(set(ids)):
                raise ValueError(f"Python source and explicit expected catalog differ: {key}")
            quick_class = check.get("portableQuickClass")
            if quick_class is not None and (len(unittest_sources(check)) != 1 or
                                            not any(case.partition(".")[0] == quick_class for case in ids)):
                raise ValueError(f"portable quick class is missing from the registered Python suite: {key}")
    deferred_text = (docs / "DEFERRED_VERIFICATION.md").read_text(encoding="utf-8")
    deferred = set(re.findall(r"^### (DV-1B-\d{3})\b", deferred_text, re.MULTILINE))
    seen_scenarios, seen_checks = set(), set()
    records = []
    for line in (docs / "TEST_PLAN.md").read_text(encoding="utf-8").splitlines():
        if not line.startswith("| ") or line.startswith(("| ---", "| Требование ")):
            continue
        requirement, implementation, tests, criteria, horizon = [part.strip() for part in line.strip("|").split("|")]
        if not all((requirement, implementation, tests, criteria, horizon)):
            raise ValueError(f"empty plan field: {requirement}")
        scenario_refs = set(SCENARIO.findall(tests))
        check_refs = set(CHECK.findall(tests))
        deferred_refs = set(DEFERRED.findall(horizon))
        # The Markdown range DV-1B-001–004 is inclusive.
        for first, last in re.findall(r"DV-1B-(\d{3})–(\d{3})", horizon):
            deferred_refs.update(f"DV-1B-{index:03}" for index in range(int(first), int(last) + 1))
        for refs, known, label in ((scenario_refs, scenarios.keys(), "scenario"), (check_refs, checks.keys(), "check"),
                                   (deferred_refs, deferred, "deferred verification")):
            if refs - known:
                raise ValueError(f"unknown {label} in {requirement}: {sorted(refs - known)}")
        seen_scenarios.update(scenario_refs)
        seen_checks.update(check_refs)
        executable = {key for key in check_refs if checks[key]["kind"] != "deferred"}
        records.append({
            "requirement": requirement, "componentAndState": implementation, "scenarioAndGaps": tests,
            "environmentCriterionControlAndEvidence": criteria, "horizon": horizon,
            "scenarios": {key: scenarios[key]["implementation"] for key in sorted(scenario_refs)},
            "checks": {key: {"systems": checks[key]["systems"], "launchKind": checks[key]["kind"],
                             "target": checks[key]["target"]} for key in sorted(check_refs)},
            "deferred": sorted(deferred_refs), "missingConcreteLink": not (scenario_refs or executable),
        })
    missing = (scenarios.keys() - seen_scenarios) | (checks.keys() - seen_checks)
    if not records or missing:
        raise ValueError(f"unmapped IDs: {sorted(missing)}")
    return {"schemaVersion": 1, "scenarioCount": len(scenarios), "checkCount": len(checks),
            "expectedPythonCounts": {key: len(ids) for key, ids in expected.items()},
            "testProfiles": sorted(profiles), "labProfiles": lab_profiles, "androidCi": android_ci, "rows": records,
            "scenarioDetails": scenarios, "checkDetails": checks,
            "executionStatus": "not_started", "executionAuthority": "results tied to a verified run identity"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    value = project()
    if args.output:
        with args.output.open("x", encoding="utf-8") as output:
            json.dump(value, output, indent=2, ensure_ascii=False)
            output.write("\n")
    print(f"{len(value['rows'])} plan rows, {value['scenarioCount']} scenarios, {value['checkCount']} runner IDs")
    print(f"Python catalog: {value['expectedPythonCounts']}")
    for record in value["rows"]:
        if record["missingConcreteLink"]:
            print(f"No concrete linked test: {record['requirement']}")


if __name__ == "__main__":
    main()
