"""Fast checks for the representation bridge and honest result classification.

Actual Nagini proof integration is exercised by compare.py --all-mutations;
these checks do not substitute for running that command.
"""

import unittest

from compare import (HERE, MUTATIONS, check_bridge, classify_nagini,
                     erasure_matches, expected_outcome, source_variant)
from nagini_adapter import annotated_source, erased_source, expected_counterpart


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        self.source = (HERE / "policy.py").read_text()

    def test_annotation_erasure_and_bridge_for_all_variants(self):
        for mutation in MUTATIONS:
            with self.subTest(mutation=mutation):
                annotated = annotated_source(mutation)
                self.assertTrue(erasure_matches(annotated, expected_counterpart(mutation)))
                bridge = check_bridge(source_variant(self.source, mutation), erased_source(annotated))
                self.assertEqual(bridge["status"], "matched")
                self.assertEqual(len(bridge["cases"]), 16)
                self.assertTrue(all(c["original"]["checkpoints"] for c in bridge["cases"]))

    def test_bridge_rejects_a_stale_counterpart(self):
        for mutation in MUTATIONS[1:]:
            with self.subTest(mutation=mutation):
                bridge = check_bridge(source_variant(self.source, mutation), erased_source(annotated_source()))
                self.assertEqual(bridge["status"], "mismatch")

    def test_erasure_check_catches_changed_executable_statement(self):
        changed = annotated_source().replace("dist[cur] + 1", "dist[cur] + 9")
        self.assertFalse(erasure_matches(changed, expected_counterpart()))

    def test_model_cost_and_selection_stay_fixed_in_mutations(self):
        for mutation in MUTATIONS:
            text = annotated_source(mutation)
            self.assertIn("_model_cur = _model_q[0]", text)
            self.assertIn("_model_costs[_model_cur] + 1", text)
            self.assertNotIn("Assume(", text)
            self.assertIn("Invariant(MustTerminate(", text)

    def test_nonproof_outcomes_never_accept(self):
        cases = [
            (0, "Verification successful", False, "verified_counterpart"),
            (1, "Verification successful", False, "error"),
            (1, "Verification failed", False, "verification_failed"),
            (1, "Translation failed", False, "translation_failed"),
            (0, "unknown", False, "error"),
            (0, "Verification successful", True, "timeout"),
        ]
        for code, output, timeout, expected in cases:
            with self.subTest(output=output, code=code, timeout=timeout):
                self.assertEqual(classify_nagini(code, output, timeout), expected)

    def test_unknown_or_unrelated_failure_is_not_a_successful_mutation_test(self):
        custom = {"status": "unproved", "results": [
            {"name": "06_state_correspondence", "expected": "unsat", "actual": "unknown"}]}
        self.assertFalse(expected_outcome("custom", "lifo", custom))
        custom["results"][0]["actual"] = "sat"
        self.assertTrue(expected_outcome("custom", "lifo", custom))
        nagini = {"status": "verification_failed", "failed_assertions": []}
        self.assertFalse(expected_outcome("nagini", "lifo", nagini))
        nagini["failed_assertions"] = ["Assert might fail. Assertion cur == _model_cur might not hold."]
        self.assertTrue(expected_outcome("nagini", "lifo", nagini))


if __name__ == "__main__":
    unittest.main()
