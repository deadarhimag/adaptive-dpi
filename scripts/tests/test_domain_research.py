from dataclasses import replace
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from domain_research import (
    Decision, LinearReference, MODELS, Policy, Rule, assert_equivalent, evaluate, fixture, normalize,
)
import domain_research as research


class DomainResearchTest(unittest.TestCase):
    def check(self, rules, queries, expected, policy=Policy()):
        for model in MODELS:
            with self.subTest(model=model.__name__):
                self.assertEqual(evaluate(model(rules, policy), queries), expected)

    def test_exact_branch_and_only_subdomains(self):
        self.check(
            [Rule("exact.example", "exact"), Rule("branch.example", "branch"), Rule("only.example", "subdomains")],
            [(name, None, False) for name in ("exact.example", "x.exact.example", "branch.example", "x.branch.example",
                                              "only.example", "a.b.only.example", "notbranch.example")],
            [Decision("block", "rule", ("exact.example",)), Decision("allow", "no_rule"),
             Decision("block", "rule", ("branch.example",)), Decision("block", "rule", ("branch.example",)),
             Decision("allow", "no_rule"), Decision("block", "rule", ("only.example",)), Decision("allow", "no_rule")],
        )

    def test_user_exceptions_precede_blocking_and_follow_scope(self):
        rules = [
            Rule("base.example", "branch", app="browser"),
            Rule("base.example", "branch", category="ads"),
            Rule("strict.open.base.example", "exact", app="browser"),
            Rule("open.base.example", "branch", "allow"),
            Rule("apex.base.example", "exact", "allow", app="browser"),
        ]
        self.check(rules, [(name, app, False) for name, app in (
            ("strict.open.base.example", "browser"), ("apex.base.example", "browser"),
            ("sub.apex.base.example", "browser"), ("apex.base.example", "other"),
        )], [
            Decision("allow", "user_exception", ("open.base.example",)),
            Decision("allow", "user_exception", ("apex.base.example",)),
            Decision("block", "rule", ("base.example",)),
            Decision("block", "rule", ("base.example",)),
        ])

    def test_application_scope_visits_all_sixteen_mode_pairs(self):
        from itertools import product
        from domain_research import ApplicationMode, application_scope
        installed = {"a": 10, "b": 11, "c": 12, "d": 13, "owner": 42}
        adaptive_sets = {"off": set(), "all": set("abcd"), "white": set("ab"), "black": set("acd")}
        filtering_sets = {"off": set(), "all": set("abcd"), "white": set("bc"), "black": set("abd")}
        for left, right in product(adaptive_sets, filtering_sets):
            with self.subTest(adaptive=left, filtering=right):
                result = application_scope(installed, 42,
                    ApplicationMode(left, frozenset("ab"), frozenset("b")),
                    ApplicationMode(right, frozenset("bc"), frozenset("c")))
                expected = adaptive_sets[left] | filtering_sets[right]
                self.assertEqual(set(result["allowlist"]), expected)
                self.assertEqual(result["uids"], {installed[p]: (p in adaptive_sets[left],
                                                                 p in filtering_sets[right]) for p in expected})
                route = "full" if adaptive_sets[left] else "dns-only-candidate" if expected else "system"
                self.assertEqual(result["routes"], route)

    def test_application_scope_never_expands_empty_or_ambiguous_uid(self):
        from domain_research import ApplicationMode, application_scope
        white = ApplicationMode("white", frozenset({"selected", "uninstalled"}), frozenset({"selected"}))
        off = ApplicationMode("off")
        both = {"selected": 10, "unselected": 10, "unknown": None, "self": 42}
        conflict = application_scope(both, 42, white, off)
        self.assertEqual(conflict["ambiguous"], {10})
        self.assertEqual(conflict["routes"], "system")
        self.assertEqual(conflict["allowlist"], ())
        self.assertEqual(application_scope({}, 42, white, off)["allowlist"], ())
        replacement = application_scope({"selected": 12}, 42, white, off)
        self.assertEqual(replacement["uids"], {12: (True, False)})
        self.assertEqual(application_scope({"selected": 12}, 42, ApplicationMode("white"), off)["routes"], "system")
        both_installed = {"selected": 10, "unselected": 11}
        black = ApplicationMode("black", white.whitelist, white.blacklist)
        self.assertEqual(application_scope(both_installed, 42, black, off)["allowlist"], ("unselected",))
        self.assertEqual(application_scope(both_installed, 42, white, off)["allowlist"], ("selected",))

    def test_domain_exception_and_index_update_do_not_change_application_membership(self):
        packages = {"browser": 10, "other": 11, "outside": 12}
        off = research.ApplicationMode("off")
        filtering = research.ApplicationMode("white", frozenset({"browser", "other"}))
        scope = research.application_scope(packages, 42, off, filtering)
        old = [Rule("ads.example", "exact", category="ads")]
        updated = old + [Rule("ads.example", "exact", "allow", app="browser")]
        self.assertNotIn(12, scope["uids"])
        for index in MODELS:
            first, second = index(old, Policy()), index(updated, Policy())
            self.assertEqual(first.lookup("ads.example", "browser").action, "block")
            self.assertEqual(second.lookup("ads.example", "browser").reason, "user_exception")
            self.assertEqual(second.lookup("ads.example", "other").action, "block")
            self.assertEqual(second.lookup(None, "browser").reason, "unknown_or_ambiguous_name")
        self.assertEqual(research.application_scope(packages, 42, off, filtering), scope)

    def test_application_and_global_policy_and_category_defaults(self):
        rules = [
            Rule("ads.example", "branch", category="ads"),
            Rule("disabled.example", "branch", category="crash_reports"),
            Rule("local.disabled.example", "branch"),
            Rule("app.example", "branch", app="known"),
        ]
        queries = [(name, app, False) for name, app in (
            ("ads.example", "disabled"), ("ads.example", None), ("ads.example", "unrecognized"),
            ("disabled.example", None), ("local.disabled.example", "another"), ("app.example", "known"),
            ("app.example", None),
        )]
        expected = [Decision("allow", "disabled"), Decision("block", "rule", ("ads.example",)),
                    Decision("block", "rule", ("ads.example",)), Decision("allow", "no_rule"),
                    Decision("block", "rule", ("local.disabled.example",)),
                    Decision("block", "rule", ("app.example",)), Decision("allow", "no_rule")]
        self.check(rules, queries, expected, Policy(apps={"disabled": False}))
        self.check(rules, queries, [Decision("allow", "disabled")] * len(queries), Policy(enabled=False))

    def test_candidate_respects_identity_and_unresolved_categories(self):
        rules = [
            Rule("conflict.example", "exact", category="ads"),
            Rule("conflict.example", "exact", category="trackers"),
            Rule("mixed.example", "branch", category="analytics", reliable=False),
            Rule("mixed.example", "branch", category="ads"),
        ]
        queries = [("conflict.example", None, False), ("mixed.example", None, False),
                   ("mixed.example", "app-a", True), (None, None, False)]
        self.check(rules, queries, [
            Decision("allow", "ambiguous_classification", ("conflict.example",)),
            Decision("allow", "ambiguous_classification", ("mixed.example",)),
            Decision("allow", "unknown_or_ambiguous_name"), Decision("allow", "unknown_or_ambiguous_name"),
        ])
        self.check(rules, queries[:2], [
            Decision("block", "rule", ("conflict.example",)), Decision("block", "rule", ("mixed.example",)),
        ], Policy(categories=frozenset({"ads"})))

    def test_specificity_then_scope_set_precedence_within_level(self):
        rules = [
            Rule("base.example", "branch", category="ads"),
            Rule("deep.base.example", "branch", category="trackers", reliable=False),
            Rule("deep.base.example", "exact", category="trackers"),
            Rule("deep.base.example", "subdomains", category="ads"),
        ]
        self.check(rules, [("deep.base.example", None, False), ("a.deep.base.example", None, False)], [
            Decision("block", "rule", ("deep.base.example",)), Decision("block", "rule", ("deep.base.example",)),
        ])
        # An app rule at a shallower label wins over a specific global user rule.
        self.check([Rule("a.base.example", "exact"), Rule("base.example", "branch", app="known")],
                   [("a.base.example", "known", False)], [Decision("block", "rule", ("base.example",))])

    def test_case_trailing_dot_punycode_and_nfc_equivalence(self):
        forms = ("BÜCHER.Example.", "xn--bcher-kva.example", "bu\u0308cher.example")
        self.assertEqual({normalize(name) for name in forms}, {("xn--bcher-kva", "example")})
        self.check([Rule(forms[0], "exact")], [(name, None, False) for name in forms],
                   [Decision("block", "rule", ("xn--bcher-kva.example",))] * len(forms))

    def test_bad_names_fail_open_and_protected_zone_rules_are_rejected(self):
        bad = ["", " X.example", "https://x.example", "x..example", "x.example..", "127.0.0.1", "::1",
               "x\u3002example", "xn--bad-.example", "a_b.example", "-x.example", "\u00ad.example",
               "straße.example", "x" * 64 + ".example", ".".join(["x" * 63] * 4)]
        self.check([Rule("host.example", "branch")], [(name, None, False) for name in bad],
                   [Decision("allow", "unknown_or_ambiguous_name")] * len(bad))
        for model in MODELS:
            for rule in (Rule("example", "branch"), Rule("shared.example.", "branch"), Rule("host..example", "exact"),
                         Rule("host.example", "subdomains", "allow"),
                         Rule("host.example", "exact", category="ads", app="a")):
                with self.subTest(model=model.__name__, rule=rule), self.assertRaises(ValueError):
                    model([rule], Policy())

    def test_generated_indexes_agree_on_different_seeds_sizes_and_rule_order(self):
        for seed, size in ((0, 4), (173, 128), (929, 271)):
            rules, queries = fixture(seed, size, 250)
            expected = evaluate(LinearReference(rules, Policy()), queries)
            for model in MODELS:
                with self.subTest(seed=seed, size=size, model=model.__name__):
                    assert_equivalent(expected, evaluate(model(rules, Policy()), queries))
                    assert_equivalent(expected, evaluate(model(reversed(rules), Policy()), queries))

    def test_fixture_generation_is_deterministic_and_seed_is_effective(self):
        self.assertEqual(fixture(173, 64, 100), fixture(173, 64, 100))
        self.assertNotEqual(fixture(173, 64, 100), fixture(174, 64, 100))

    def test_negative_controls_detect_text_suffix_and_ignored_exception(self):
        queries = [("notfoo.example", None, False), ("private.foo.example", None, False)]
        rules = [Rule("foo.example", "branch"), Rule("private.foo.example", "exact", "allow")]
        expected = evaluate(LinearReference(rules, Policy()), queries)
        self.assertEqual(expected, [Decision("allow", "no_rule"),
                                    Decision("allow", "user_exception", ("private.foo.example",))])
        mutants = [
            [Decision("block", "rule", ("foo.example",)) if queries[0][0].endswith(rules[0].domain)
             else expected[0], expected[1]],
            evaluate(LinearReference([rules[0]], Policy()), queries),
        ]
        for index, actual in enumerate(mutants):
            with self.subTest(mutant=index), self.assertRaisesRegex(ValueError, f"query {index}"):
                assert_equivalent(expected, actual)


