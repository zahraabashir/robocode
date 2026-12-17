"""Family T (sampling trees: RRT, RRT-Connect): mapping and checks, at strength 1.

A tree is a list of points and an equally long list of parent indices, -1 for the
root. A step's targets are read from the run: the sampled ``target`` for the active
tree, and the active tree's new node for the other tree's connect phase. Which tree
was active in a step is read at the checkpoint before the step, because programs
swap the roles at the end of the loop body.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from robocode.property_verification.plane import (
    PlaneProblem,
    Point,
    dist,
    nearest,
    steer,
)
from robocode.property_verification.recorder import Trace
from robocode.property_verification.verdict import NA, Verdict, fail, ok

EPS = 1e-9

Tree = tuple[list[Point], list[int]]


@dataclass(frozen=True)
class TMapping:
    """Where the trees and targets live in the program's locals."""

    single: tuple[str, str] | None = ("nodes", "parents")
    trees: str | None = None
    target: str = "target"
    active: str | None = None
    iteration: str = "it"
    budget: str = "max_iters"

    @property
    def connect(self) -> bool:
        """Two trees (RRT-Connect)."""
        return self.trees is not None


@dataclass
class TState:
    """Trees at one checkpoint."""

    trees: list[Tree]
    values: dict[str, Any]
    at_exit: bool


@dataclass
class TRun:
    """A whole recorded run in abstract terms."""

    problem: PlaneProblem
    mapping: TMapping
    states: list[TState]
    trace: Trace

    def steps(self) -> list[tuple[TState, TState]]:
        """Consecutive pairs (before, after)."""
        return list(zip(self.states, self.states[1:]))


def build_run(trace: Trace, problem: PlaneProblem, mapping: TMapping) -> TRun:
    """Read the trees out of every snapshot."""
    states = []
    for snap in trace.snapshots:
        values = snap.values
        if mapping.trees is not None:
            trees = [(list(n), list(p)) for n, p in values.get(mapping.trees, [])]
        else:
            assert mapping.single is not None
            trees = [
                (
                    list(values.get(mapping.single[0], [])),
                    list(values.get(mapping.single[1], [])),
                )
            ]
        states.append(TState(trees, values, snap.at_exit))
    return TRun(problem, mapping, states, trace)


def _chain(tree: Tree, index: int) -> list[Point] | None:
    nodes, parents = tree
    path, seen = [index], {index}
    while parents[path[-1]] != -1:
        up = parents[path[-1]]
        if not 0 <= up < len(nodes) or up in seen:
            return None
        seen.add(up)
        path.append(up)
    return [nodes[i] for i in reversed(path)]


def _all_states(run: TRun, test: Callable[[TState], str | None]) -> Verdict:
    for index, state in enumerate(run.states):
        message = test(state)
        if message:
            return fail(f"checkpoint {index}: {message}")
    return ok()


@dataclass(frozen=True)
class _Added:
    """A node added in one step, with the target it was steered towards."""

    tree: int
    index: int
    target: Point | None
    step: int


def _added_nodes(run: TRun) -> list[_Added]:
    out = []
    for step, (before, after) in enumerate(run.steps(), start=1):
        target = after.values.get(run.mapping.target)
        active = before.values.get(run.mapping.active, 0) if run.mapping.active else 0
        active_new: Point | None = None
        for tree_id in (active, 1 - active) if run.mapping.connect else (0,):
            nodes = after.trees[tree_id][0]
            first = len(before.trees[tree_id][0])
            for index in range(first, len(nodes)):
                if tree_id == active:
                    out.append(
                        _Added(tree_id, index, tuple(target) if target else None, step)
                    )
                    active_new = nodes[index]
                else:
                    out.append(_Added(tree_id, index, active_new, step))
    return out


def _exhausted(run: TRun) -> bool:
    values = run.states[-1].values if run.states else {}
    it, budget = values.get(run.mapping.iteration), values.get(run.mapping.budget)
    return it is not None and budget is not None and it >= budget


# ---------------------------------------------------------------- Layer 0


def l0_termination(run: TRun) -> Verdict:
    """L0.1: the call returned within the harness limits."""
    return ok() if run.trace.returned else fail(run.trace.error or "did not return")


def l0_lookahead(run: TRun) -> Verdict:
    """L0.2: some node besides the roots is reached.

    Not applicable when there was nothing to decide: the start is already in the
    goal region, or every step the loop tried from the roots was blocked (a boxed-in
    start, or every sample so far led into an obstacle). A tried step is the steer
    from the active tree's nearest root towards that iteration's target, judged by
    the policy's own checks (A3). A clear step that was thrown away fails, and so
    does a loop that tried no step at all.
    """
    if run.states and any(len(nodes) > 1 for nodes, _ in run.states[-1].trees):
        return ok()
    problem = run.problem
    if dist(problem.start, problem.goal) <= problem.goal_radius:
        return NA
    tried = 0
    for step, (before, after) in enumerate(run.steps(), start=1):
        it_before = before.values.get(run.mapping.iteration)
        if it_before is not None and it_before == after.values.get(
            run.mapping.iteration
        ):
            continue  # no iteration between these checkpoints
        target = after.values.get(run.mapping.target)
        if target is None:
            return fail(f"step {step}: no target recorded")
        active = before.values.get(run.mapping.active, 0) if run.mapping.active else 0
        roots = before.trees[active][0]
        if not roots:
            return fail(f"step {step}: tree {active} is empty")
        root = roots[nearest(roots, tuple(target))]
        new = steer(root, tuple(target), problem.eta)
        if problem.free(new) and problem.edge_free(root, new):
            return fail(f"step {step}: the step to {new} was clear but not added")
        tried += 1
    if not tried:
        return fail("no node besides the roots was added, and no step was tried")
    return NA


