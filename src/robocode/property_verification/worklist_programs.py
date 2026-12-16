"""Worklist reference programs and deliberately broken copies (mutants).

The programs are written the way agent code writes them: one function, a ``while``
loop over a frontier, parents in a dict, costs in a dict, stale heap entries skipped,
several start cells and a goal set. Each mutant changes one thing and says what.
Every program takes ``(problem, max_iters)`` and returns a list of cells or None.
"""

# pylint: disable=too-many-locals,too-many-branches

from __future__ import annotations

import heapq
import math
from collections import deque

from robocode.property_verification.grid import (
    DIAGONAL,
    STRAIGHT,
    Cell,
    GridProblem,
    euclidean_heuristic,
    manhattan_heuristic,
)

Path = list[Cell] | None


def _trace_back(parent: dict[Cell, Cell | None], node: Cell) -> list[Cell]:
    path = [node]
    for _ in range(len(parent) + 1):  # bounded, so broken parent maps cannot hang
        up = parent[path[-1]]
        if up is None:
            break
        path.append(up)
    return path[::-1]


# ------------------------------------------------------------------ BFS


def bfs(problem: GridProblem, max_iters: int = 10_000) -> Path:
    """Breadth-first search, goal tested when a node is taken from the queue."""
    frontier = deque(cell for cell, _ in problem.starts)
    parent: dict[Cell, Cell | None] = {cell: None for cell, _ in problem.starts}
    it = 0
    found = None
    while frontier:
        if it >= max_iters:
            return None
        it += 1
        v = frontier.popleft()
        if problem.is_goal(v):
            found = v
            break
        for w, _ in problem.neighbors(v):
            if w not in parent:
                parent[w] = v
                frontier.append(w)
    return None if found is None else _trace_back(parent, found)


def bfs_lifo(problem: GridProblem, max_iters: int = 10_000) -> Path:
    """Mutant: takes the newest queue entry (``pop``) instead of the oldest."""
    frontier = deque(cell for cell, _ in problem.starts)
    parent: dict[Cell, Cell | None] = {cell: None for cell, _ in problem.starts}
    it = 0
    found = None
    while frontier:
        if it >= max_iters:
            return None
        it += 1
        v = frontier.pop()
        if problem.is_goal(v):
            found = v
            break
        for w, _ in problem.neighbors(v):
            if w not in parent:
                parent[w] = v
                frontier.append(w)
    return None if found is None else _trace_back(parent, found)


def bfs_wrong_goal(problem: GridProblem, max_iters: int = 10_000) -> Path:
    """Mutant: also stops at the grid's right edge, as if it were the goal."""
    frontier = deque(cell for cell, _ in problem.starts)
    parent: dict[Cell, Cell | None] = {cell: None for cell, _ in problem.starts}
    it = 0
    found = None
    while frontier:
        if it >= max_iters:
            return None
        it += 1
        v = frontier.popleft()
        if problem.is_goal(v) or v[0] == problem.width - 1:
            found = v
            break
        for w, _ in problem.neighbors(v):
            if w not in parent:
                parent[w] = v
                frontier.append(w)
    return None if found is None else _trace_back(parent, found)


def bfs_wrong_return(problem: GridProblem, max_iters: int = 10_000) -> Path:
    """Mutant: returns the path without its first cell."""
    frontier = deque(cell for cell, _ in problem.starts)
    parent: dict[Cell, Cell | None] = {cell: None for cell, _ in problem.starts}
    it = 0
    found = None
    while frontier:
        if it >= max_iters:
            return None
        it += 1
        v = frontier.popleft()
        if problem.is_goal(v):
            found = v
            break
        for w, _ in problem.neighbors(v):
            if w not in parent:
                parent[w] = v
                frontier.append(w)
    return None if found is None else _trace_back(parent, found)[1:]