class DomainPolicyOracleTest(unittest.TestCase):
    def cases(self):
        path = Path(__file__).with_name("domain-policy-cases.json")
        catalog = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(catalog["schemaVersion"], 1)
        by_id = {case["id"]: case for case in catalog["cases"]}
        self.assertEqual(len(by_id), len(catalog["cases"]))
        return by_id

    def verify_case(self, case, model):
        rules = [Rule(**record) for record in case["rules"]]
        options = dict(case.get("policy", {}))
        if "categories" in options:
            options["categories"] = frozenset(options["categories"])
        if case.get("reject"):
            with self.assertRaises(ValueError):
                model(rules, Policy(**options))
            return
        index = model(rules, Policy(**options))
        action, why, domains = case["expected"]
        self.assertEqual(
            index.lookup(case["name"], case.get("app"), ambiguous=case.get("ambiguous", False)),
            Decision(action, why, tuple(domains)),
        )

    def test_requirement_fixtures_verify_each_model_independently(self):
        for key, case in self.cases().items():
            for model in MODELS:
                with self.subTest(case=key, model=model.__name__):
                    self.verify_case(case, model)

    def test_shared_mutations_fail_the_requirement_oracle_for_all_models(self):
        cases = self.cases()
        decide, rank, normalize_name = research.decide, research.rank, research.normalize

        def ignored_global_switch(matches, labels, app, policy):
            return decide(matches, labels, app, replace(policy, enabled=True))

        def exceptions_rank_last(labels, rule):
            level, depth, scope = rank(labels, rule)
            return (-1 if rule.action == "allow" else level), depth, scope

        def skip_case_normalization(name):
            return None if name == "BÜCHER.EXAMPLE." else normalize_name(name)

        mutations = (
            ("decide", ignored_global_switch, "global-off"),
            ("rank", exceptions_rank_last, "exception-over-app-block"),
            ("normalize", skip_case_normalization, "normalization"),
            ("PROTECTED_ZONES", frozenset(), "protected-suffix"),
        )
        for field, replacement, key in mutations:
            with patch.object(research, field, replacement):
                for model in MODELS:
                    with self.subTest(mutation=field, model=model.__name__), self.assertRaises(AssertionError):
                        self.verify_case(cases[key], model)
