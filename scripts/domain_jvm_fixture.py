"""Export reproducible synthetic inputs and Python answers for the isolated JVM benchmark."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import platform
import random

from domain_research import (
    DEFAULT_CATEGORIES, Decision, LinearReference, Policy, ReverseTrie, Rule, SuffixIndex,
    assert_equivalent, evaluate, fixture, normalize,
)
from domain_batch_oracle import MAX_MATCH_PAIRS, resolve_batch


SCHEMA = "domain-catalog-1"
LINEAR_BUDGET = 20_000_000
# The existing generator makes on average four base rules per extra exception.
SERVICE_BUDGET = 800_000
QUERY_BUDGET = 10_000
MANUAL_CASES = Path(__file__).with_name("tests") / "domain-policy-cases.json"
PROFILES = ("baseline", "deep-hit", "shared-miss")


def field(value):
    if value is None:
        return ""
    if any(char in value for char in "\t\r\n"):
        raise ValueError("fixture fields cannot contain TSV boundaries")
    return value


def row(output, *fields):
    output.write("\t".join(field(value) for value in fields) + "\n")


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def profiled_fixture(seed, services, query_count, profile):
    if profile == "baseline":
        return fixture(seed, services, query_count)
    rng = random.Random(seed)
    rules, queries = fixture(seed, 1, 1)
    rules = [rule for rule in rules if "component-" not in rule.domain]
    queries = [query for query in queries if "component-" not in query[0].lower()]
    categories = sorted(DEFAULT_CATEGORIES)
    groups = 64 if profile == "deep-hit" else 1
    hit_share = 85 if profile == "deep-hit" else 25
    domains = []
    for index in range(services):
        depth = rng.randrange(2, 8) if profile == "deep-hit" else rng.randrange(1, 4)
        stem = ".".join(f"node-{depth - step}" for step in range(depth - 1))
        domain = f"component-{index}.{stem + '.' if stem else ''}group-{index % groups}.example"
        domains.append(domain)
        rules.append(Rule(domain, "branch", category=rng.choice(categories)))
        if index % 17 == 0:
            rules.append(Rule(f"private.{domain}", "branch", "allow", app="app-a"))
    rules.append(Rule("group-0.example", "subdomains", category="telemetry"))
    for index in range(query_count):
        domain = rng.choice(domains)
        app = rng.choice((None, "app-a", "app-b"))
        if rng.randrange(100) < hit_share:
            name = rng.choice(("", "www.", "child.deep.", "private.")) + domain
        else:
            name = f"absent-{index}.unmatched.example"
        queries.append((name, app, False))
    rng.shuffle(rules)
    rng.shuffle(queries)
    return rules, queries


def write_fixture(destination, seed, services, rules, queries, expected, oracle, profile, stats):
    normalized_queries = [None if ambiguous else normalize(name) for name, _, ambiguous in queries]
    destination.mkdir(parents=True, exist_ok=False)
    input_file = destination / "input.tsv"
    expected_file = destination / "expected.tsv"
    with input_file.open("w", encoding="utf-8", newline="\n") as output:
        row(output, SCHEMA, str(seed), str(services), str(len(rules)), str(len(queries)), oracle)
        for rule in rules:
            row(output, "R", ".".join(normalize(rule.domain)), rule.scope, rule.action, rule.category, rule.app,
                "1" if rule.reliable else "0")
        for (raw_name, app, _), labels in zip(queries, normalized_queries):
            row(output, "Q", raw_name, ".".join(labels) if labels else "", app)
    with expected_file.open("w", encoding="utf-8", newline="\n") as output:
        for decision in expected:
            row(output, decision.action, decision.reason, ",".join(decision.rules))
    metadata = {
        "schema": SCHEMA,
        "seed": seed,
        "services": services,
        "rules": len(rules),
        "queries": len(queries),
        "normalization": "Python canonical ASCII; no JVM IDN or production PSL claim",
        "inputSha256": digest(input_file),
        "decisionSha256": digest(expected_file),
        "inputBytes": input_file.stat().st_size,
        "decisionBytes": expected_file.stat().st_size,
        "oracle": oracle,
        "profile": profile,
        "oracleWork": stats,
        "queryDepths": dict(sorted(Counter(len(labels) for labels in normalized_queries if labels).items())),
        "invalidOrAmbiguousQueries": normalized_queries.count(None),
        "outcomes": dict(sorted(Counter(decision.reason for decision in expected).items())),
        "python": platform.python_version(),
    }
    (destination / "metadata.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")


def independent_answers(rules, queries, policy):
    canonical_rules = ((".".join(normalize(rule.domain)), rule) for rule in rules)
    canonical_queries = [(None if ambiguous or not (labels := normalize(name)) else ".".join(labels), app)
                         for name, app, ambiguous in queries]
    return resolve_batch(canonical_rules, canonical_queries, policy)


def export(destination, seed, services, query_count, oracle, profile="baseline"):
    # Reject an expensive linear job before materializing the input.
    max_rules = 2 * services + 7
    if oracle == "linear" and max_rules * (query_count + 16) > LINEAR_BUDGET:
        raise ValueError("linear comparison budget exceeded; choose fewer queries or the join oracle")
    rules, queries = profiled_fixture(seed, services, query_count, profile)
    if len(rules) > 1_000_000:
        raise ValueError("generated rule count exceeds the fixture limit")
    policy = Policy()
    if oracle == "indexed":
        expected = evaluate(SuffixIndex(rules, policy), queries)
        assert_equivalent(expected, evaluate(ReverseTrie(rules, policy), queries))
        stats = None
    else:
        expected, stats = independent_answers(rules, queries, policy)
        assert stats["rulesScanned"] == len(rules) and len(expected) == len(queries)
        stats["matchPairBudget"] = MAX_MATCH_PAIRS
        if oracle == "linear":
            assert_equivalent(expected, evaluate(LinearReference(rules, policy), queries))
    write_fixture(destination, seed, services, rules, queries, expected, oracle, profile, stats)


def export_manual(destination):
    manual = json.loads(MANUAL_CASES.read_text(encoding="utf-8"))
    if manual["schemaVersion"] != 1:
        raise ValueError("unsupported manual case schema")
    destination.mkdir(parents=True, exist_ok=False)
    cases = []
    for case in manual["cases"]:
        identifier = case["id"]
        if not identifier.isascii() or not identifier.replace("-", "").isalnum():
            raise ValueError("invalid manual case ID")
        if case.get("policy"):
            cases.append({"id": identifier, "state": "unsupported", "reason": "non-default JVM policy profile"})
            continue
        rules = [Rule(**rule) for rule in case["rules"]]
        queries = [(case.get("name", "safe.example"), case.get("app"), case.get("ambiguous", False))]
        if case.get("reject"):
            # This answer is unreachable because the corresponding input must be rejected during parsing.
            expected = [Decision("allow", "no_rule")]
            state = "must-reject"
        else:
            action, reason, bases = case["expected"]
            expected = [Decision(action, reason, tuple(bases))]
            assert_equivalent(expected, independent_answers(rules, queries, Policy())[0])
            state = "must-match"
        write_fixture(destination / identifier, 0, 1, rules, queries, expected, "manual", "manual", None)
        cases.append({"id": identifier, "state": state})
    (destination / "cases.json").write_text(json.dumps({
        "schemaVersion": 1, "sourceSha256": digest(MANUAL_CASES),
        "normalization": "Python supplies canonical names; JVM does not qualify raw Unicode",
        "cases": cases,
    }, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--seed", type=int, default=173)
    parser.add_argument("--services", type=int, default=800)
    parser.add_argument("--queries", type=int, default=1000)
    parser.add_argument("--oracle", choices=("linear", "join", "indexed"), default="join")
    parser.add_argument("--profile", choices=PROFILES, default="baseline")
    parser.add_argument("--manual", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.services <= SERVICE_BUDGET or not 1 <= args.queries <= QUERY_BUDGET:
        parser.error(f"services must be 1..{SERVICE_BUDGET}; queries must be 1..{QUERY_BUDGET}")
    try:
        if args.manual:
            export_manual(args.output)
        else:
            export(args.output, args.seed, args.services, args.queries, args.oracle, args.profile)
    except ValueError as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
