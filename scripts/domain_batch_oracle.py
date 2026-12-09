"""Independent batch policy oracle for canonical DNS fixtures."""

from bisect import bisect_left
from dataclasses import dataclass

from domain_research import Decision


# Restrict pathological cross products while allowing complete coverage of a large sparse catalogue.
MAX_MATCH_PAIRS = 10_000_000
SCOPE_ORDER = ("exact", "subdomains", "branch")


def policy_channel(rule):
    """Earlier channels take precedence, irrespective of domain depth."""
    if rule.action == "allow" and rule.app is not None:
        return 0
    if rule.action == "allow":
        return 1
    if rule.app is not None:
        return 2
    if rule.category is None:
        return 3
    return 4


@dataclass
class Match:
    precedence: tuple[int, int, int]
    domain: str
    action: str
    category: str | None
    uncertain: bool

    def answer(self):
        if self.uncertain:
            return Decision("allow", "ambiguous_classification", (self.domain,))
        return Decision(self.action, "user_exception" if self.action == "allow" else "rule", (self.domain,))


def resolve_batch(canonical_rules, queries, policy):
    """Compare every rule against a sorted list of whole-label requests.

    Inputs already have canonical ASCII names. This routine neither constructs a rule
    index nor uses a model's rule selection. Every query gets exactly one answer.
    """
    answers, requests = [], []
    for position, (name, app) in enumerate(queries):
        if not policy.enabled or policy.apps.get(app) is False:
            answers.append(Decision("allow", "disabled"))
        elif name is None:
            answers.append(Decision("allow", "unknown_or_ambiguous_name"))
        else:
            answers.append(Decision("allow", "no_rule"))
            offset = 0
            while True:
                requests.append((name[offset:], position, offset == 0))
                separator = name.find(".", offset)
                if separator == -1:
                    break
                offset = separator + 1

    requests.sort()
    bases = [base for base, _, _ in requests]
    winners = {}
    pairs, scanned = 0, 0
    for domain, rule in canonical_rules:
        scanned += 1
        if rule.category is not None and rule.category not in policy.categories:
            continue
        cursor = bisect_left(bases, domain)
        if cursor == len(requests) or bases[cursor] != domain:
            continue
        precedence = (policy_channel(rule), -domain.count("."), SCOPE_ORDER.index(rule.scope))
        while cursor < len(requests) and bases[cursor] == domain:
            _, query, apex = requests[cursor]
            cursor += 1
            pairs += 1
            if pairs > MAX_MATCH_PAIRS:
                raise ValueError("oracle match-pair budget exceeded; split the query set into complete batches")
            if rule.app is not None and rule.app != queries[query][1]:
                continue
            if (rule.scope == "exact" and not apex) or (rule.scope == "subdomains" and apex):
                continue
            winner = winners.get(query)
            if winner is None or precedence < winner.precedence:
                winners[query] = Match(precedence, domain, rule.action, rule.category, not rule.reliable)
            elif precedence == winner.precedence:
                # One query has exactly one ancestor of each depth.
                winner.uncertain |= not rule.reliable or rule.category != winner.category
    for position, match in winners.items():
        answers[position] = match.answer()
    return answers, {"rulesScanned": scanned, "suffixRequests": len(requests), "matchPairs": pairs}
