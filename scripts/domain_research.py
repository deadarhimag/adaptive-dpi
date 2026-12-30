"""Isolated research model for synthetic domain rules and lookup measurements."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass, field
import hashlib
import json
import os
import platform
import random
import re
import statistics
from time import perf_counter_ns
import tracemalloc
import unicodedata


DEFAULT_CATEGORIES = frozenset({"ads", "trackers", "analytics", "telemetry", "malware", "phishing"})
SCOPES = {"branch": 0, "subdomains": 1, "exact": 2}
ASCII_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
# Synthetic protected zones. The project still needs an agreed PSL and IDN profile.
PROTECTED_ZONES = frozenset({"example", "shared.example"})


def normalize(name):
    if not isinstance(name, str):
        return None
    labels = unicodedata.normalize("NFC", name.lower()).removesuffix(".").split(".")
    if any(not label or len(label) > 63 for label in labels):
        return None
    if all(label.isascii() and label.isdigit() for label in labels):
        return None
    try:
        ascii_labels = []
        for label in labels:
            ascii_label = label.encode("idna").decode("ascii")
            if not ASCII_LABEL.fullmatch(ascii_label):
                return None
            if ascii_label.startswith("xn--") or not label.isascii():
                decoded = ascii_label.encode("ascii").decode("idna")
                if not label.isascii() and decoded != label:
                    return None
            ascii_labels.append(ascii_label)
    except UnicodeError:
        return None
    return tuple(ascii_labels) if len(".".join(ascii_labels)) <= 253 else None


@dataclass(frozen=True)
class Rule:
    domain: str
    scope: str
    action: str = "block"
    category: str | None = None
    app: str | None = None
    reliable: bool = True


@dataclass(frozen=True)
class Policy:
    enabled: bool = True
    categories: frozenset[str] = DEFAULT_CATEGORIES
    apps: dict[str, bool] = field(default_factory=dict)


@dataclass(frozen=True)
class Decision:
    action: str
    reason: str
    rules: tuple[str, ...] = ()


@dataclass(frozen=True)
class ApplicationMode:
    mode: str
    whitelist: frozenset[str] = frozenset()
    blacklist: frozenset[str] = frozenset()

    def selects(self, package):
        if self.mode == "off":
            return False
        if self.mode == "all":
            return True
        if self.mode == "white":
            return package in self.whitelist
        if self.mode == "black":
            return package not in self.blacklist
        raise ValueError("unknown application scope mode")


def application_scope(installed, own_uid, adaptive, filtering):
    """Model the VPN membership of one installed-package snapshot, grouped by Android UID."""
    requested = {}
    packages = {}
    for package, uid in sorted(installed.items()):
        if uid is None or uid == own_uid:
            continue
        flags = adaptive.selects(package), filtering.selects(package)
        requested.setdefault(uid, set()).add(flags)
        packages.setdefault(uid, package)
    accepted = {}
    ambiguous = set()
    for uid, choices in requested.items():
        if len(choices) > 1:
            ambiguous.add(uid)
        common = tuple(all(choice[feature] for choice in choices) for feature in range(2))
        if any(common):
            accepted[uid] = common
    route = "system"
    if accepted:
        route = "full" if any(adaptive for adaptive, _ in accepted.values()) else "dns-only-candidate"
    return {"uids": accepted, "ambiguous": frozenset(ambiguous),
            "allowlist": tuple(sorted(packages[uid] for uid in accepted)), "routes": route}


def compile_rules(rules):
    for rule in rules:
        labels = normalize(rule.domain)
        if not labels or rule.scope not in SCOPES or rule.action not in {"block", "allow"}:
            raise ValueError(f"invalid research rule: {rule}")
        if rule.action == "allow" and (rule.scope == "subdomains" or rule.category is not None):
            raise ValueError("exceptions are exact or branch user rules")
        if rule.category is not None and rule.app is not None:
            raise ValueError("catalogue classifications apply globally")
        if not rule.reliable and rule.category is None:
            raise ValueError("classification confidence is a catalogue property")
        if rule.action == "block" and ".".join(labels) in PROTECTED_ZONES:
            raise ValueError("blocking a protected synthetic zone is prohibited")
        yield labels, rule


def rank(labels, rule):
    if rule.action == "allow":
        level = 4 if rule.app is not None else 3
    elif rule.category is None:
        level = 2 if rule.app is not None else 1
    else:
        level = 0
    return level, len(labels), SCOPES[rule.scope]


def decide(matches, name, app, policy):
    if not policy.enabled or not policy.apps.get(app, True):
        return Decision("allow", "disabled")
    if name is None:
        return Decision("allow", "unknown_or_ambiguous_name")
    best_rank, best = None, []
    for labels, rule in matches:
        if rule.app is not None and rule.app != app:
            continue
        if rule.category is not None and rule.category not in policy.categories:
            continue
        priority = rank(labels, rule)
        if best_rank is None or priority > best_rank:
            best_rank, best = priority, [(labels, rule)]
        elif priority == best_rank:
            best.append((labels, rule))
    if not best:
        return Decision("allow", "no_rule")
    rules = tuple(sorted({".".join(labels) for labels, _ in best}))
    if not all(rule.reliable for _, rule in best) or len({rule.category for _, rule in best}) > 1:
        return Decision("allow", "ambiguous_classification", rules)
    action = best[0][1].action
    return Decision(action, "user_exception" if action == "allow" else "rule", rules)


class LinearReference:
    """Evaluation by the rule's definition, scanning the original rule set."""

    def __init__(self, rules, policy):
        self.rules = list(compile_rules(rules))
        self.policy = policy

    def lookup(self, name, app=None, *, ambiguous=False):
        labels = None if ambiguous else normalize(name)
        matches = []
        if labels and self.policy.enabled and self.policy.apps.get(app, True):
            for base, rule in self.rules:
                exact = labels == base
                descendant = len(labels) > len(base) and labels[-len(base):] == base
                if ((exact and rule.scope in {"exact", "branch"})
                        or (descendant and rule.scope in {"subdomains", "branch"})):
                    matches.append((base, rule))
        return decide(matches, labels, app, self.policy)


