"""Family W (worklist search): mapping and checks, at strength 1.

A ``WMapping`` says where each abstract word lives in a program's locals (step 5 of
the plan; here we wrote the programs, so the mapping is known). ``build_run`` turns
a recorded trace into abstract states, adding the ghost state the catalogue needs:

- ``X`` (expanded nodes): a step expands its popped entry when the successor loop
  ran in that step and the step reached the next loop test (a goal found while
  generating successors ends the run instead);
- ``live``: an entry is stale if its stored cost exceeds the node's current cost,
  or if its node was already expanded at a cost no higher than the entry's;
- insertion order: entries pushed in step k carry sequence number k, so "oldest"
  and "newest" are defined for any container, heaps included.

Each check returns a ``Verdict``. Properties are checked exactly as the catalogue
states them; where the wording needed an interpretation, the check's docstring says
which one was used.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Callable

from robocode.property_verification.grid import (
    Cell,
    GridProblem,
    Heuristic,
    costs_from_starts,
    costs_to_goals,
    fewest_moves_from_starts,
)
from robocode.property_verification.recorder import Trace
from robocode.property_verification.verdict import NA, Verdict, fail, ok

EPS = 1e-9


@dataclass(frozen=True)
class WMapping:
    """Where the abstract words live in the program's locals."""

    frontier: str = "frontier"
    parent: str = "parent"
    cost: str | None = None
    node_at: int | None = None
    g_at: int | None = None
    iteration: str = "it"
    budget: str = "max_iters"
    heuristic: Callable[[GridProblem], Heuristic] | None = None


@dataclass(frozen=True)
class Entry:
    """One frontier entry."""

    node: Cell
    g: float | None
    raw: Any
    seq: int


@dataclass
class WState:
    """The abstract state at one checkpoint, plus what happened in the step that
    ended there."""

    frontier: list[Entry]
    parent: dict[Cell, Cell | None]
    cost: dict[Cell, float] | None
    expanded: dict[Cell, float | None]
    at_exit: bool
    values: dict[str, Any]
    popped: list[Entry] = field(default_factory=list)
    expanded_now: Cell | None = None
    changed: set[Cell] = field(default_factory=set)


@dataclass
class WRun:
    """A whole recorded run in abstract terms."""

    problem: GridProblem
    mapping: WMapping
    states: list[WState]
    trace: Trace

    @property
    def final(self) -> WState:
        """The state at exit (or the last one recorded)."""
        return self.states[-1]

    @property
    def loop_states(self) -> list[WState]:
        """States at loop tests, where invariants must hold."""
        return [s for s in self.states if not s.at_exit]

    def steps(self) -> list[tuple[WState, WState]]:
        """Consecutive pairs (before, after) of one loop iteration."""
        return list(zip(self.states, self.states[1:]))


def is_live(entry: Entry, state: WState) -> bool:
    """Catalogue ``live(e)``, extended to programs without a cost table."""
    if state.cost is not None and entry.g is not None:
        current = state.cost.get(entry.node)
        if current is not None and entry.g > current + EPS:
            return False
    if entry.node in state.expanded:
        done_at = state.expanded[entry.node]
        if done_at is None or entry.g is None or done_at <= entry.g + EPS:
            return False
    return True


def live_entries(state: WState) -> list[Entry]:
    """Entries of the frontier that are live in ``state``."""
    return [e for e in state.frontier if is_live(e, state)]


def _entry(raw: Any, mapping: WMapping, seq: int) -> Entry:
    node = raw if mapping.node_at is None else raw[mapping.node_at]
    g = None if mapping.g_at is None else float(raw[mapping.g_at])
    return Entry(tuple(node), g, raw, seq)  # type: ignore[arg-type]