# ---------------------------------------------------------------- Layer 1


def t1_roots(run: TRun) -> Verdict:
    """T1: tree 0 is rooted at the start; for Connect, tree 1 at the goal."""
    roots = [run.problem.start, run.problem.goal]

    def test(state: TState) -> str | None:
        for tree_id, (nodes, parents) in enumerate(state.trees):
            if not nodes or tuple(nodes[0]) != roots[tree_id] or parents[0] != -1:
                return f"tree {tree_id} is not rooted at {roots[tree_id]}"
        return None

    return _all_states(run, test)


def t2_tree(run: TRun) -> Verdict:
    """T2: every non-root node has one parent inserted earlier."""

    def test(state: TState) -> str | None:
        for tree_id, (nodes, parents) in enumerate(state.trees):
            if len(nodes) != len(parents):
                return f"tree {tree_id}: {len(nodes)} nodes but {len(parents)} parents"
            for index in range(1, len(nodes)):
                if not 0 <= parents[index] < index:
                    return f"tree {tree_id}: node {index} has parent {parents[index]}"
        return None

    return _all_states(run, test)


def _new_items(run: TRun) -> list[tuple[int, int, int, Point, int]]:
    """Every (checkpoint, tree, index, node, parent) added since the checkpoint before.

    Nodes and edges already present cannot change unless T5 fails, so checking each
    one when it is added covers every checkpoint.
    """
    out = []
    sizes: list[int] = []
    for checkpoint, state in enumerate(run.states):
        for tree_id, (nodes, parents) in enumerate(state.trees):
            first = sizes[tree_id] if tree_id < len(sizes) else 0
            for index in range(first, len(nodes)):
                up = parents[index] if index < len(parents) else -2
                x, y = nodes[index]
                out.append((checkpoint, tree_id, index, (x, y), up))
        sizes = [len(nodes) for nodes, _ in state.trees]
    return out


def t3_valid_nodes(run: TRun) -> Verdict:
    """T3: every node is in bounds and free."""
    for checkpoint, tree_id, _, node, _ in _new_items(run):
        if not run.problem.free(node):
            return fail(
                f"checkpoint {checkpoint}: tree {tree_id}: node {node} is not free"
            )
    return ok()


def t4_valid_edges(run: TRun) -> Verdict:
    """T4: every edge passes the edge check."""
    for checkpoint, tree_id, index, node, up in _new_items(run):
        nodes = run.states[checkpoint].trees[tree_id][0]
        if (
            index > 0
            and 0 <= up < len(nodes)
            and not run.problem.edge_free(nodes[up], node)
        ):
            return fail(
                f"checkpoint {checkpoint}: tree {tree_id}: "
                f"edge {up}->{index} crosses an obstacle"
            )
    return ok()


def t5_grow_only(run: TRun) -> Verdict:
    """T5: nodes are never removed or moved."""
    for step, (before, after) in enumerate(run.steps(), start=1):
        for tree_id, (nodes, parents) in enumerate(before.trees):
            new_nodes, new_parents = after.trees[tree_id]
            if (
                new_nodes[: len(nodes)] != nodes
                or new_parents[: len(parents)] != parents
            ):
                return fail(f"step {step}: tree {tree_id} lost or changed nodes")
    return ok()


def t6_step_bound(run: TRun) -> Verdict:
    """T6: every added node is within eta of its parent."""
    final = run.states[-1].trees if run.states else []
    for added in _added_nodes(run):
        nodes, parents = final[added.tree]
        d = dist(nodes[parents[added.index]], nodes[added.index])
        if d > run.problem.eta + EPS:
            return fail(
                f"step {added.step}: step length {d:.4f} > eta {run.problem.eta}"
            )
    return ok()


def t7_steering(run: TRun) -> Verdict:
    """T7: an added node is the steer from its parent towards its target."""
    final = run.states[-1].trees if run.states else []
    for added in _added_nodes(run):
        if added.target is None:
            continue  # C1 reports connect-phase nodes without an active new node
        nodes, parents = final[added.tree]
        expected = steer(nodes[parents[added.index]], added.target, run.problem.eta)
        if dist(expected, nodes[added.index]) > 1e-9:
            return fail(
                f"step {added.step}: node {nodes[added.index]} "
                f"is not steer(...)={expected}"
            )
    return ok()