def bfs_no_visited(problem: GridProblem, max_iters: int = 200) -> Path:
    """Mutant: no visited check; every neighbour is queued and re-parented."""
    frontier = deque(cell for cell, _ in problem.starts)
    parent: dict[Cell, Cell | None] = {cell: None for cell, _ in problem.starts}
    it = 0
    found = None
    while frontier:
        if it >= max_iters:
            return None
        it += 1
        v = frontier.popleft()
        if problem.is_goal(v):
            found = v
            break
        for w, _ in problem.neighbors(v):
            parent[w] = v
            frontier.append(w)
    return None if found is None else _trace_back(parent, found)


def bfs_wrong_parent(problem: GridProblem, max_iters: int = 10_000) -> Path:
    """Mutant: records the first start as every node's parent."""
    root = problem.starts[0][0]
    frontier = deque(cell for cell, _ in problem.starts)
    parent: dict[Cell, Cell | None] = {cell: None for cell, _ in problem.starts}
    it = 0
    found = None
    while frontier:
        if it >= max_iters:
            return None
        it += 1
        v = frontier.popleft()
        if problem.is_goal(v):
            found = v
            break
        for w, _ in problem.neighbors(v):
            if w not in parent:
                parent[w] = root
                frontier.append(w)
    return None if found is None else _trace_back(parent, found)


# ------------------------------------------------------------------ DFS


def dfs(problem: GridProblem, max_iters: int = 10_000) -> Path:
    """Depth-first search with a stack; nodes are marked when pushed."""
    frontier = [cell for cell, _ in problem.starts]
    parent: dict[Cell, Cell | None] = {cell: None for cell, _ in problem.starts}
    it = 0
    found = None
    while frontier:
        if it >= max_iters:
            return None
        it += 1
        v = frontier.pop()
        if problem.is_goal(v):
            found = v
            break
        for w, _ in problem.neighbors(v):
            if w not in parent:
                parent[w] = v
                frontier.append(w)
    return None if found is None else _trace_back(parent, found)


# ------------------------------------------------------------------ Dijkstra


def dijkstra(problem: GridProblem, max_iters: int = 10_000) -> Path:
    """Uniform-cost search: heap of (g, cell), stale entries skipped, costs improved."""
    frontier: list[tuple[float, Cell]] = []
    cost: dict[Cell, float] = {}
    parent: dict[Cell, Cell | None] = {}
    for cell, g0 in problem.starts:
        cost[cell] = g0
        parent[cell] = None
        heapq.heappush(frontier, (g0, cell))
    it = 0
    found = None
    while frontier:
        if it >= max_iters:
            return None
        it += 1
        g, v = heapq.heappop(frontier)
        if g > cost[v] + 1e-12:
            continue
        if problem.is_goal(v):
            found = v
            break
        for w, step in problem.neighbors(v):
            if g + step < cost.get(w, math.inf):
                cost[w] = g + step
                parent[w] = v
                heapq.heappush(frontier, (g + step, w))
    return None if found is None else _trace_back(parent, found)


def dijkstra_goal_at_generation(problem: GridProblem, max_iters: int = 10_000) -> Path:
    """Mutant (speed shortcut): stops as soon as a goal is generated."""
    frontier: list[tuple[float, Cell]] = []
    cost: dict[Cell, float] = {}
    parent: dict[Cell, Cell | None] = {}
    for cell, g0 in problem.starts:
        cost[cell] = g0
        parent[cell] = None
        heapq.heappush(frontier, (g0, cell))
        if problem.is_goal(cell):
            return [cell]
    it = 0
    found = None
    while frontier:
        if it >= max_iters:
            return None
        it += 1
        g, v = heapq.heappop(frontier)
        if g > cost[v] + 1e-12:
            continue
        for w, step in problem.neighbors(v):
            if g + step < cost.get(w, math.inf):
                cost[w] = g + step
                parent[w] = v
                heapq.heappush(frontier, (g + step, w))
                if problem.is_goal(w):
                    found = w
                    break
        if found is not None:
            break
    return None if found is None else _trace_back(parent, found)


# ------------------------------------------------------------------ A*


