"""Synthetic review of provenance and exceptions before catalog import."""

from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json

from domain_research import DEFAULT_CATEGORIES, normalize


@dataclass(frozen=True, order=True)
class Origin:
    source: str
    revision: str
    license_id: str
    row: int


@dataclass(frozen=True)
class Source:
    identifier: str
    revision: str
    license_id: str
    redistribution_reviewed: bool
    payload_sha256: str


def import_fixture(batches):
    """Each batch carries the pinned source and the original synthetic JSON bytes."""
    inputs = {}
    rules = defaultdict(set)
    excluded = defaultdict(set)
    review = []
    for source, payload in batches:
        if not source.identifier or source.identifier in inputs:
            raise ValueError("empty or duplicate source pin")
        inputs[source.identifier] = source
        if not (source.license_id and source.revision and sha256(payload).hexdigest() == source.payload_sha256):
            raise ValueError("source is missing a pinned identity or payload does not match")
        entries = json.loads(payload)
        if not isinstance(entries, list):
            raise ValueError("expected a list of synthetic entries")
        for row, entry in enumerate(entries, 1):
            origin = Origin(source.identifier, source.revision, source.license_id, row)
            if not isinstance(entry, dict):
                raise ValueError("invalid synthetic entry")
            exact = normalize(entry.get("domain", ""))
            if not exact or entry.get("scope") not in ("exact", "branch"):
                review.append((origin, "unsupported_domain_or_scope"))
                continue
            key = (".".join(exact), entry["scope"])
            if source.redistribution_reviewed is not True or entry.get("rightsReviewed") is not True:
                review.append((origin, "unreviewed_provenance"))
            elif entry.get("kind") == "exception":
                excluded[key].add(origin)
            elif entry.get("mixed", False) is not False:
                review.append((origin, "mixed_resource"))
            elif (not isinstance(entry.get("category"), str) or entry["category"] not in DEFAULT_CATEGORIES
                  or entry.get("kind") != "rule"):
                review.append((origin, "classification_not_supported"))
            else:
                rules[(*key, entry["category"])].add(origin)
    categories = defaultdict(set)
    for domain, scope, category in rules:
        categories[(domain, scope)].add(category)
    for key in list(rules):
        if len(categories[key[:2]]) > 1:
            review.extend((origin, "conflicting_categories") for origin in rules.pop(key))
    return {
        "sources": tuple(inputs[key] for key in sorted(inputs)),
        "rules": tuple((key, tuple(sorted(origins))) for key, origins in sorted(rules.items())),
        "exceptions": tuple((key, tuple(sorted(origins))) for key, origins in sorted(excluded.items())),
        "review": tuple(sorted(review)),
    }
