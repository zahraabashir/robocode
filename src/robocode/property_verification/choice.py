"""Family O (one-step choice): mapping and checks, at strength 1.

A one-step choice predicts the states its candidate actions lead to, scores them
with a measure of progress or cost, and takes the best. It usually has no loop, so
it is recorded by logging calls to the policy's scoring function (the mapping names
it). A call whose argument is a legal successor of the current state counts as one
predicted state compared.

Checking whether a predicted state is free (a feasibility or collision check) is not
scoring, so a controller that only does that compares nothing and fails L0.2.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from robocode.property_verification.grid import Cell, GridProblem
from robocode.property_verification.recorder import CallTrace
from robocode.property_verification.verdict import NA, Verdict, fail, ok

EPS = 1e-9


@dataclass(frozen=True)
class OMapping:
    """The policy's scoring function and which argument holds the scored state."""

    scorer: Callable[..., Any]
    state_arg: str = "cell"
    lower_is_better: bool = True


@dataclass
class ORun:
    """One recorded decision in abstract terms."""

    problem: GridProblem
    mapping: OMapping
    trace: CallTrace
    current: Cell

    @property
    def scored(self) -> list[tuple[Cell, float]]:
        """Every (state, score) the policy computed, in call order."""
        out: list[tuple[Cell, float]] = []
        for call in self.trace.calls.get("scorer", []):
            if self.mapping.state_arg in call.args:
                x, y = call.args[self.mapping.state_arg]
                out.append(((x, y), float(call.returned)))
        return out

    @property
    def successors(self) -> set[Cell]:
        """Legal next states of the current state, in the policy's model."""
        return {cell for cell, _ in self.problem.neighbors(self.current)}

    def candidates(self) -> dict[Cell, float]:
        """Predicted next states that were scored (first score of each)."""
        out: dict[Cell, float] = {}
        for state, score in self.scored:
            if state in self.successors and state not in out:
                out[state] = score
        return out


def build_run(trace: CallTrace, problem: GridProblem, mapping: OMapping) -> ORun:
    """The decision is taken at the first start cell."""
    return ORun(problem, mapping, trace, problem.starts[0][0])


def _no_choice(run: ORun) -> bool:
    return len(run.successors) < 2


def l0_termination(run: ORun) -> Verdict:
    """L0.1: the call returned."""
    return ok() if run.trace.returned else fail(run.trace.error or "did not return")


def o1_compares(run: ORun) -> Verdict:
    """O1: at least two predicted next states were scored."""
    if _no_choice(run):
        return NA
    count = len(run.candidates())
    return ok() if count >= 2 else fail(f"compared {count} predicted next state(s)")


def o2_legal_candidates(run: ORun) -> Verdict:
    """O2: every scored state other than the current one is a legal next state."""
    others = [state for state, _ in run.scored if state != run.current]
    if not others:
        return NA
    for state in others:
        if state not in run.successors:
            return fail(f"scored {state}, which is not a legal move from {run.current}")
    return ok()


def o3_best_chosen(run: ORun) -> Verdict:
    """O3: the chosen next state is a best-scored candidate."""
    candidates = run.candidates()
    if _no_choice(run) or not candidates:
        return NA
    chosen = run.trace.result
    if chosen is None or tuple(chosen) not in candidates:
        return fail(f"chose {chosen}, which was not among the scored candidates")
    sign = 1.0 if run.mapping.lower_is_better else -1.0
    best = min(sign * score for score in candidates.values())
    got = sign * candidates[tuple(chosen)]
    if got > best + EPS:
        return fail(
            f"chose a candidate scored {sign * got:.4f}; best was {sign * best:.4f}"
        )
    return ok()


def l0_lookahead(run: ORun) -> Verdict:
    """L0.2: the decision depends on comparing predicted states (O1 and O3). Not
    applicable with fewer than two legal moves, or when the current state is already
    a goal (nothing to decide)."""
    if _no_choice(run) or run.problem.is_goal(run.current):
        return NA
    for check in (o1_compares, o3_best_chosen):
        verdict = check(run)
        if verdict.status != "pass":
            return fail(verdict.detail or "no comparison of predicted states")
    return ok()


CHECKS: dict[str, Callable[[ORun], Verdict]] = {
    "L0.1": l0_termination,
    "L0.2": l0_lookahead,
    "O1": o1_compares,
    "O2": o2_legal_candidates,
    "O3": o3_best_chosen,
}

MUST_HAVE = frozenset(CHECKS)
