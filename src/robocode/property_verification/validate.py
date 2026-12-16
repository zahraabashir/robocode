"""Run every reference program and mutant on a suite of problems, check every
catalogue property, and compare the outcome with the catalogue's predictions.

Usage::

    python -m robocode.property_verification.validate --out outputs/property_validation

A correct (reference) program failing a property means the property, as written, is
wrong. A mutant failing none of the properties predicted for it means the catalogue
has a gap. Both are reported as findings; neither is fixed here.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

from robocode.property_verification import choice
from robocode.property_verification import choice_programs as cp
from robocode.property_verification import tree, tree_programs, worklist
from robocode.property_verification import worklist_programs as wp
from robocode.property_verification.grid import (
    distance_to_goal,
    euclidean_heuristic,
    manhattan_heuristic,
    random_grid_suite,
    scaled_heuristic,
)
from robocode.property_verification.plane import random_plane_suite
from robocode.property_verification.recorder import record, record_calls
from robocode.property_verification.verdict import Verdict

QUEUE = worklist.WMapping()
HEAP_G = worklist.WMapping(cost="cost", node_at=1, g_at=0)
HEAP_FG = worklist.WMapping(
    cost="cost", node_at=2, g_at=1, heuristic=euclidean_heuristic
)
GREEDY = worklist.WMapping(node_at=1, heuristic=euclidean_heuristic)
SCORER = choice.OMapping(scorer=distance_to_goal)
RRT = tree.TMapping()
CONNECT = tree.TMapping(single=None, trees="trees", active="active")


@dataclass(frozen=True)
class Program:
    """One program under test and what the catalogue predicts for it.

    ``expect_fail`` lists groups; each group must see at least one of its properties
    fail on some input. ``expect_pass`` lists properties that must never fail.
    """

    name: str
    family: str
    func: Callable[..., Any]
    mapping: Any
    reference: bool
    expect_fail: tuple[frozenset[str], ...] = ()
    expect_pass: frozenset[str] = frozenset()
    owner: Callable[..., Any] | None = None
    note: str = ""
    control: bool = False


def _w(name: str, func: Callable[..., Any], mapping: Any, **kwargs: Any) -> Program:
    return Program(name, "W", func, mapping, **kwargs)


def _groups(*groups: str) -> tuple[frozenset[str], ...]:
    return tuple(frozenset(g.split("|")) for g in groups)


WORKLIST_PROGRAMS = (
    _w(
        "bfs",
        wp.bfs,
        QUEUE,
        reference=True,
        expect_pass=frozenset({"BFS1", "BFS2", "BFS3"}),
    ),
    _w("dfs", wp.dfs, QUEUE, reference=True, expect_pass=frozenset({"DFS1"})),
    _w(
        "dijkstra",
        wp.dijkstra,
        HEAP_G,
        reference=True,
        expect_pass=frozenset({"UCS1", "UCS2", "UCS3"}),
    ),
    _w(
        "astar",
        wp.astar,
        HEAP_FG,
        reference=True,
        expect_pass=frozenset({"AS0a", "AS0b", "AS1", "AS2", "AS3", "AS4"}),
    ),
    _w(
        "astar_closed",
        wp.astar_closed,
        HEAP_FG,
        reference=True,
        expect_pass=frozenset({"AS0a", "AS1", "AS4"}),
    ),
    _w("greedy", wp.greedy, GREEDY, reference=True, expect_pass=frozenset({"GBF1"})),
    _w(
        "bfs_lifo",
        wp.bfs_lifo,
        QUEUE,
        reference=False,
        expect_fail=_groups("BFS1", "BFS2", "BFS3"),
        expect_pass=frozenset({"DFS1"}),
    ),
    _w(
        "bfs_wrong_goal",
        wp.bfs_wrong_goal,
        QUEUE,
        reference=False,
        expect_fail=_groups("W9"),
    ),
    _w(
        "bfs_wrong_return",
        wp.bfs_wrong_return,
        QUEUE,
        reference=False,
        expect_fail=_groups("W9"),
    ),
    _w(
        "bfs_no_visited",
        wp.bfs_no_visited,
        QUEUE,
        reference=False,
        expect_fail=_groups("W12"),
    ),
    _w(
        "bfs_wrong_parent",
        wp.bfs_wrong_parent,
        QUEUE,
        reference=False,
        expect_fail=_groups("W4|W5"),
    ),
    _w(
        "astar_no_stale_skip",
        wp.astar_no_stale_skip,
        HEAP_FG,
        reference=False,
        expect_fail=_groups("W12"),
        expect_pass=frozenset({"AS1"}),
        owner=wp.astar_variant,
    ),
    _w(
        "astar_inflated",
        wp.astar_inflated,
        replace(HEAP_FG, heuristic=scaled_heuristic(euclidean_heuristic, 2.0)),
        reference=False,
        expect_fail=_groups("AS0b", "AS4"),
        owner=wp.astar_variant,
    ),
    _w(
        "astar_h_only",
        wp.astar_h_only,
        HEAP_FG,
        reference=False,
        expect_fail=_groups("AS1"),
        expect_pass=frozenset({"GBF1"}),
        owner=wp.astar_variant,
    ),
    _w(
        "astar_manhattan",
        wp.astar_manhattan,
        replace(HEAP_FG, heuristic=manhattan_heuristic),
        reference=False,
        expect_fail=_groups("AS0b"),
        owner=wp.astar_variant,
    ),
    _w(
        "astar_corner_cut",
        wp.astar_corner_cut,
        HEAP_FG,
        reference=False,
        expect_fail=_groups("W4"),
    ),
    _w(
        "astar_gives_up",
        wp.astar_gives_up,
        HEAP_FG,
        reference=False,
        expect_fail=_groups("W10"),
    ),
    _w(
        "dijkstra_goal_at_generation",
        wp.dijkstra_goal_at_generation,
        HEAP_G,
        reference=False,
        expect_fail=_groups("UCS3"),
    ),
)

TREE_PROGRAMS = (
    Program("rrt", "T", tree_programs.rrt, RRT, reference=True),
    Program(
        "rrt_connect",
        "T",
        tree_programs.rrt_connect,
        CONNECT,
        reference=True,
        owner=tree_programs.connect_body,
    ),
    Program(
        "rrt_no_edge_check",
        "T",
        tree_programs.rrt_no_edge_check,
        RRT,
        reference=False,
        expect_fail=_groups("T4"),
        owner=tree_programs.rrt_variant,
    ),
    Program(
        "rrt_long_step",
        "T",
        tree_programs.rrt_long_step,
        RRT,
        reference=False,
        expect_fail=_groups("T6"),
        owner=tree_programs.rrt_variant,
    ),
    Program(
        "rrt_random_parent",
        "T",
        tree_programs.rrt_random_parent,
        RRT,
        reference=False,
        expect_fail=_groups("T8"),
        owner=tree_programs.rrt_variant,
    ),
    Program(
        "rrt_connect_wrong_join",
        "T",
        tree_programs.rrt_connect_wrong_join,
        CONNECT,
        reference=False,
        expect_fail=_groups("T9"),
        owner=tree_programs.connect_body,
    ),
)


def _o(name: str, func: Callable[..., Any], **kwargs: Any) -> Program:
    return Program(name, "O", func, SCORER, **kwargs)


CHOICE_PROGRAMS = (
    _o("one_step_lookahead", cp.one_step_lookahead, reference=True),
    _o("one_step_worst", cp.one_step_worst, reference=False, expect_fail=_groups("O3")),
    _o(
        "one_step_through_walls",
        cp.one_step_through_walls,
        reference=False,
        expect_fail=_groups("O2"),
    ),
    _o(
        "reactive",
        cp.reactive,
        reference=True,
        control=True,
        expect_fail=_groups("L0.2"),
        note="predicts nothing",
    ),
    _o(
        "feasibility_turn",
        cp.feasibility_turn,
        reference=True,
        control=True,
        expect_fail=_groups("L0.2"),
        note="checks whether the next cell is free, compares nothing",
    ),
    _o(
        "fixed_order",
        cp.fixed_order,
        reference=True,
        control=True,
        expect_fail=_groups("L0.2"),
        note="takes the first legal move in a fixed order",
    ),
)

ALL_PROGRAMS = WORKLIST_PROGRAMS + TREE_PROGRAMS + CHOICE_PROGRAMS
FAMILY_CHECKS: dict[str, Any] = {
    "W": worklist.CHECKS,
    "T": tree.CHECKS,
    "O": choice.CHECKS,
}
FAMILY_MUST: dict[str, frozenset[str]] = {
    "W": worklist.MUST_HAVE,
    "T": tree.MUST_HAVE,
    "O": choice.MUST_HAVE,
}


@dataclass
class Tally:
    """Outcomes of one property on one program across the suite."""

    counts: Counter[str] = field(default_factory=Counter)
    first_failure: str = ""

    def add(self, verdict: Verdict, label: str) -> None:
        """Count one verdict; keep the first failure's message."""
        self.counts[verdict.status] += 1
        if verdict.status == "fail" and not self.first_failure:
            self.first_failure = f"{label}: {verdict.detail}"

    @property
    def cell(self) -> str:
        """Short text for the results matrix."""
        fails, passes = self.counts["fail"], self.counts["pass"]
        if fails:
            return f"✗ {fails}/{fails + passes}"
        return "✓" if passes else "–"


