"""The catalogue validation: every mutant is caught by the properties the catalogue
predicts, references satisfy their variant's properties, and the known differences
between the catalogue as written and the programs stay exactly as reported."""

import random

import pytest

from robocode.property_verification import tree, tree_programs, validate
from robocode.property_verification.grid import random_grid_suite
from robocode.property_verification.plane import (
    PlaneProblem,
    nearest,
    random_plane_suite,
    steer,
)
from robocode.property_verification.recorder import record
from robocode.property_verification.verdict import NA, combine, fail, ok

# Differences between the catalogue and the programs, by program. The first run
# (15 Dec 2026) found three (W1 with several starts, AS4 conditional on an admissible
# h, W12 and float noise); the catalogue was reworded on 16 Dec and none remain. A
# new entry here is a finding to resolve in the catalogue.
KNOWN: dict[str, set[str]] = {}

GRIDS = random_grid_suite(0, 60)
PLANES = random_plane_suite(0, 25)


def _significant(notes):
    keep = ("MISSED", "UNEXPECTED", "REFERENCE FAILS MUST-HAVE")
    return {note.split(";")[0].split(".")[0] for note in notes if note.startswith(keep)}


@pytest.mark.parametrize(
    "program",
    tuple(p for p in validate.ALL_PROGRAMS if p.name != "rrt_random_parent"),
    ids=lambda p: p.name,
)
def test_outcome_matches_catalogue_except_known_findings(program):
    """Mutants are caught as predicted; only the known findings differ."""
    problems = PLANES if program.family == "T" else GRIDS
    tallies = validate.run_program(program, list(problems))
    assert _significant(validate.compare(program, tallies)) == KNOWN.get(
        program.name, set()
    )


def test_references_identify_their_variant():
    """Each reference satisfies its own variant's ordering property."""
    expected = {"bfs": "BFS1", "dfs": "DFS1", "dijkstra": "UCS1", "astar": "AS1"}
    for program in validate.WORKLIST_PROGRAMS:
        if program.name in expected:
            tallies = validate.run_program(program, GRIDS[:20])
            assert tallies[expected[program.name]].counts["fail"] == 0
            assert tallies[expected[program.name]].counts["pass"] > 0


def test_lookahead_separates_choice_from_feasibility_checks():
    """One-step look-ahead passes L0.2; controllers that only check feasibility or
    follow a fixed order fail it on every input where a choice exists."""
    for program in validate.CHOICE_PROGRAMS:
        tallies = validate.run_program(program, GRIDS)
        lookahead = tallies["L0.2"].counts
        if program.name == "one_step_lookahead":
            assert lookahead["fail"] == 0 and lookahead["pass"] > 0
        elif program.control:
            assert lookahead["pass"] == 0 and lookahead["fail"] > 0


def _tree_lookahead(func, problem, seed, **kwargs):
    trace = record(func, problem, seed, **kwargs)
    return tree.l0_lookahead(tree.build_run(trace, problem, tree.TMapping()))


def _rrt_never_adds(problem, seed=0, max_iters=50):
    """Mutant: tries steps but never adds a node, even a clear one."""
    rng = random.Random(seed)
    nodes = [problem.start]
    it = 0
    target = problem.start
    while it < max_iters:
        it += 1
        target = problem.sample(rng)
        i = nearest(nodes, target)
        new = steer(nodes[i], target, problem.eta)
        if not (problem.free(new) and problem.edge_free(nodes[i], new)):
            continue


def test_tree_lookahead_not_applicable_when_every_tried_step_is_blocked():
    """A correct RRT that never grows because every step it tried was blocked has
    nothing to decide: a boxed-in start, or a small budget with unlucky samples."""
    boxed = PlaneProblem(5.0, 5.0, ((0.4, 0.4, 0.5),), (0.0, 0.0), (4.5, 4.5))
    assert _tree_lookahead(tree_programs.rrt, boxed, 0, max_iters=200).status == "na"
    statuses = [
        _tree_lookahead(tree_programs.rrt, problem, seed, max_iters=1).status
        for seed, problem in enumerate(random_plane_suite(0, 60))
    ]
    assert "fail" not in statuses and "na" in statuses


def test_tree_lookahead_fails_when_a_clear_step_is_thrown_away():
    """A loop that tries steps but adds none, although some were clear, fails."""
    for seed, problem in enumerate(PLANES[:5]):
        verdict = _tree_lookahead(_rrt_never_adds, problem, seed)
        assert verdict.status == "fail" and "clear but not added" in verdict.detail


def test_code_verdict_needs_one_pass_and_no_fail():
    """Runs where L0.2 is not applicable are left out of the code's verdict; with no
    applicable run there is no evidence of planning (catalogue, default run step 3)."""
    boxed = PlaneProblem(5.0, 5.0, ((0.4, 0.4, 0.5),), (0.0, 0.0), (4.5, 4.5))
    blocked = _tree_lookahead(tree_programs.rrt, boxed, 0, max_iters=200)
    grown = _tree_lookahead(tree_programs.rrt, PLANES[0], 0)
    assert combine([blocked]).status == "na"
    assert combine([blocked, grown]).status == "pass"
    assert combine([grown, NA, fail("x"), ok()]).status == "fail"