def astar(problem: GridProblem, max_iters: int = 10_000) -> Path:
    """A*: heap of (f, g, cell), Euclidean h to the nearest goal, stale entries
    skipped, costs improved (nodes may be re-opened)."""
    h = euclidean_heuristic(problem)
    frontier: list[tuple[float, float, Cell]] = []
    cost: dict[Cell, float] = {}
    parent: dict[Cell, Cell | None] = {}
    for cell, g0 in problem.starts:
        cost[cell] = g0
        parent[cell] = None
        heapq.heappush(frontier, (g0 + h(cell), g0, cell))
    it = 0
    found = None
    while frontier:
        if it >= max_iters:
            return None
        it += 1
        _, g, v = heapq.heappop(frontier)
        if g > cost[v] + 1e-12:
            continue
        if problem.is_goal(v):
            found = v
            break
        for w, step in problem.neighbors(v):
            if g + step < cost.get(w, math.inf):
                cost[w] = g + step
                parent[w] = v
                heapq.heappush(frontier, (g + step + h(w), g + step, w))
    return None if found is None else _trace_back(parent, found)


def astar_closed(problem: GridProblem, max_iters: int = 10_000) -> Path:
    """A* with a closed set: a node is expanded at most once (never re-opened)."""
    h = euclidean_heuristic(problem)
    frontier: list[tuple[float, float, Cell]] = []
    cost: dict[Cell, float] = {}
    parent: dict[Cell, Cell | None] = {}
    closed: set[Cell] = set()
    for cell, g0 in problem.starts:
        cost[cell] = g0
        parent[cell] = None
        heapq.heappush(frontier, (g0 + h(cell), g0, cell))
    it = 0
    found = None
    while frontier:
        if it >= max_iters:
            return None
        it += 1
        _, g, v = heapq.heappop(frontier)
        if v in closed:
            continue
        closed.add(v)
        if problem.is_goal(v):
            found = v
            break
        for w, step in problem.neighbors(v):
            if g + step < cost.get(w, math.inf):
                cost[w] = g + step
                parent[w] = v
                heapq.heappush(frontier, (g + step + h(w), g + step, w))
    return None if found is None else _trace_back(parent, found)


def astar_variant(
    problem: GridProblem,
    max_iters: int,
    weight: float = 1.0,
    manhattan: bool = False,
    h_only: bool = False,
    skip_stale: bool = True,
) -> Path:
    """Shared body of the A* mutants; each mutant changes one argument."""
    base = manhattan_heuristic(problem) if manhattan else euclidean_heuristic(problem)
    frontier: list[tuple[float, float, Cell]] = []
    cost: dict[Cell, float] = {}
    parent: dict[Cell, Cell | None] = {}
    for cell, g0 in problem.starts:
        cost[cell] = g0
        parent[cell] = None
        hval = weight * base(cell)
        heapq.heappush(frontier, (hval if h_only else g0 + hval, g0, cell))
    it = 0
    found = None
    while frontier:
        if it >= max_iters:
            return None
        it += 1
        _, g, v = heapq.heappop(frontier)
        if skip_stale and g > cost[v] + 1e-12:
            continue
        if problem.is_goal(v):
            found = v
            break
        for w, step in problem.neighbors(v):
            if g + step < cost.get(w, math.inf):
                cost[w] = g + step
                parent[w] = v
                hval = weight * base(w)
                heapq.heappush(
                    frontier, (hval if h_only else g + step + hval, g + step, w)
                )
    return None if found is None else _trace_back(parent, found)


def astar_no_stale_skip(problem: GridProblem, max_iters: int = 10_000) -> Path:
    """Mutant: expands stale heap entries again."""
    return astar_variant(problem, max_iters, skip_stale=False)


def astar_inflated(problem: GridProblem, max_iters: int = 10_000) -> Path:
    """Mutant (weighted A*): h multiplied by 2."""
    return astar_variant(problem, max_iters, weight=2.0)