class SuffixIndex:
    """Map each complete name to its rules and visit the name's ancestors."""

    def __init__(self, rules, policy):
        self.by_name = defaultdict(list)
        for base, rule in compile_rules(rules):
            self.by_name[base].append(rule)
        self.policy = policy

    def matches(self, labels):
        for offset in range(len(labels)):
            base = labels[offset:]
            for rule in self.by_name.get(base, ()):
                if rule.scope != ("subdomains" if offset == 0 else "exact"):
                    yield base, rule

    def lookup(self, name, app=None, *, ambiguous=False):
        labels = None if ambiguous else normalize(name)
        return decide(self.matches(labels or ()), labels, app, self.policy)


@dataclass
class Node:
    children: dict[str, "Node"] = field(default_factory=dict)
    rules: list[Rule] = field(default_factory=list)


class ReverseTrie:
    """Index each DNS label in reverse order and stop at the first absent branch."""

    def __init__(self, rules, policy):
        self.root = Node()
        self.policy = policy
        for base, rule in compile_rules(rules):
            node = self.root
            for label in reversed(base):
                if label not in node.children:
                    node.children[label] = Node()
                node = node.children[label]
            node.rules.append(rule)

    def matches(self, labels):
        node = self.root
        for depth, label in enumerate(reversed(labels), 1):
            node = node.children.get(label)
            if node is None:
                break
            for rule in node.rules:
                if rule.scope != ("subdomains" if depth == len(labels) else "exact"):
                    yield labels[-depth:], rule

    def lookup(self, name, app=None, *, ambiguous=False):
        labels = None if ambiguous else normalize(name)
        return decide(self.matches(labels or ()), labels, app, self.policy)


MODELS = (LinearReference, SuffixIndex, ReverseTrie)


def fixture(seed, services, query_count):
    if services < 1 or query_count < 1:
        raise ValueError("positive service and query counts required")
    rng = random.Random(seed)
    categories = sorted(DEFAULT_CATEGORIES)
    # Fixed controls always run, independently of the distribution of generated queries.
    rules = [
        Rule("bücher.control.example", "branch", category="analytics"),
        Rule("foo.control.example", "branch"), Rule("safe.foo.control.example", "branch", "allow"),
        Rule("only.control.example", "subdomains"), Rule("exact.control.example", "exact"),
        Rule("check.control.example", "branch", app="app-a"),
    ]
    queries = [
        ("BÜCHER.control.example.", None, False), ("xn--bcher-kva.control.example", None, False),
        ("notfoo.control.example", None, False), ("x.safe.foo.control.example", None, False),
        ("only.control.example", None, False), ("x.only.control.example", None, False),
        ("exact.control.example", None, False), ("x.exact.control.example", None, False),
        ("check.control.example", "app-a", False), ("check.control.example", "app-b", False),
        ("foo.control.example", None, True), ("foo..control.example", None, False),
        ("foo.control.example..", None, False), ("foo.control.example", None, False),
        ("127.0.0.1", None, False), ("straße.control.example", None, False),
    ]
    domains = [(f"component-{index}.group-{rng.randrange(64)}.example", rng.choice(tuple(SCOPES)))
               for index in range(services)]
    for domain, scope in domains:
        rules.append(Rule(domain, scope, category=rng.choice(categories)))
        if rng.randrange(4) == 0:
            rules.append(Rule("privacy." + domain, "branch", "allow", app="app-a"))
    for _ in range(query_count):
        domain, _ = rng.choice(domains)
        name = rng.choice(("", "privacy.", "node.deep.", "different-")) + domain
        if rng.randrange(4) == 0:
            name = name.upper() + "."
        queries.append((name, rng.choice((None, "app-a", "app-b")), rng.randrange(20) == 0))
    rng.shuffle(rules)
    rng.shuffle(queries)
    return rules, queries


