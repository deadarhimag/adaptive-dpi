from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from catalog_provenance_research import Source, import_fixture


def rule(domain="entry.example", **updates):
    return {"domain": domain, "kind": "rule", "scope": "exact", "rightsReviewed": True,
            "category": "ads", **updates}


def source(name, entries, *, reviewed=True):
    raw = json.dumps(entries).encode()
    pin = Source(name, "synthetic-rev", "fixture-license", reviewed, sha256(raw).hexdigest())
    return pin, raw


class ProvenanceTest(unittest.TestCase):
    def test_duplicate_rules_preserve_all_source_rows_and_order_independence(self):
        first = source("fixture-a", [rule()])
        second = source("fixture-b", [rule("ENTRY.example.")])
        result = import_fixture([first, second])
        self.assertEqual(result, import_fixture([second, first]))
        key, origins = result["rules"][0]
        self.assertEqual(key, ("entry.example", "exact", "ads"))
        self.assertEqual([o.source for o in origins], ["fixture-a", "fixture-b"])
        self.assertEqual([o.row for o in origins], [1, 1])

    def test_source_license_does_not_grant_rights_to_every_entry(self):
        result = import_fixture([source("fixture-a", [rule(rightsReviewed=False)]),
                                 source("fixture-b", [rule()], reviewed=False)])
        self.assertEqual(result["rules"], ())
        self.assertEqual([reason for _, reason in result["review"]], ["unreviewed_provenance"]*2)

    def test_mixed_context_and_unsupported_scope_go_to_review(self):
        result = import_fixture([source("fixture-a", [
            rule("mixed.example", mixed=True), rule("bad.example", scope="path"), rule("valid.example")])])
        self.assertEqual(result["rules"][0][0][0], "valid.example")
        self.assertEqual([reason for _, reason in result["review"]],
                         ["mixed_resource", "unsupported_domain_or_scope"])

    def test_exception_provenance_is_preserved_and_pin_mismatch_fails(self):
        pin, raw = source("fixture-a", [rule(scope="branch"), rule(kind="exception", scope="branch")])
        result = import_fixture([(pin, raw)])
        self.assertEqual(result["exceptions"][0][0], ("entry.example", "branch"))
        self.assertEqual(result["exceptions"][0][1][0].row, 2)
        with self.assertRaises(ValueError):
            import_fixture([(pin, raw+b" ")])
        with self.assertRaises(ValueError):
            import_fixture([(replace(pin, license_id=""), raw)])

    def test_conflicting_classification_requires_review_not_double_labeling(self):
        first = source("fixture-a", [rule()])
        second = source("fixture-b", [rule(category="analytics")])
        result = import_fixture([second, first])
        self.assertEqual(result["rules"], ())
        self.assertEqual([reason for _, reason in result["review"]], ["conflicting_categories"]*2)
        self.assertEqual([pin.identifier for pin in result["sources"]], ["fixture-a", "fixture-b"])

    def test_untyped_rights_and_mixed_flags_are_quarantined(self):
        result = import_fixture([source("fixture-a", [rule()], reviewed="false"),
                                 source("fixture-b", [rule(mixed="unknown")])])
        self.assertEqual(result["rules"], ())
        self.assertEqual([reason for _, reason in result["review"]], ["unreviewed_provenance", "mixed_resource"])
