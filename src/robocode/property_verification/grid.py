"""Grid problems: the world model the worklist reference programs search in.

A problem has several start cells, each with an initial cost, and a set of goal
cells, because real agent A* loops start from several "connector" cells and stop at
any of several goal cells. Moves are 4- or 8-connected; a diagonal move needs both
side cells free (no corner cutting). Step costs are the move lengths, 1 and sqrt(2).
"""

from __future__ import annotations

import heapq
import math
import random
from collections import deque
from dataclasses import dataclass
from typing import Callable, Iterable

Cell = tuple[int, int]
Heuristic = Callable[[Cell], float]

STRAIGHT = ((1, 0), (-1, 0), (0, 1), (0, -1))
DIAGONAL = ((1, 1), (1, -1), (-1, 1), (-1, -1))


@dataclass(frozen=True)
class GridProblem:
    """A grid search problem in the policy's own model (catalogue assumption A3)."""

    width: int
    height: int
    blocked: frozenset[Cell]
    starts: tuple[tuple[Cell, float], ...]
    goals: frozenset[Cell]
    diagonal: bool = True

    def free(self, cell: Cell) -> bool:
        """Inside the grid and not blocked."""
        return (
            0 <= cell[0] < self.width
            and 0 <= cell[1] < self.height
            and cell not in self.blocked
        )

    def neighbors(self, cell: Cell) -> list[tuple[Cell, float]]:
        """Legal moves from ``cell`` with their step costs (Succ in the
        catalogue)."""
        out = []
        moves = STRAIGHT + (DIAGONAL if self.diagonal else ())
        for dx, dy in moves:
            nxt = (cell[0] + dx, cell[1] + dy)
            if not self.free(nxt):
                continue
            if (
                dx
                and dy
                and not (
                    self.free((cell[0] + dx, cell[1]))
                    and self.free((cell[0], cell[1] + dy))
                )
            ):
                continue
            out.append((nxt, math.hypot(dx, dy)))
        return out

    def step_cost(self, src: Cell, dst: Cell) -> float | None:
        """Cost of the legal move src -> dst, or None if it is not a legal move."""
        for nxt, cost in self.neighbors(src):
            if nxt == dst:
                return cost
        return None

    def is_goal(self, cell: Cell) -> bool:
        """Goal test."""
        return cell in self.goals

    @property
    def start_cells(self) -> frozenset[Cell]:
        """The start cells, without their initial costs."""
        return frozenset(cell for cell, _ in self.starts)

    def initial_cost(self, cell: Cell) -> float | None:
        """g0 of a start cell, or None for other cells."""
        for start, cost in self.starts:
            if start == cell:
                return cost
        return None


def shortest_costs(
    problem: GridProblem, sources: Iterable[tuple[Cell, float]]
) -> dict[Cell, float]:
    """Multi-source Dijkstra: cheapest cost from any source (plus its offset)."""
    best: dict[Cell, float] = {}
    heap: list[tuple[float, Cell]] = []
    for cell, offset in sources:
        if offset < best.get(cell, math.inf):
            best[cell] = offset
            heapq.heappush(heap, (offset, cell))
    while heap:
        cost, cell = heapq.heappop(heap)
        if cost > best[cell]:
            continue
        for nxt, step in problem.neighbors(cell):
            if cost + step < best.get(nxt, math.inf):
                best[nxt] = cost + step
                heapq.heappush(heap, (cost + step, nxt))
    return best


def costs_from_starts(problem: GridProblem) -> dict[Cell, float]:
    """delta(S, v): the cheapest cost of reaching v, start offsets included."""
    return shortest_costs(problem, problem.starts)


def costs_to_goals(problem: GridProblem) -> dict[Cell, float]:
    """The cheapest cost from v to any goal (moves are symmetric)."""
    return shortest_costs(problem, ((goal, 0.0) for goal in problem.goals))


def fewest_moves_from_starts(problem: GridProblem) -> dict[Cell, int]:
    """Number of moves from the nearest start, ignoring costs and offsets."""
    depth = {cell: 0 for cell in problem.start_cells}
    queue = deque(problem.start_cells)
    while queue:
        cell = queue.popleft()
        for nxt, _ in problem.neighbors(cell):
            if nxt not in depth:
                depth[nxt] = depth[cell] + 1
                queue.append(nxt)
    return depth


def distance_to_goal(problem: GridProblem, cell: Cell) -> float:
    """Straight-line distance from ``cell`` to the nearest goal: the measure of
    progress the one-step choice programs score predicted states with."""
    return min(math.hypot(cell[0] - gx, cell[1] - gy) for gx, gy in problem.goals)


def euclidean_heuristic(problem: GridProblem) -> Heuristic:
    """Straight-line distance to the nearest goal: consistent on these grids."""
    goals = tuple(problem.goals)

    def heuristic(cell: Cell) -> float:
        return min(math.hypot(cell[0] - gx, cell[1] - gy) for gx, gy in goals)

    return heuristic


def manhattan_heuristic(problem: GridProblem) -> Heuristic:
    """City-block distance to the nearest goal: overestimates diagonal moves."""
    goals = tuple(problem.goals)

    def heuristic(cell: Cell) -> float:
        return float(min(abs(cell[0] - gx) + abs(cell[1] - gy) for gx, gy in goals))

    return heuristic


def scaled_heuristic(base: Callable[[GridProblem], Heuristic], weight: float):
    """A heuristic factory that multiplies ``base`` by ``weight`` (weighted A*)."""

    def factory(problem: GridProblem) -> Heuristic:
        inner = base(problem)
        return lambda cell: weight * inner(cell)

    return factory


def random_grid_suite(seed: int, count: int) -> list[GridProblem]:
    """Small random problems: open and cluttered, 4- and 8-connected, reachable and
    unreachable goals, one or two starts with offsets, one to three goals."""
    rng = random.Random(seed)
    problems: list[GridProblem] = []
    while len(problems) < count:
        width, height = rng.randint(3, 8), rng.randint(3, 8)
        density = rng.choice((0.0, 0.15, 0.3))
        cells = [(x, y) for x in range(width) for y in range(height)]
        blocked = frozenset(cell for cell in cells if rng.random() < density)
        free = [cell for cell in cells if cell not in blocked]
        n_starts, n_goals = rng.randint(1, 2), rng.randint(1, 3)
        if len(free) < n_starts + n_goals:
            continue
        chosen = rng.sample(free, n_starts + n_goals)
        offsets = [0.0] + [round(rng.uniform(0.0, 1.5), 3) for _ in chosen[1:n_starts]]
        problems.append(
            GridProblem(
                width=width,
                height=height,
                blocked=blocked,
                starts=tuple(zip(chosen[:n_starts], offsets)),
                goals=frozenset(chosen[n_starts:]),
                diagonal=rng.random() < 0.7,
            )
        )
    return problems