def build_run(trace: Trace, problem: GridProblem, mapping: WMapping) -> WRun:
    """Turn a recorded trace into abstract states with ghost state."""
    states: list[WState] = []
    expanded: dict[Cell, float | None] = {}
    for index, snap in enumerate(trace.snapshots):
        values = snap.values
        raws = list(values.get(mapping.frontier, []))
        parent = dict(values.get(mapping.parent, {}))
        cost = dict(values.get(mapping.cost, {})) if mapping.cost else None
        if not states:
            frontier = [_entry(raw, mapping, 0) for raw in raws]
            states.append(
                WState(frontier, parent, cost, dict(expanded), snap.at_exit, values)
            )
            continue
        prev = states[-1]
        removed = Counter(e.raw for e in prev.frontier) - Counter(raws)
        added = Counter(raws) - Counter(e.raw for e in prev.frontier)
        popped: list[Entry] = []
        kept: list[Entry] = []
        for entry in prev.frontier:  # oldest copies are taken first
            if removed[entry.raw] > 0:
                removed[entry.raw] -= 1
                popped.append(entry)
            else:
                kept.append(entry)
        frontier = kept + [_entry(raw, mapping, index) for raw in added.elements()]
        changed = {
            node
            for node in set(parent) | set(prev.parent)
            if parent.get(node, "absent") != prev.parent.get(node, "absent")
            or (
                cost is not None
                and prev.cost is not None
                and cost.get(node) != prev.cost.get(node)
            )
        }
        expanded_now = popped[0].node if popped and snap.inner_hits > 0 else None
        if expanded_now is not None and not snap.at_exit:
            g = popped[0].g
            if g is None and cost is not None:
                g = cost.get(expanded_now)
            old = expanded.get(expanded_now, math.inf)
            expanded[expanded_now] = g if old is None or g is None else min(old, g)
        states.append(
            WState(
                frontier,
                parent,
                cost,
                dict(expanded),
                snap.at_exit,
                values,
                popped,
                expanded_now,
                changed,
            )
        )
    return WRun(problem, mapping, states, trace)


def _chain(parent: dict[Cell, Cell | None], node: Cell) -> list[Cell] | None:
    """Root-first path along parents, or None on a cycle or a missing parent."""
    path = [node]
    seen = {node}
    while True:
        up = parent.get(path[-1], "missing")
        if up == "missing":
            return None
        if up is None:
            return path[::-1]
        if up in seen:
            return None
        assert isinstance(up, tuple)
        seen.add(up)
        path.append(up)


def _first(states: list[WState], test: Callable[[WState], str | None]) -> Verdict:
    """Fail at the first state for which ``test`` returns a message."""
    for index, state in enumerate(states):
        message = test(state)
        if message:
            return fail(f"checkpoint {index}: {message}")
    return ok()


def _path_cost(problem: GridProblem, path: list[Cell]) -> float | None:
    start_cost = problem.initial_cost(path[0])
    if start_cost is None:
        return None
    total = start_cost
    for a, b in zip(path, path[1:]):
        step = problem.step_cost(a, b)
        if step is None:
            return None
        total += step
    return total


def _heuristic(run: WRun) -> Heuristic | None:
    return run.mapping.heuristic(run.problem) if run.mapping.heuristic else None


def _exhausted(run: WRun) -> bool:
    values = run.final.values
    it, budget = values.get(run.mapping.iteration), values.get(run.mapping.budget)
    return it is not None and budget is not None and it >= budget


# ---------------------------------------------------------------- Layer 0


def l0_termination(run: WRun) -> Verdict:
    """L0.1: the call returned within the harness limits."""
    if run.trace.returned:
        return ok()
    return fail(run.trace.error or "did not return")


def l0_lookahead(run: WRun) -> Verdict:
    """L0.2 for worklist search: a predicted state besides the roots was evaluated.

    Either a non-root node was selected from the frontier (compared by the frontier's
    order and goal-tested), or the search returned a path to a non-root goal it found
    while generating successors. A search that only generated the roots' neighbours
    (a stuck search) compared nothing. Not applicable when no root has a legal move,
    or when a root is already a goal and the search stopped without looking further
    (nothing to decide). A search that looks further anyway still passes.
    """
    roots = run.problem.start_cells
    if not any(run.problem.neighbors(root) for root in roots):
        return NA
    if any(entry.node not in roots for _, _, entry in _selection_steps(run)):
        return ok()
    result = run.trace.result if run.trace.returned else None
    if result and tuple(result[-1]) not in roots:
        return ok()
    if any(run.problem.is_goal(root) for root in roots):
        return NA
    return fail("no predicted state besides the roots was evaluated")