def run_program(program: Program, problems: list[Any]) -> dict[str, Tally]:
    """Check every property of the program's family on every problem."""
    checks = FAMILY_CHECKS[program.family]
    tallies = {pid: Tally() for pid in checks}
    for index, problem in enumerate(problems):
        run: Any
        if program.family == "O":
            calls = record_calls(
                program.func, problem, watch={"scorer": program.mapping.scorer}
            )
            run = choice.build_run(calls, problem, program.mapping)
        elif program.family == "W":
            trace = record(program.func, problem, owner=program.owner)
            run = worklist.build_run(trace, problem, program.mapping)
        else:
            trace = record(program.func, problem, index, owner=program.owner)
            run = tree.build_run(trace, problem, program.mapping)
        for pid, check in checks.items():
            tallies[pid].add(check(run), f"input {index}")
    return tallies


def _expected(program: Program) -> frozenset[str]:
    return (
        frozenset().union(*program.expect_fail) if program.expect_fail else frozenset()
    )


def compare(program: Program, tallies: dict[str, Tally]) -> list[str]:
    """Differences between the outcome and the catalogue's predictions."""
    must = FAMILY_MUST[program.family]
    failed = {pid for pid, t in tallies.items() if t.counts["fail"]}
    notes = []
    for group in program.expect_fail:
        if not group & failed:
            notes.append(
                f"MISSED: expected {' or '.join(sorted(group))} to fail; it never did"
            )
    for pid in sorted(program.expect_pass & failed):
        notes.append(
            f"UNEXPECTED: {pid} was expected to hold. {tallies[pid].first_failure}"
        )
    if program.reference and not program.control:
        for pid in sorted((must - program.expect_pass - _expected(program)) & failed):
            notes.append(
                f"REFERENCE FAILS MUST-HAVE {pid}. {tallies[pid].first_failure}"
            )
        nice = failed - must - program.expect_pass
        for pid in sorted(nice):
            kind = (
                "optional: plan quality"
                if pid in worklist.PLAN_QUALITY
                else (
                    "optional: variant" if pid in worklist.VARIANT else "nice-to-have"
                )
            )
            notes.append(
                f"reference fails {pid} ({kind}): {tallies[pid].first_failure}"
            )
    return notes


