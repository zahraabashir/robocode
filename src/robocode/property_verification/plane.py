"""Continuous 2-D problems: the world model the sampling-tree programs search in.

The robot is a point in a rectangle with circular obstacles. ``free`` and
``edge_free`` are the policy's own collision checks (catalogue assumption A3); the
edge check samples the segment at a fixed resolution, as agent code does.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

Point = tuple[float, float]


def dist(a: Point, b: Point) -> float:
    """Euclidean distance."""
    return math.hypot(b[0] - a[0], b[1] - a[1])


def steer(src: Point, target: Point, eta: float) -> Point:
    """Move from ``src`` towards ``target`` by at most ``eta``."""
    d = dist(src, target)
    if d <= eta:
        return target
    return (
        src[0] + (target[0] - src[0]) * eta / d,
        src[1] + (target[1] - src[1]) * eta / d,
    )


def nearest(nodes: list[Point], target: Point) -> int:
    """Index of the node nearest to ``target`` (first one on ties)."""
    best, best_d = 0, math.inf
    for index, node in enumerate(nodes):
        d = dist(node, target)
        if d < best_d:
            best, best_d = index, d
    return best


@dataclass(frozen=True)
class PlaneProblem:
    """A point robot in [0, width] x [0, height] with circular obstacles."""

    width: float
    height: float
    circles: tuple[tuple[float, float, float], ...]
    start: Point
    goal: Point
    goal_radius: float = 0.3
    eta: float = 0.5
    goal_bias: float = 0.1
    resolution: float = 0.05
    connect_cap: int = 40

    def in_bounds(self, point: Point) -> bool:
        """Inside the sampling region."""
        return 0.0 <= point[0] <= self.width and 0.0 <= point[1] <= self.height

    def free(self, point: Point) -> bool:
        """In bounds and outside every obstacle."""
        return self.in_bounds(point) and all(
            math.hypot(point[0] - cx, point[1] - cy) > r for cx, cy, r in self.circles
        )

    def edge_free(self, a: Point, b: Point) -> bool:
        """Every sample along the segment a-b is free."""
        steps = max(1, math.ceil(dist(a, b) / self.resolution))
        return all(
            self.free(
                (a[0] + (b[0] - a[0]) * k / steps, a[1] + (b[1] - a[1]) * k / steps)
            )
            for k in range(steps + 1)
        )

    def sample(self, rng: random.Random) -> Point:
        """A uniform point in the sampling region."""
        return (rng.uniform(0.0, self.width), rng.uniform(0.0, self.height))


def random_plane_suite(seed: int, count: int) -> list[PlaneProblem]:
    """Random problems with 3-7 small obstacles; small enough that a step can jump
    over an obstacle's edge, so missing edge checks show."""
    rng = random.Random(seed)
    problems: list[PlaneProblem] = []
    while len(problems) < count:
        circles = tuple(
            (
                round(rng.uniform(0.5, 4.5), 3),
                round(rng.uniform(0.5, 4.5), 3),
                round(rng.uniform(0.15, 0.5), 3),
            )
            for _ in range(rng.randint(3, 7))
        )
        start = (round(rng.uniform(0.2, 1.5), 3), round(rng.uniform(0.2, 4.8), 3))
        goal = (round(rng.uniform(3.5, 4.8), 3), round(rng.uniform(0.2, 4.8), 3))
        problem = PlaneProblem(5.0, 5.0, circles, start, goal)
        if problem.free(start) and problem.free(goal):
            problems.append(problem)
    return problems