# ---------------------------------------------------------------- Layer 1


def w1_roots(run: WRun) -> Verdict:
    """W1: every start is reached with g <= g0, and has no parent unless its cost
    improved (g < g0). Without a cost table no improvement exists, so a start never
    has a parent."""

    def test(state: WState) -> str | None:
        for start, g0 in run.problem.starts:
            if start not in state.parent:
                return f"start {start} not reached"
            g = None if state.cost is None else state.cost.get(start, math.nan)
            if g is not None and not g <= g0 + EPS:
                return f"start {start} has cost {g} above g0={g0}"
            improved = g is not None and g < g0 - EPS
            if state.parent[start] is not None and not improved:
                return f"start {start} has parent {state.parent[start]} at cost g0"
        return None

    return _first(run.loop_states, test)


def w2_frontier_reached(run: WRun) -> Verdict:
    """W2: the node of every frontier entry is reached."""
    return _first(
        run.loop_states,
        lambda s: next(
            (
                f"frontier node {e.node} not reached"
                for e in s.frontier
                if e.node not in s.parent
            ),
            None,
        ),
    )


def w3_parents_reached(run: WRun) -> Verdict:
    """W3: every non-start reached node has a reached parent."""
    starts = run.problem.start_cells

    def test(state: WState) -> str | None:
        for node, up in state.parent.items():
            if node in starts:
                continue
            if up is None or up not in state.parent:
                return f"{node} has parent {up}, which is not reached"
        return None

    return _first(run.loop_states, test)


def w4_legal_edges(run: WRun) -> Verdict:
    """W4: every non-start node is a legal move from its parent."""
    starts = run.problem.start_cells

    def test(state: WState) -> str | None:
        for node, up in state.parent.items():
            if node in starts or up is None:
                continue
            if run.problem.step_cost(up, node) is None:
                return f"{up} -> {node} is not a legal move"
        return None

    return _first(run.loop_states, test)


def w5_tree(run: WRun) -> Verdict:
    """W5: following parents from any reached node reaches a start, no cycles."""
    starts = run.problem.start_cells

    def test(state: WState) -> str | None:
        for node in state.parent:
            chain = _chain(state.parent, node)
            if chain is None:
                return f"parents of {node} cycle or break"
            if chain[0] not in starts:
                return f"parents of {node} end at {chain[0]}, not a start"
        return None

    return _first(run.loop_states, test)


def w6_costs_consistent(run: WRun) -> Verdict:
    """W6: g(v) >= g(parent) + c(parent, v) for every non-start node."""
    if run.mapping.cost is None:
        return NA
    starts = run.problem.start_cells

    def test(state: WState) -> str | None:
        assert state.cost is not None
        for node, up in state.parent.items():
            if node in starts or up is None:
                continue
            step = run.problem.step_cost(up, node)
            if step is None or node not in state.cost or up not in state.cost:
                continue  # W3/W4 report these
            if state.cost[node] < state.cost[up] + step - EPS:
                bound = state.cost[up] + step
                return f"g({node})={state.cost[node]:.4f} < g({up})+c={bound:.4f}"
        return None

    return _first(run.loop_states, test)


def w7_closure(run: WRun) -> Verdict:
    """W7: expanded nodes have all successors reached; every other reached node has a
    live entry in the frontier."""

    def test(state: WState) -> str | None:
        for node in state.expanded:
            for nxt, _ in run.problem.neighbors(node):
                if nxt not in state.parent:
                    return f"expanded {node} but its successor {nxt} is not reached"
        waiting = {e.node for e in live_entries(state)}
        for node in state.parent:
            if node not in state.expanded and node not in waiting:
                return f"{node} is reached but neither expanded nor waiting"
        return None

    return _first(run.loop_states, test)