def astar_h_only(problem: GridProblem, max_iters: int = 10_000) -> Path:
    """Mutant: priority is h alone (greedy best-first), costs still tracked."""
    return astar_variant(problem, max_iters, h_only=True)


def astar_manhattan(problem: GridProblem, max_iters: int = 10_000) -> Path:
    """Mutant: city-block h, which overestimates when diagonal moves exist."""
    return astar_variant(problem, max_iters, manhattan=True)


def astar_corner_cut(problem: GridProblem, max_iters: int = 10_000) -> Path:
    """Mutant: generates diagonal moves without checking the two side cells."""
    h = euclidean_heuristic(problem)
    frontier: list[tuple[float, float, Cell]] = []
    cost: dict[Cell, float] = {}
    parent: dict[Cell, Cell | None] = {}
    for cell, g0 in problem.starts:
        cost[cell] = g0
        parent[cell] = None
        heapq.heappush(frontier, (g0 + h(cell), g0, cell))
    moves = STRAIGHT + (DIAGONAL if problem.diagonal else ())
    it = 0
    found = None
    while frontier:
        if it >= max_iters:
            return None
        it += 1
        _, g, v = heapq.heappop(frontier)
        if g > cost[v] + 1e-12:
            continue
        if problem.is_goal(v):
            found = v
            break
        for dx, dy in moves:
            w = (v[0] + dx, v[1] + dy)
            if not problem.free(w):
                continue
            step = math.hypot(dx, dy)
            if g + step < cost.get(w, math.inf):
                cost[w] = g + step
                parent[w] = v
                heapq.heappush(frontier, (g + step + h(w), g + step, w))
    return None if found is None else _trace_back(parent, found)


def astar_gives_up(problem: GridProblem, max_iters: int = 10_000) -> Path:
    """Mutant: returns None once the frontier holds more than 6 entries."""
    h = euclidean_heuristic(problem)
    frontier: list[tuple[float, float, Cell]] = []
    cost: dict[Cell, float] = {}
    parent: dict[Cell, Cell | None] = {}
    for cell, g0 in problem.starts:
        cost[cell] = g0
        parent[cell] = None
        heapq.heappush(frontier, (g0 + h(cell), g0, cell))
    it = 0
    found = None
    while frontier:
        if it >= max_iters:
            return None
        if len(frontier) > 6:
            return None
        it += 1
        _, g, v = heapq.heappop(frontier)
        if g > cost[v] + 1e-12:
            continue
        if problem.is_goal(v):
            found = v
            break
        for w, step in problem.neighbors(v):
            if g + step < cost.get(w, math.inf):
                cost[w] = g + step
                parent[w] = v
                heapq.heappush(frontier, (g + step + h(w), g + step, w))
    return None if found is None else _trace_back(parent, found)


# ------------------------------------------------------------------ Greedy


def greedy(problem: GridProblem, max_iters: int = 10_000) -> Path:
    """Greedy best-first: heap of (h, cell), nodes marked when pushed."""
    h = euclidean_heuristic(problem)
    frontier = [(h(cell), cell) for cell, _ in problem.starts]
    heapq.heapify(frontier)
    parent: dict[Cell, Cell | None] = {cell: None for cell, _ in problem.starts}
    it = 0
    found = None
    while frontier:
        if it >= max_iters:
            return None
        it += 1
        _, v = heapq.heappop(frontier)
        if problem.is_goal(v):
            found = v
            break
        for w, _ in problem.neighbors(v):
            if w not in parent:
                parent[w] = v
                heapq.heappush(frontier, (h(w), w))
    return None if found is None else _trace_back(parent, found)


# ------------------------------------------------------------------ Reactive


def reactive_step(problem: GridProblem) -> Cell | None:
    """A reactive controller: one move towards the nearest goal, no search loop."""
    h = euclidean_heuristic(problem)
    here = problem.starts[0][0]
    options = sorted(problem.neighbors(here), key=lambda move: h(move[0]))
    return options[0][0] if options else None