def evaluate(model, queries):
    return [model.lookup(name, app, ambiguous=ambiguous) for name, app, ambiguous in queries]


def assert_equivalent(expected, actual):
    if actual != expected:
        first = next((index for index, (left, right) in enumerate(zip(expected, actual)) if left != right),
                     min(len(expected), len(actual)))
        raise ValueError(f"lookup differs from reference at query {first}")


def percentile(sorted_times, percentage):
    index = (len(sorted_times) * percentage + 99) // 100 - 1
    return sorted_times[index]


def benchmark(seed, size, query_count, repeats):
    rules, queries = fixture(seed, size, query_count)
    policy = Policy()
    expected = evaluate(LinearReference(rules, policy), queries)
    output = {model.__name__: {"buildNs": [], "rounds": []} for model in MODELS}
    for model in MODELS:
        assert_equivalent(expected, evaluate(model(rules, policy), queries))
    for repeat in range(repeats):
        offset = repeat % len(MODELS)
        for model in MODELS[offset:] + MODELS[:offset]:
            start = perf_counter_ns()
            instance = model(rules, policy)
            output[model.__name__]["buildNs"].append(perf_counter_ns() - start)
            evaluate(instance, queries)  # One full warm-up over the same query mix.
            sampled, actual = [], []
            for name, app, ambiguous in queries:
                start = perf_counter_ns()
                actual.append(instance.lookup(name, app, ambiguous=ambiguous))
                sampled.append(perf_counter_ns() - start)
            assert_equivalent(expected, actual)
            ordered = sorted(sampled)
            output[model.__name__]["rounds"].append({
                "totalSampledNs": sum(sampled), "medianNs": statistics.median(sampled),
                "p95Ns": percentile(ordered, 95), "queryNs": sampled,
            })
    for model in MODELS:
        tracemalloc.start()
        try:
            memory_sample = model(rules, policy)
            retained, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        del memory_sample
        output[model.__name__].update(allocatedBuildRetainedBytes=retained, allocatedBuildPeakBytes=peak)
    digest = hashlib.sha256(json.dumps([decision.__dict__ for decision in expected], sort_keys=True).encode()).hexdigest()
    fixture_digest = hashlib.sha256(json.dumps(
        {"rules": [rule.__dict__ for rule in rules], "queries": queries}, sort_keys=True
    ).encode()).hexdigest()
    return {"seed": seed, "services": size, "ruleCount": len(rules), "queryCount": len(queries),
            "fixtureSha256": fixture_digest, "decisionSha256": digest,
            "outcomes": dict(Counter(decision.reason for decision in expected)), "models": output}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=int, nargs="+", default=[173, 929])
    parser.add_argument("--sizes", type=int, nargs="+", default=[128, 1024])
    parser.add_argument("--queries", type=int, default=1000)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if min(*args.sizes, args.queries, args.repeats) < 1:
        parser.error("positive sizes, query count and repeat count required")
    print(json.dumps({
        "schemaVersion": 1, "fixtureVersion": 1, "identity": "synthetic_domain_lookup",
        "environment": {"os": platform.platform(), "python": platform.python_version(),
                        "implementation": platform.python_implementation(), "cpuCount": os.cpu_count(),
                        "loadAverageAtStart": os.getloadavg() if hasattr(os, "getloadavg") else None},
        "warmupsPerBuild": 1, "repeats": args.repeats, "requestedQueriesPerSet": args.queries,
        "experiments": [benchmark(seed, size, args.queries, args.repeats) for seed in args.seeds for size in args.sizes],
    }, indent=2))


if __name__ == "__main__":
    main()