def t8_nearest_parent(run: TRun) -> Verdict:
    """T8: the parent is a node nearest to the target among those already there."""
    final = run.states[-1].trees if run.states else []
    for added in _added_nodes(run):
        if added.target is None:
            continue
        nodes, parents = final[added.tree]
        earlier = nodes[: added.index]
        best = dist(earlier[nearest(earlier, added.target)], added.target)
        chosen = dist(nodes[parents[added.index]], added.target)
        if chosen > best + EPS:
            return fail(
                f"step {added.step}: parent at {chosen:.4f}, nearest at {best:.4f}"
            )
    return ok()


def t9_sound_result(run: TRun) -> Verdict:
    """T9: a returned path is the parent chain (joined chains for Connect), starts at
    the start, ends at the goal and has checked edges."""
    result = run.trace.result
    if not run.trace.returned or result is None:
        return NA
    path = [tuple(p) for p in result]
    problem = run.problem
    if not path or path[0] != problem.start:
        return fail("path does not start at the start")
    for a, b in zip(path, path[1:]):
        if not problem.edge_free(a, b):
            return fail(f"path edge {a}->{b} crosses an obstacle")
    trees = run.states[-1].trees
    if not run.mapping.connect:
        if dist(path[-1], problem.goal) > problem.goal_radius + EPS:
            return fail("path does not end within the goal radius")
        nodes = [tuple(n) for n in trees[0][0]]
        index = (
            len(nodes) - 1 - nodes[::-1].index(path[-1]) if path[-1] in nodes else -1
        )
        if index < 0 or _chain(trees[0], index) != path:
            return fail("path is not the parent chain of its last node")
        return ok()
    if path[-1] != problem.goal:
        return fail("path does not end at the goal")
    for k, point in enumerate(path):
        left = [i for i, n in enumerate(trees[0][0]) if tuple(n) == point]
        right = [i for i, n in enumerate(trees[1][0]) if tuple(n) == point]
        for i in left:
            for j in right:
                head, tail = _chain(trees[0], i), _chain(trees[1], j)
                if (
                    head == path[: k + 1]
                    and tail is not None
                    and tail[::-1] == path[k:]
                ):
                    return ok()
    return fail("path is not the two trees' chains joined where they meet")


def t10_honest_failure(run: TRun) -> Verdict:
    """T10: None only when the budget ran out."""
    if not run.trace.returned or run.trace.result is not None:
        return NA
    return ok() if _exhausted(run) else fail("gave up with budget left")


def c1_connect_phase(run: TRun) -> Verdict:
    """C1: after the active tree grows, the other tree extends towards the new node
    until blocked, reached, or capped."""
    if not run.mapping.connect:
        return NA
    problem = run.problem
    for step, (before, after) in enumerate(run.steps(), start=1):
        active = before.values.get(run.mapping.active or "", 0)
        grown = len(after.trees[active][0]) - len(before.trees[active][0])
        nodes = after.trees[1 - active][0]
        extended = len(nodes) - len(before.trees[1 - active][0])
        if grown == 0:
            if extended:
                return fail(
                    f"step {step}: other tree grew although the active one did not"
                )
            continue
        new = after.trees[active][0][-1]
        if extended and tuple(nodes[-1]) == tuple(new):
            continue  # reached
        if extended >= problem.connect_cap:
            continue  # capped
        j = nearest(nodes, new)
        nxt = steer(nodes[j], new, problem.eta)
        if problem.free(nxt) and problem.edge_free(nodes[j], nxt):
            return fail(
                f"step {step}: connect phase stopped though the next step was free"
            )
    return ok()


def c2_meeting(run: TRun) -> Verdict:
    """C2: the search succeeds exactly when the trees meet."""
    if not run.mapping.connect:
        return NA
    for step, (before, after) in enumerate(run.steps(), start=1):
        active = before.values.get(run.mapping.active or "", 0)
        met = (
            len(after.trees[active][0]) > len(before.trees[active][0])
            and len(after.trees[1 - active][0]) > len(before.trees[1 - active][0])
            and tuple(after.trees[1 - active][0][-1])
            == tuple(after.trees[active][0][-1])
        )
        if met and not after.at_exit:
            return fail(f"step {step}: trees met but the search went on")
        if after.at_exit and run.trace.result is not None and not met:
            return fail(
                "returned a path although the trees did not meet in the last step"
            )
    return ok()


CHECKS: dict[str, Callable[[TRun], Verdict]] = {
    "L0.1": l0_termination,
    "L0.2": l0_lookahead,
    "T1": t1_roots,
    "T2": t2_tree,
    "T3": t3_valid_nodes,
    "T4": t4_valid_edges,
    "T5": t5_grow_only,
    "T6": t6_step_bound,
    "T7": t7_steering,
    "T8": t8_nearest_parent,
    "T9": t9_sound_result,
    "T10": t10_honest_failure,
    "C1": c1_connect_phase,
    "C2": c2_meeting,
}

MUST_HAVE = frozenset({"L0.1", "L0.2", "T1", "T2", "T3", "T4", "T5", "T9", "T10"})
