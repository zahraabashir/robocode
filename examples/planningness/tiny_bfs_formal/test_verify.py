"""Soundness-oriented examples for the educational proof harness."""

from pathlib import Path
import shutil
import unittest

from verify import Unsupported, build, concrete_trace, solve

SOURCE = Path(__file__).with_name("policy.py").read_text()
Z3 = shutil.which("z3")
CORNER_START = """
(assert (= p_root (cell 0 0)))
(assert (= p_goal (cell 1 1)))
(assert (= p_queue (seq.unit p_root)))
(assert (= p_discovered (store ((as const (Array Cell Bool)) false) p_root true)))
"""


@unittest.skipUnless(Z3, "Z3 executable is required")
class SourceProofTests(unittest.TestCase):
    def query(self, source, obligation, extra=""):
        logic, obligations, views, _ = build(source)
        name, expected, formula = next(
            row for row in obligations if row[0] == obligation
        )
        script = (
            "\n".join(logic.lines)
            + f"\n{extra}\n(assert {formula.text})\n(check-sat)\n"
        )
        actual, response = solve(Z3, script, views)
        return actual, expected, response

    def test_all_original_obligations(self):
        for name, _, _ in build(SOURCE)[1]:
            with self.subTest(obligation=name):
                actual, expected, response = self.query(SOURCE, name)
                self.assertEqual(actual, expected, response)

    def test_lifo_breaks_correspondence_and_actual_trace(self):
        changed = SOURCE.replace("todo.pop(0)", "todo.pop()")
        self.assertEqual(self.query(changed, "06_state_correspondence")[0], "sat")
        good, _ = concrete_trace(SOURCE)
        bad, _ = concrete_trace(changed)
        self.assertEqual(good[1], bad[1])
        self.assertNotEqual(good[2], bad[2])

    def test_wrong_cost_breaks_correspondence(self):
        changed = SOURCE.replace("dist[cur] + 1", "dist[cur] + 2")
        self.assertEqual(self.query(changed, "06_state_correspondence")[0], "sat")

    def test_return_order_is_checked(self):
        changed = SOURCE.replace("return pred, dist", "return dist, pred")
        self.assertEqual(self.query(changed, "08_return_agreement")[0], "sat")

    def test_free_helper_body_is_checked(self):
        changed = SOURCE.replace("c[0] < 2", "c[0] < 3")
        # A reachable initial state beside the grid boundary gives a small witness.
        initial = """
        (assert (= p_root (cell 1 0)))
        (assert (= p_goal (cell 0 1)))
        (assert (= p_queue (seq.unit p_root)))
        (assert (= p_discovered (store ((as const (Array Cell Bool)) false) p_root true)))
        """
        self.assertEqual(
            self.query(changed, "05_invariant_preserved", initial)[0], "sat"
        )

    def test_alias_is_explicitly_unsupported(self):
        changed = SOURCE.replace(
            "        while todo:", "        alias = todo\n        while todo:"
        )
        with self.assertRaisesRegex(Unsupported, "aliases"):
            build(changed)

    def test_unmodeled_operation_is_explicitly_unsupported(self):
        changed = SOURCE.replace(
            "            cur = todo.pop(0)",
            "            todo.reverse()\n            cur = todo.pop(0)",
        )
        with self.assertRaisesRegex(Unsupported, "append"):
            build(changed)

    def test_helper_closure_is_explicitly_unsupported(self):
        changed = SOURCE.replace(
            "return 0 <= c[0]", "return root == start and 0 <= c[0]"
        )
        with self.assertRaisesRegex(Unsupported, "parameter"):
            build(changed)

    def test_helper_cannot_shadow_queue(self):
        changed = SOURCE.replace("def free(c)", "def todo(c)").replace(
            "free(nxt)", "todo(nxt)"
        )
        with self.assertRaisesRegex(Unsupported, "shadowing"):
            build(changed)

    def test_helper_cannot_be_rebound(self):
        changed = SOURCE.replace(
            "        while todo:", "        free = 0\n        while todo:"
        )
        with self.assertRaisesRegex(Unsupported, "shadowing"):
            build(changed)

    def test_parent_read_equality_is_not_silently_false(self):
        changed = SOURCE.replace(
            "                    todo.append(nxt)",
            "                    todo.append(nxt)\n"
            "                    if pred[nxt] == cur:\n"
            "                        todo.append(nxt)",
        )
        self.assertEqual(
            self.query(changed, "05_invariant_preserved", CORNER_START)[0], "sat"
        )

    def test_python_bool_int_equality_is_not_silently_false(self):
        changed = SOURCE.replace(
            "                    todo.append(nxt)",
            "                    todo.append(nxt)\n"
            "                    if 0 == False:\n"
            "                        todo.append(nxt)",
        )
        self.assertEqual(
            self.query(changed, "05_invariant_preserved", CORNER_START)[0], "sat"
        )


if __name__ == "__main__":
    unittest.main()