def _matrix(
    programs: tuple[Program, ...], results: dict[str, dict[str, Tally]], ids: list[str]
) -> str:
    header = "| Program | " + " | ".join(ids) + " |"
    rule = "| --- |" + " --- |" * len(ids)
    rows = []
    for program in programs:
        kind = (
            "control" if program.control else "ref" if program.reference else "mutant"
        )
        cells = " | ".join(results[program.name][pid].cell for pid in ids)
        rows.append(f"| {program.name} ({kind}) | {cells} |")
    return "\n".join([header, rule, *rows])


def main(argv: list[str] | None = None) -> None:
    """Run the validation and write report.md and results.json."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="outputs/property_validation")
    parser.add_argument("--grids", type=int, default=60)
    parser.add_argument("--planes", type=int, default=25)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args(argv)
    grids = random_grid_suite(args.seed, args.grids)
    planes = random_plane_suite(args.seed, args.planes)
    results: dict[str, dict[str, Tally]] = {}
    findings: dict[str, list[str]] = {}
    for program in ALL_PROGRAMS:
        problems: list[Any] = list(planes) if program.family == "T" else list(grids)
        results[program.name] = run_program(program, problems)
        findings[program.name] = compare(program, results[program.name])
        print(f"{program.name}: {len(findings[program.name])} finding(s)", flush=True)
    w_ids = list(worklist.CHECKS)
    w_default = [pid for pid in w_ids if pid not in worklist.OPTIONAL]
    w_variant = [pid for pid in w_ids if pid in worklist.VARIANT]
    w_quality = [pid for pid in w_ids if pid in worklist.PLAN_QUALITY]
    t_ids = list(tree.CHECKS)
    lines = [
        "# Catalogue validation on recorded runs (strength 1)",
        "",
        f"Inputs: {args.grids} random grids, {args.planes} random planes, "
        f"seed {args.seed}.",
        "Controls are correct programs that are not search; they must fail L0.2.",
        "Cells: ✓ held on every input where it applied; "
        "✗ k/n failed on k of the n inputs where it applied; – never applied.",
        "",
        "Default run: Layers 0 and 1. Appendix A checks are optional; the "
        "validation runs them too.",
        "",
        "## Worklist search: Layers 0-1",
        "",
        _matrix(WORKLIST_PROGRAMS, results, w_default),
        "",
        "## Worklist search: Appendix A1, variant (optional)",
        "",
        _matrix(WORKLIST_PROGRAMS, results, w_variant),
        "",
        "## Worklist search: Appendix A2, plan quality (optional)",
        "",
        _matrix(WORKLIST_PROGRAMS, results, w_quality),
        "",
        "## Sampling trees",
        "",
        _matrix(TREE_PROGRAMS, results, t_ids),
        "",
        "## One-step choice and non-search controls",
        "",
        _matrix(CHOICE_PROGRAMS, results, list(choice.CHECKS)),
        "",
        "## Differences from the catalogue's predictions",
        "",
    ]
    for program in ALL_PROGRAMS:
        if findings[program.name]:
            lines.append(f"**{program.name}**")
            lines.extend(f"- {note}" for note in findings[program.name])
            lines.append("")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.md").write_text("\n".join(lines) + "\n")
    (out / "results.json").write_text(
        json.dumps(
            {
                name: {
                    pid: dict(t.counts) | {"first_failure": t.first_failure}
                    for pid, t in tallies.items()
                }
                for name, tallies in results.items()
            },
            indent=2,
        )
        + "\n"
    )
    print(f"Report: {out / 'report.md'}")


if __name__ == "__main__":
    main()
