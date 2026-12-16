"""The catalogue validation: every mutant is caught by the properties the catalogue
predicts, references satisfy their variant's properties, and the known differences
between the catalogue as written and the programs stay exactly as reported."""

import pytest

from robocode.property_verification import validate
from robocode.property_verification.grid import random_grid_suite
from robocode.property_verification.plane import random_plane_suite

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
    validate.WORKLIST_PROGRAMS
    + tuple(p for p in validate.TREE_PROGRAMS if p.name != "rrt_random_parent"),
    ids=lambda p: p.name,
)
def test_outcome_matches_catalogue_except_known_findings(program):
    """Mutants are caught as predicted; only the known findings differ."""
    problems = GRIDS if program.family == "W" else PLANES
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
