import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import domain_batch_oracle as oracle
import domain_research as domain
from domain_jvm_fixture import independent_answers, profiled_fixture


class DomainBatchOracleTest(unittest.TestCase):
    def test_all_profile_queries_agree_with_linear_on_small_catalogues(self):
        for profile in ("baseline", "deep-hit", "shared-miss"):
            rules, queries = profiled_fixture(173, 48, 160, profile)
            answers, work = independent_answers(rules, queries, domain.Policy())
            self.assertEqual(answers, domain.evaluate(domain.LinearReference(rules, domain.Policy()), queries))
            self.assertEqual(len(answers), len(queries))
            self.assertEqual(work["rulesScanned"], len(rules))
            self.assertGreater(work["matchPairs"], 0)

    def test_manual_answers_agree_with_independent_policy_resolution(self):
        data = json.loads(Path(__file__).with_name("domain-policy-cases.json").read_bytes())
        for case in data["cases"]:
            if case.get("reject"):
                continue
            with self.subTest(case=case["id"]):
                policy = domain.Policy(**case.get("policy", {}))
                rules = [domain.Rule(**item) for item in case["rules"]]
                queries = [(case["name"], case.get("app"), case.get("ambiguous", False))]
                action, reason, bases = case["expected"]
                self.assertEqual(independent_answers(rules, queries, policy)[0],
                                 [domain.Decision(action, reason, tuple(bases))])

    def test_common_rank_mutation_is_detected_even_when_both_indexes_and_linear_agree(self):
        rules = [domain.Rule("site.example", "branch", category="ads"),
                 domain.Rule("private.site.example", "exact", "allow")]
        queries = [("private.site.example", None, False)]
        policy = domain.Policy()
        expected = [domain.Decision("allow", "user_exception", ("private.site.example",))]
        unmutated_rank = domain.rank

        def inverted_policy(labels, rule):
            channel, depth, scope = unmutated_rank(labels, rule)
            return -channel, depth, scope

        with patch.object(domain, "rank", side_effect=inverted_policy):
            actual = [domain.evaluate(model(rules, policy), queries) for model in domain.MODELS]
            self.assertEqual(actual[0], actual[1])
            self.assertEqual(actual[1], actual[2])
            self.assertNotEqual(actual[0], expected)
            self.assertEqual(independent_answers(rules, queries, policy)[0], expected)

    def test_join_budget_fails_closed_without_sampling_queries(self):
        rules = [domain.Rule("site.example", "branch", category="ads")]
        queries = [("left.site.example", None, False), ("right.site.example", None, False)]
        with patch.object(oracle, "MAX_MATCH_PAIRS", 1):
            with self.assertRaisesRegex(ValueError, "budget exceeded"):
                independent_answers(rules, queries, domain.Policy())