def w8_expand_from_frontier(run: WRun) -> Verdict:
    """W8: a step that changes the tree expands the node of a live entry it removed.

    Interpretation: the expanding node is read from the parents written in the step.
    """
    for index, (before, after) in enumerate(run.steps(), start=1):
        if not after.changed:
            continue
        if not after.popped:
            return fail(f"step {index}: tree changed but nothing left the frontier")
        entry = after.popped[0]
        if not is_live(entry, before):
            return fail(f"step {index}: expanded stale entry for {entry.node}")
        writers = {after.parent.get(node) for node in after.changed}
        if writers != {entry.node}:
            return fail(
                f"step {index}: popped {entry.node} but parents set to {writers}"
            )
    return ok()


def w9_sound_result(run: WRun) -> Verdict:
    """W9: a returned path starts at a start, ends at a goal, uses legal moves and
    equals the parent chain of its last node."""
    result = run.trace.result
    if not run.trace.returned or result is None:
        return NA
    path = [tuple(c) for c in result]
    if not path:
        return fail("empty path")
    if path[0] not in run.problem.start_cells:
        return fail(f"path starts at {path[0]}, not a start")
    if not run.problem.is_goal(path[-1]):
        return fail(f"path ends at {path[-1]}, not a goal")
    for a, b in zip(path, path[1:]):
        if run.problem.step_cost(a, b) is None:
            return fail(f"{a} -> {b} is not a legal move")
    if _chain(run.final.parent, path[-1]) != path:
        return fail("path differs from the parent chain of its last node")
    return ok()


def w10_honest_failure(run: WRun) -> Verdict:
    """W10: None only when the frontier has no live entry or the budget ran out."""
    if not run.trace.returned or run.trace.result is not None:
        return NA
    if _exhausted(run) or not live_entries(run.final):
        return ok()
    return fail(
        f"gave up with {len(live_entries(run.final))} live entries and budget left"
    )


def w11_completeness(run: WRun) -> Verdict:
    """W11: if the frontier emptied without a path, no goal is reachable."""
    if not run.trace.returned or run.trace.result is not None or _exhausted(run):
        return NA
    if live_entries(run.final):
        return NA  # W10's failure, not a completeness claim
    reachable = costs_from_starts(run.problem)
    hits = [g for g in run.problem.goals if g in reachable]
    return fail(f"goal {hits[0]} is reachable") if hits else ok()


def w12_progress(run: WRun) -> Verdict:
    """W12: each step removes at most one entry; no node is expanded twice unless its
    cost improved. A second expansion at a cost equal within EPS (float noise, A4) is
    not a violation; one at a higher cost, or without costs, is."""
    for index, (before, after) in enumerate(run.steps(), start=1):
        if len(after.popped) > 1:
            return fail(f"step {index}: {len(after.popped)} entries left the frontier")
        node = after.expanded_now
        if node is None or node not in before.expanded:
            continue
        done_at, g = before.expanded[node], after.popped[0].g
        if done_at is None or g is None or g > done_at + EPS:
            return fail(f"step {index}: {node} expanded again without a cheaper cost")
    return ok()


# ------------------------- Appendix A (optional): A1 variant, A2 plan quality


def _selection_steps(run: WRun) -> list[tuple[int, WState, Entry]]:
    """Steps whose removed entry was live: the entry the search selected."""
    out = []
    for index, (before, after) in enumerate(run.steps(), start=1):
        if after.popped and is_live(after.popped[0], before):
            out.append((index, before, after.popped[0]))
    return out


def _order_check(run: WRun, key: Callable[[Entry], float | None], name: str) -> Verdict:
    steps = _selection_steps(run)
    if not steps:
        return NA
    for index, before, entry in steps:
        chosen = key(entry)
        if chosen is None:
            return NA
        best = min(k for k in (key(e) for e in live_entries(before)) if k is not None)
        if chosen > best + EPS:
            return fail(
                f"step {index}: selected {name}={chosen:.4f}, best was {best:.4f}"
            )
    return ok()


