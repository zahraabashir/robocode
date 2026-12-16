"""One-step choice and the controllers that must not count as search.

Each program decides one move from the first start cell and returns the next cell,
or None. Only ``one_step_lookahead`` and its mutants compare predicted states; the
three controllers predict at most which cells are free, which is not look-ahead.
"""

from __future__ import annotations

from robocode.property_verification.grid import (
    DIAGONAL,
    STRAIGHT,
    Cell,
    GridProblem,
    distance_to_goal,
)

# The eight directions in turning order, for the controller that turns when blocked.
TURN_ORDER = ((1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1))


def _toward_goal(problem: GridProblem, here: Cell) -> tuple[int, int]:
    gx, gy = min(problem.goals, key=lambda g: abs(g[0] - here[0]) + abs(g[1] - here[1]))
    return ((gx > here[0]) - (gx < here[0]), (gy > here[1]) - (gy < here[1]))


def one_step_lookahead(problem: GridProblem) -> Cell | None:
    """Scores every legal next cell by its distance to the goal; takes the best."""
    here = problem.starts[0][0]
    options = problem.neighbors(here)
    if not options:
        return None
    return min(options, key=lambda move: distance_to_goal(problem, move[0]))[0]


def one_step_worst(problem: GridProblem) -> Cell | None:
    """Mutant: scores every legal next cell but takes the worst."""
    here = problem.starts[0][0]
    options = problem.neighbors(here)
    if not options:
        return None
    return max(options, key=lambda move: distance_to_goal(problem, move[0]))[0]


def one_step_through_walls(problem: GridProblem) -> Cell | None:
    """Mutant: scores all eight neighbouring cells, blocked ones included."""
    here = problem.starts[0][0]
    cells = [(here[0] + dx, here[1] + dy) for dx, dy in STRAIGHT + DIAGONAL]
    inside = [
        c for c in cells if 0 <= c[0] < problem.width and 0 <= c[1] < problem.height
    ]
    if not inside:
        return None
    return min(inside, key=lambda cell: distance_to_goal(problem, cell))


def reactive(problem: GridProblem) -> Cell | None:
    """Control: one cell in the direction of the nearest goal; predicts nothing."""
    here = problem.starts[0][0]
    dx, dy = _toward_goal(problem, here)
    return (here[0] + dx, here[1] + dy)


def feasibility_turn(problem: GridProblem) -> Cell | None:
    """Control: heads for the goal and turns while the next cell is blocked."""
    here = problem.starts[0][0]
    start = (
        TURN_ORDER.index(_toward_goal(problem, here))
        if _toward_goal(problem, here) in TURN_ORDER
        else 0
    )
    for k in range(8):
        dx, dy = TURN_ORDER[(start + k) % 8]
        nxt = (here[0] + dx, here[1] + dy)
        if problem.step_cost(here, nxt) is not None:
            return nxt
    return None


def fixed_order(problem: GridProblem) -> Cell | None:
    """Control: tries moves in a fixed order and takes the first legal one."""
    here = problem.starts[0][0]
    for dx, dy in STRAIGHT + DIAGONAL:
        nxt = (here[0] + dx, here[1] + dy)
        if problem.step_cost(here, nxt) is not None:
            return nxt
    return None
