"""Sampling-tree reference programs (RRT, RRT-Connect) and mutants.

Each takes ``(problem, seed, max_iters)`` and returns a list of points or None.
"""

from __future__ import annotations

import random

from robocode.property_verification.plane import (
    PlaneProblem,
    Point,
    dist,
    nearest,
    steer,
)

Path = list[Point] | None


def _chain(nodes: list[Point], parents: list[int], index: int) -> list[Point]:
    path = [index]
    for _ in range(len(nodes)):  # bounded, so a broken parent list cannot hang
        if parents[path[-1]] == -1:
            break
        path.append(parents[path[-1]])
    return [nodes[i] for i in reversed(path)]


def rrt(problem: PlaneProblem, seed: int = 0, max_iters: int = 1500) -> Path:
    """RRT with goal bias; stops when a node lands within the goal radius."""
    rng = random.Random(seed)
    nodes = [problem.start]
    parents = [-1]
    it = 0
    target = problem.start
    while it < max_iters:
        it += 1
        target = (
            problem.goal if rng.random() < problem.goal_bias else problem.sample(rng)
        )
        i = nearest(nodes, target)
        new = steer(nodes[i], target, problem.eta)
        if not (problem.free(new) and problem.edge_free(nodes[i], new)):
            continue
        nodes.append(new)
        parents.append(i)
        if dist(new, problem.goal) <= problem.goal_radius:
            return _chain(nodes, parents, len(nodes) - 1)
    return None


def rrt_variant(
    problem: PlaneProblem,
    seed: int,
    max_iters: int,
    check_edges: bool = True,
    step_scale: float = 1.0,
    random_parent: bool = False,
) -> Path:
    """Shared body of the RRT mutants; each mutant changes one argument."""
    rng = random.Random(seed)
    nodes = [problem.start]
    parents = [-1]
    it = 0
    target = problem.start
    while it < max_iters:
        it += 1
        target = (
            problem.goal if rng.random() < problem.goal_bias else problem.sample(rng)
        )
        i = rng.randrange(len(nodes)) if random_parent else nearest(nodes, target)
        new = steer(nodes[i], target, step_scale * problem.eta)
        if not problem.free(new):
            continue
        if check_edges and not problem.edge_free(nodes[i], new):
            continue
        nodes.append(new)
        parents.append(i)
        if dist(new, problem.goal) <= problem.goal_radius:
            return _chain(nodes, parents, len(nodes) - 1)
    return None


def rrt_no_edge_check(
    problem: PlaneProblem, seed: int = 0, max_iters: int = 1500
) -> Path:
    """Mutant: checks only the new point, not the edge to it."""
    return rrt_variant(problem, seed, max_iters, check_edges=False)


def rrt_long_step(problem: PlaneProblem, seed: int = 0, max_iters: int = 1500) -> Path:
    """Mutant: steps twice as far as the declared step limit."""
    return rrt_variant(problem, seed, max_iters, step_scale=2.0)


def rrt_random_parent(
    problem: PlaneProblem, seed: int = 0, max_iters: int = 1500
) -> Path:
    """Mutant: grows from a random node instead of the nearest one."""
    return rrt_variant(problem, seed, max_iters, random_parent=True)


def connect_body(
    problem: PlaneProblem, seed: int, max_iters: int, wrong_join: bool = False
) -> Path:
    """RRT-Connect body: trees swap roles every pass; the other tree extends towards
    the active tree's new node until blocked, reached or capped."""
    rng = random.Random(seed)
    trees: list[tuple[list[Point], list[int]]] = [
        ([problem.start], [-1]),
        ([problem.goal], [-1]),
    ]
    active = 0
    it = 0
    target = problem.start
    while it < max_iters:
        it += 1
        target = problem.sample(rng)
        nodes, parents = trees[active]
        i = nearest(nodes, target)
        new = steer(nodes[i], target, problem.eta)
        if problem.free(new) and problem.edge_free(nodes[i], new):
            nodes.append(new)
            parents.append(i)
            other_nodes, other_parents = trees[1 - active]
            for _ in range(problem.connect_cap):
                j = nearest(other_nodes, new)
                nxt = steer(other_nodes[j], new, problem.eta)
                if not (problem.free(nxt) and problem.edge_free(other_nodes[j], nxt)):
                    break
                other_nodes.append(nxt)
                other_parents.append(j)
                if nxt == new:
                    mine = _chain(nodes, parents, len(nodes) - 1)
                    theirs = _chain(other_nodes, other_parents, len(other_nodes) - 1)
                    start_side, goal_side = (
                        (mine, theirs) if active == 0 else (theirs, mine)
                    )
                    if wrong_join:
                        return start_side + goal_side[1:]
                    return start_side + goal_side[::-1][1:]
        active = 1 - active
    return None


def rrt_connect(problem: PlaneProblem, seed: int = 0, max_iters: int = 1500) -> Path:
    """RRT-Connect reference."""
    return connect_body(problem, seed, max_iters)


def rrt_connect_wrong_join(
    problem: PlaneProblem, seed: int = 0, max_iters: int = 1500
) -> Path:
    """Mutant: appends the goal tree's chain without reversing it."""
    return connect_body(problem, seed, max_iters, wrong_join=True)