def bfs1_fifo(run: WRun) -> Verdict:
    """BFS1: the selected entry is the oldest live entry."""
    return _order_check(run, lambda e: float(e.seq), "age")


def bfs2_layers(run: WRun) -> Verdict:
    """BFS2: frontier depths are non-decreasing in insertion order and span at most
    two consecutive values."""

    def test(state: WState) -> str | None:
        depths = []
        for entry in sorted(live_entries(state), key=lambda e: e.seq):
            chain = _chain(state.parent, entry.node)
            if chain is None:
                return f"no parent chain for {entry.node}"
            depths.append(len(chain) - 1)
        if any(a > b for a, b in zip(depths, depths[1:])):
            return f"depths out of order: {depths}"
        if depths and max(depths) - min(depths) > 1:
            return f"depths span {min(depths)}..{max(depths)}"
        return None

    return _first(run.loop_states, test)


def bfs3_fewest_moves(run: WRun) -> Verdict:
    """BFS3: a returned path has the fewest moves of any path to a goal."""
    if w9_sound_result(run).status != "pass":
        return NA
    path = run.trace.result
    depth = fewest_moves_from_starts(run.problem)
    best = min(depth[g] for g in run.problem.goals if g in depth)
    return (
        ok()
        if len(path) - 1 == best
        else fail(f"{len(path) - 1} moves, fewest is {best}")
    )


def dfs1_lifo(run: WRun) -> Verdict:
    """DFS1: the selected entry is the newest live entry."""
    return _order_check(run, lambda e: -float(e.seq), "newness")


def ucs1_min_cost(run: WRun) -> Verdict:
    """UCS1: the selected entry has the lowest g among live entries."""
    return _order_check(run, lambda e: e.g, "g")


def _exact_expansions(run: WRun) -> Verdict:
    best = costs_from_starts(run.problem)

    def test(state: WState) -> str | None:
        assert state.cost is not None
        for node in state.expanded:
            if node not in best or node not in state.cost:
                return f"{node} expanded but unreachable by legal moves or uncosted"
            if abs(state.cost[node] - best[node]) > 1e-6:
                got, true = state.cost[node], best[node]
                return f"{node} expanded with g={got:.4f}, true {true:.4f}"
        return None

    return _first(run.loop_states, test)


def ucs2_exact(run: WRun) -> Verdict:
    """UCS2: every expanded node has its exact cost."""
    return NA if run.mapping.cost is None else _exact_expansions(run)


def _optimal_result(run: WRun) -> Verdict:
    if w9_sound_result(run).status != "pass":
        return NA
    cost = _path_cost(run.problem, run.trace.result)
    best = costs_from_starts(run.problem)
    target = min(best[g] for g in run.problem.goals if g in best)
    if cost is not None and cost <= target + 1e-6:
        return ok()
    return fail(f"path costs {cost:.4f}, cheapest is {target:.4f}")


def ucs3_optimal(run: WRun) -> Verdict:
    """UCS3: a returned path is a cheapest path to any goal."""
    return _optimal_result(run)


def _consistency_violation(run: WRun) -> str | None:
    h = _heuristic(run)
    assert h is not None
    problem = run.problem
    for goal in problem.goals:
        if abs(h(goal)) > EPS:
            return f"h({goal})={h(goal):.4f} on a goal"
    for x in range(problem.width):
        for y in range(problem.height):
            if not problem.free((x, y)):
                continue
            for nxt, step in problem.neighbors((x, y)):
                if h((x, y)) > step + h(nxt) + EPS:
                    return (
                        f"h({(x, y)})={h((x, y)):.4f} > c+h({nxt})={step + h(nxt):.4f}"
                    )
    return None


def _admissibility_violation(run: WRun) -> str | None:
    h = _heuristic(run)
    assert h is not None
    for cell, true_cost in costs_to_goals(run.problem).items():
        if h(cell) > true_cost + EPS:
            return f"h({cell})={h(cell):.4f} > true cost {true_cost:.4f}"
    return None


