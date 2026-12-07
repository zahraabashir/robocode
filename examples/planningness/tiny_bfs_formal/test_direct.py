"""Source-boundary tests. Real solver checks: direct_verify.py --mutations."""

import ast
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from direct_annotations import Unsupported, audit_annotations, build_annotations
from direct_verify import classify, illustrate, mutations, run

HERE = Path(__file__).resolve().parent


class DirectSourceTests(unittest.TestCase):
    def setUp(self):
        self.source = (HERE / "supported_policy.py").read_text()
        self.mapping = json.loads((HERE / "manual_mapping.json").read_text())

    def test_recovers_actual_source_and_class(self):
        annotated, blocks, provenance, audit = build_annotations(
            self.source, self.mapping
        )
        recovered = "".join(
            line
            for line, p in zip(annotated.splitlines(True), provenance)
            if p is not None
        )
        self.assertEqual(recovered, self.source)
        self.assertIn("class GeneratedApproach:", annotated)
        self.assertTrue(audit["original_ast_and_control_flow_recovered"])
        self.assertEqual(len(blocks), 10)
        self.assertNotIn("Assume(", annotated)
        self.assertIn("Invariant(MustTerminate(", annotated)

    def test_manual_mapping_supports_renamed_variables(self):
        mapping = deepcopy(self.mapping)
        names = {v: "chosen_" + v for v in mapping["roles"].values()}

        class Rename(ast.NodeTransformer):
            def visit_Name(self, node):
                node.id = names.get(node.id, node.id)
                return node

            def visit_arg(self, node):
                node.arg = names.get(node.arg, node.arg)
                return node

        source = ast.unparse(Rename().visit(ast.parse(self.source))) + "\n"
        mapping["roles"] = {k: names[v] for k, v in mapping["roles"].items()}
        annotated, _, _, audit = build_annotations(source, mapping)
        self.assertIn("ToSeq(chosen_todo) == _proof_q", annotated)
        self.assertTrue(audit["original_source_recovered_byte_for_byte"])
        self.assertEqual(
            illustrate(source, mapping)["return"],
            illustrate(self.source, self.mapping)["return"],
        )

    def test_mutations_are_preserved_while_reference_stays_fixed(self):
        baseline_blocks = build_annotations(self.source, self.mapping)[1]
        for kind, source in mutations(self.source, self.mapping).items():
            with self.subTest(kind=kind):
                annotated, blocks, provenance, _ = build_annotations(
                    source, self.mapping
                )
                self.assertEqual(
                    "".join(
                        line
                        for line, p in zip(annotated.splitlines(True), provenance)
                        if p is not None
                    ),
                    source,
                )
                # Actual return/goal comparisons must mention changed source
                # expressions. The four independent reference transitions stay fixed.
                self.assertEqual(
                    [
                        b["code"]
                        for b in blocks
                        if b["purpose"].startswith("Independent reference neighbor")
                    ],
                    [
                        b["code"]
                        for b in baseline_blocks
                        if b["purpose"].startswith("Independent reference neighbor")
                    ],
                )
                self.assertIn("_proof_cur = _proof_q[0]", annotated)
                self.assertIn("_proof_costs[_proof_cur] + 1", annotated)
        wrong_return = mutations(self.source, self.mapping)["wrong_return"]
        self.assertIn(
            "Assert(_proof_agree(dist, pred,",
            build_annotations(wrong_return, self.mapping)[0],
        )
        wrong_goal = mutations(self.source, self.mapping)["wrong_goal"]
        self.assertIn(
            "Assert((cur != target) == (_proof_cur == target))",
            build_annotations(wrong_goal, self.mapping)[0],
        )

    def test_rejects_source_alias_and_external_calls(self):
        bad = [
            self.source.replace(
                "dist: Dict[int, int] = {start: 0}", "dist: Dict[int, int] = pred"
            ),
            self.source.replace("cur = todo[0]", "cur = opaque(todo)"),
            self.source.replace("cur = todo[0]", "cur = todo.pop(0)"),
            self.source.replace("cur == target", "self.goal_test(cur)"),
            self.source + "\nraise RuntimeError('side effect')\n",
        ]
        for source in bad:
            with self.subTest(source=source[-80:]), self.assertRaises(Unsupported):
                build_annotations(source, self.mapping)

    def test_rejects_wrong_or_colliding_manual_mapping(self):
        for role, value in (
            ("parents", "dist"),
            ("frontier", "missing"),
            ("root", "_proof_q"),
            ("goal", "len"),
        ):
            mapping = deepcopy(self.mapping)
            mapping["roles"][role] = value
            with self.subTest(role=role, value=value), self.assertRaises(Unsupported):
                build_annotations(self.source, mapping)

    def test_audit_detects_source_edit_after_insertion(self):
        annotated, blocks, provenance, _ = build_annotations(self.source, self.mapping)
        annotated = annotated.replace("cur = todo[0]", "cur = todo[-1]")
        with self.assertRaisesRegex(Unsupported, "source text was changed"):
            audit_annotations(self.source, annotated, provenance, blocks, self.mapping)

    def test_audit_detects_unrecorded_proof_edit(self):
        annotated, blocks, provenance, _ = build_annotations(self.source, self.mapping)
        annotated = annotated.replace(
            "Requires(0 <= start < 4", "Requires(1 <= start < 4"
        )
        with self.assertRaisesRegex(Unsupported, "recorded template"):
            audit_annotations(self.source, annotated, provenance, blocks, self.mapping)

    def test_audit_rejects_model_write_to_source_even_with_updated_manifest(self):
        annotated, blocks, provenance, _ = build_annotations(self.source, self.mapping)
        old, new = "_proof_q = PSeq(start)", "todo = PSeq(start)"
        annotated = annotated.replace(old, new)
        for block in blocks:
            block["code"] = block["code"].replace(old, new)
        with self.assertRaisesRegex(Unsupported, "writes implementation state"):
            audit_annotations(self.source, annotated, provenance, blocks, self.mapping)

    def test_audit_rejects_model_alias_of_source_container(self):
        annotated, blocks, provenance, _ = build_annotations(self.source, self.mapping)
        old, new = "_proof_q = PSeq(start)", "_proof_q = todo"
        annotated = annotated.replace(old, new)
        for block in blocks:
            block["code"] = block["code"].replace(old, new)
        with self.assertRaisesRegex(Unsupported, "aliases/depends"):
            audit_annotations(self.source, annotated, provenance, blocks, self.mapping)

    def test_audit_rejects_assume(self):
        annotated, blocks, provenance, _ = build_annotations(self.source, self.mapping)
        old, new = "Assert(cur == _proof_cur)", "Assume(cur == _proof_cur)"
        annotated = annotated.replace(old, new)
        for block in blocks:
            block["code"] = block["code"].replace(old, new)
        with self.assertRaisesRegex(Unsupported, "unapproved"):
            audit_annotations(self.source, annotated, provenance, blocks, self.mapping)

    def test_scope_cannot_be_narrowed_even_with_updated_manifest(self):
        annotated, blocks, provenance, _ = build_annotations(self.source, self.mapping)
        old, new = "Requires(0 <= start < 4 and 0 <= target < 4)", "Requires(False)"
        annotated = annotated.replace(old, new)
        for block in blocks:
            block["code"] = block["code"].replace(old, new)
        with self.assertRaisesRegex(Unsupported, "fixed nonempty scope"):
            audit_annotations(self.source, annotated, provenance, blocks, self.mapping)

    def test_negative_controls_have_concrete_differences(self):
        baseline = illustrate(self.source, self.mapping)["return"]
        self.assertEqual(
            baseline, ({0: -1, 2: 0, 1: 0, 3: 2}, {0: 0, 2: 1, 1: 1, 3: 2})
        )
        for kind, source in mutations(self.source, self.mapping).items():
            with self.subTest(kind=kind):
                self.assertNotEqual(
                    illustrate(source, self.mapping)["return"], baseline
                )

    def test_inconclusive_and_bad_exit_never_accept(self):
        self.assertEqual(classify(0, "Verification successful", True), "inconclusive")
        self.assertEqual(classify(1, "Verification successful"), "tool_error")
        self.assertEqual(
            classify(1, "Verification failed: solver returned unknown"), "inconclusive"
        )
        self.assertEqual(classify(1, "Translation failed"), "unsupported")

    def test_unsupported_source_does_not_invoke_nagini_or_leave_stale_translation(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            (output / "translated.vpr").write_text("old successful run")
            with patch(
                "direct_verify.subprocess.run",
                side_effect=AssertionError("must not run backend"),
            ):
                report = run(
                    self.source.replace("cur = todo[0]", "cur = todo.pop(0)"),
                    self.mapping,
                    output,
                    "unsupported",
                    emit=lambda _: None,
                )
            self.assertEqual(report["status"], "unsupported")
            self.assertFalse((output / "translated.vpr").exists())
            self.assertTrue((output / "walkthrough.txt").exists())


if __name__ == "__main__":
    unittest.main()