def as0a_consistent(run: WRun) -> Verdict:
    """AS0(a): the heuristic is consistent and zero on goals."""
    if run.mapping.heuristic is None:
        return NA
    message = _consistency_violation(run)
    return fail(message) if message else ok()


def as0b_admissible(run: WRun) -> Verdict:
    """AS0(b): the heuristic is admissible (implied when consistent)."""
    if run.mapping.heuristic is None:
        return NA
    if _consistency_violation(run) is None:
        return ok()
    message = _admissibility_violation(run)
    return fail(message) if message else ok("admissible but not consistent")


def as1_min_f(run: WRun) -> Verdict:
    """AS1: the selected entry has the lowest f = g + h among live entries."""
    h = _heuristic(run)
    if h is None:
        return NA
    return _order_check(run, lambda e: None if e.g is None else e.g + h(e.node), "f")


def as2_monotone_f(run: WRun) -> Verdict:
    """AS2: with a consistent h, f of successive expansions never decreases."""
    h = _heuristic(run)
    if h is None or run.mapping.cost is None or _consistency_violation(run):
        return NA
    last = -math.inf
    for index, _, entry in _selection_steps(run):
        if entry.g is None:
            return NA
        f = entry.g + h(entry.node)
        if f < last - EPS:
            return fail(f"step {index}: f={f:.4f} after {last:.4f}")
        last = f
    return ok()


def as3_exact(run: WRun) -> Verdict:
    """AS3: with a consistent h, every expanded node has its exact cost."""
    if run.mapping.heuristic is None or run.mapping.cost is None:
        return NA
    if _consistency_violation(run):
        return NA
    return _exact_expansions(run)


def as4_optimal(run: WRun) -> Verdict:
    """AS4: a returned path is a cheapest path (the same test as UCS3; AS0 says
    whether a failure comes from the heuristic or from the loop)."""
    if run.mapping.heuristic is None:
        return NA
    return _optimal_result(run)


def gbf1_min_h(run: WRun) -> Verdict:
    """GBF1: the selected entry has the lowest h among live entries."""
    h = _heuristic(run)
    if h is None:
        return NA
    return _order_check(run, lambda e: h(e.node), "h")


CHECKS: dict[str, Callable[[WRun], Verdict]] = {
    "L0.1": l0_termination,
    "L0.2": l0_lookahead,
    "W1": w1_roots,
    "W2": w2_frontier_reached,
    "W3": w3_parents_reached,
    "W4": w4_legal_edges,
    "W5": w5_tree,
    "W6": w6_costs_consistent,
    "W7": w7_closure,
    "W8": w8_expand_from_frontier,
    "W9": w9_sound_result,
    "W10": w10_honest_failure,
    "W11": w11_completeness,
    "W12": w12_progress,
    "BFS1": bfs1_fifo,
    "BFS2": bfs2_layers,
    "BFS3": bfs3_fewest_moves,
    "DFS1": dfs1_lifo,
    "UCS1": ucs1_min_cost,
    "UCS2": ucs2_exact,
    "UCS3": ucs3_optimal,
    "AS0a": as0a_consistent,
    "AS0b": as0b_admissible,
    "AS1": as1_min_f,
    "AS2": as2_monotone_f,
    "AS3": as3_exact,
    "AS4": as4_optimal,
    "GBF1": gbf1_min_h,
}

MUST_HAVE = frozenset(
    {"L0.1", "L0.2", "W1", "W2", "W3", "W4", "W5", "W7", "W8", "W9", "W10"}
)

VARIANT = frozenset({"BFS1", "BFS2", "DFS1", "UCS1", "AS1", "GBF1"})
"""Catalogue Appendix A1: which ordering rule the search follows."""

PLAN_QUALITY = frozenset({"BFS3", "UCS2", "UCS3", "AS0a", "AS0b", "AS2", "AS3", "AS4"})
"""Catalogue Appendix A2: optimality and the steps of its argument."""

OPTIONAL = VARIANT | PLAN_QUALITY
"""Not in the default run (decided 16 Dec 2026): run on request, never scored."""
