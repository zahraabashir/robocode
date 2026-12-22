"""Bind search explanations to Check 2 and gather evidence from real domain steps."""

import copy
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from .grid_engine import GridSearch
from .policy_grounding import (
    EVALUATION_ERRORS,
    ActionModel,
    PhysicalState,
    Trajectory,
    check_environment,
    score_execution,
)
from .policy_rrt import RrtExplanation, RrtReplay
from .policy_rrt_grounding import (
    RRT_RULES,
    ConfigurationChart,
    NoTreeConnection,
    RrtOutput,
    admitted_edges,
    configuration,
    rrt_model,
    start_root,
    witness_routes,
)
from .policy_runner import action_tuple
from .policy_task_execution import controller_output, paired_rollout
from .policy_verify import GridExplanation

PROTOCOL = "paired-task-success-v3"


@dataclass(frozen=True)
class AffineGrid:
    """World coordinates of cell (0,0) and the two cell-to-world basis vectors."""

    origin: tuple
    axes: tuple

    def __post_init__(self) -> None:
        # Canonicalize JSON lists so a loaded chart can key shared replays.
        object.__setattr__(self, "origin", tuple(self.origin))
        object.__setattr__(self, "axes", tuple(tuple(axis) for axis in self.axes))
        if len(self.axes) != 2 or not all(
            len(p) == 2 and all(math.isfinite(x) for x in p)
            for p in (self.origin, *self.axes)
        ):
            raise ValueError("A grid projection needs three finite planar vectors")
        if self.determinant == 0:
            raise ValueError("Grid axes must be independent")

    @property
    def determinant(self) -> float:
        """Signed area of one grid cell."""
        (a, b), (c, d) = self.axes
        return a * d - b * c

    def coordinates(self, point: Sequence) -> tuple[float, float]:
        """Invert the chart, preserving continuous configuration coordinates."""
        (a, b), (c, d) = self.axes
        x, y = point[0] - self.origin[0], point[1] - self.origin[1]
        if b == 0 and c == 0:
            return x / a, y / d
        return (d * x - c * y) / self.determinant, (a * y - b * x) / self.determinant

    def project(self, point: Sequence) -> tuple[int, int]:
        """The nearest integer in each grid coordinate."""
        i, j = self.coordinates(point)
        return round(i), round(j)

    def point(self, i: float, j: float) -> tuple:
        """Map a grid cell or continuous planar configuration to world coordinates."""
        return tuple(
            self.origin[k] + i * self.axes[0][k] + j * self.axes[1][k] for k in (0, 1)
        )


def _chart(function: Callable) -> AffineGrid | None:
    cells = ((0, 0), (1, 0), (0, 1), (1, 1), (2, 1), (1, 2))
    try:
        origin, *points = (function(cell) for cell in cells)
        if not all(
            isinstance(p, (tuple, list)) and len(p) == 2 for p in (origin, *points)
        ):
            return None
        axes = tuple(tuple(p[k] - origin[k] for k in (0, 1)) for p in points[:2])
        chart = AffineGrid(tuple(origin), axes)
        if all(
            math.dist(chart.point(*cell), p) < 1e-7
            for cell, p in zip(cells[1:], points)
        ):
            return chart
    except EVALUATION_ERRORS:
        return None
    return None


def _infer_grid(names: list, runs: list) -> dict:
    charts: list[tuple[AffineGrid, str]] = []
    for name in names:
        fits = [_chart(run.capture.callables[name]) for run in runs]
        first = fits[0]
        if first is None or any(
            chart is None
            or any(
                math.dist(chart.point(*cell), first.point(*cell)) > 1e-7
                for cell in ((0, 0), (1, 0), (0, 1))
            )
            for chart in fits[1:]
        ):
            continue
        if not any(first == existing for existing, _ in charts):
            charts.append((first, name))
    if len(charts) == 1:
        chart, name = charts[0]
        return {
            "kind": "affine-grid",
            "origin": chart.origin,
            "axes": chart.axes,
            "readout": name,
        }
    return {
        "kind": "unavailable",
        "reason": "ambiguous_projection" if charts else "missing_projection",
    }


def _physical_chart(rule: dict) -> AffineGrid | ConfigurationChart:
    if rule["kind"] == "configuration-rrt":
        return ConfigurationChart(rule["dimensions"])
    return AffineGrid(rule["origin"], rule["axes"])


def validate_rule(rule: dict) -> None:
    """Validate a portable interpretation; a domain may supply a named model."""
    kind = rule.get("kind")
    if kind == "affine-grid" or kind in RRT_RULES:
        _physical_chart(rule)
        if "start_tree" in rule and (
            kind not in RRT_RULES
            or not isinstance(rule["start_tree"], int)
            or isinstance(rule["start_tree"], bool)
            or rule["start_tree"] not in (0, 1)
        ):
            raise ValueError("The start tree must be a zero-based RRT tree index")
    elif kind == "domain":
        if not isinstance(rule.get("name"), str) or not rule["name"]:
            raise ValueError("A domain grounding needs a named model")
    elif kind == "unavailable":
        if not rule.get("reason"):
            raise ValueError("An unavailable grounding needs a reason")
    else:
        raise ValueError(f"Unknown Check 2 rule {kind!r}")


def site_groundings(
    program, domain, parts: dict, runs: dict, declared: dict | None
) -> dict:
    """Propose interpretations on development. An empty declaration disables Check 2."""
    if declared == {}:
        return {}
    rules = dict(declared or {})
    if set(rules) - program.sites.keys():
        raise ValueError("Grounding declaration names an unknown loop site")
    for rule in rules.values():
        validate_rule(rule)
    for site, part in parts.items():
        if site in rules or part["status"] != "search":
            continue
        propose = getattr(domain, "propose_grounding", None)
        rule = propose(part["explanations"], runs[site]) if propose else None
        if rule is None:
            explanations = part["explanations"]
            if isinstance(explanations[0], GridExplanation):
                rule = _infer_grid(part["readouts"], runs[site])
            elif any(_planar_rrt(e) for e in explanations):
                rule = {
                    "kind": "planar-rrt",
                    "origin": (0.0, 0.0),
                    "axes": ((1.0, 0.0), (0.0, 1.0)),
                }
            else:
                rule = {"kind": "unavailable", "reason": "missing_action_model"}
        validate_rule(rule)
        rules[site] = rule
    return rules


def _planar_rrt(explanation) -> bool:
    return (
        isinstance(explanation, RrtExplanation)
        and explanation.spec.trees in (1, 2)
        and len(explanation.spec.weights) == 2
        and not explanation.spec.wrap
    )


def _start_side(
    rule, engine, chart, observation, bindings, identifier, development
) -> int | None:
    """Bind the physical start on development and reuse that role on every later call."""
    if engine.spec.trees == 1:
        if rule.get("start_tree", 0) != 0:
            raise ValueError("A single RRT has only tree zero")
        return 0
    side = rule.get("start_tree", (bindings or {}).get(identifier))
    if side is None and development:
        point = configuration(chart.coordinates(observation), engine.spec.wrap)
        matches = [t for t in (0, 1) if start_root(engine, t) == point]
        if len(matches) == 1:
            side = matches[0]
    if side is not None and development and bindings is not None:
        bindings[identifier] = side
    return side


def _grid_model(engine: GridSearch, rule: dict) -> ActionModel:
    chart = AffineGrid(rule["origin"], rule["axes"])

    def permits(action, source, target) -> bool:
        di, dj = action
        return (
            (source[0] + di, source[1] + dj) == target
            and (engine.free is None or source == engine.root or engine.free(source))
            and engine.allows_move(source, di, dj)
        )

    return ActionModel(
        engine.root,
        chart.project,
        None,
        engine.spec.offsets,
        permits,
        predecessors=lambda action, dest: [(dest[0] - action[0], dest[1] - action[1])],
    )


class EpisodeGrounding:
    """Collect actual states once per episode, independently of candidate selection."""

    def __init__(self, domain) -> None:
        self.domain = domain
        self.states: list[PhysicalState] = []
        self.controls: list = []
        self.paths: list[Trajectory] = []
        self.error = ""
        self.entry: PhysicalState | None = None
        self.input_error = ""
        self.probe_errors: list[str] = []
        self.pending: dict = {}

    def measure(self, state) -> PhysicalState:
        """Both readouts refer to the current simulator state, before the next step."""
        read = (
            getattr(self.domain, "grounding_observation", None) or self.domain.robot_xy
        )
        return PhysicalState(copy.deepcopy(read(state)), self.domain.task_goal(state))

    def capture_input(self, state) -> None:
        """Record the actual input and native goal before the policy runs."""
        try:
            self.entry = self.measure(state)
            self.input_error = ""
        except EVALUATION_ERRORS as exc:
            self.entry = None
            self.input_error = str(exc)

    def observe(self, state, action) -> None:
        """Callback on the ordinary rollout, including reset and the terminal state."""
        if self.error:
            return
        try:
            self.states.append(self.measure(state))
        except EVALUATION_ERRORS as exc:
            self.error = str(exc)
            return
        if action is not None:
            self.controls.append(action)

    def collect(self, case: tuple, parts: dict) -> None:
        """Execute optional domain proposals; every accepted edge is a simulator step.

        Proposers receive the case and the candidate interpretations by site.
        A proposal is (start, controls). None starts from the episode reset. A
        domain supporting other starts validates and restores them in reset_witness.
        Every intermediate state can also serve as the start of a witness.
        """
        if self.error:
            return
        self.paths.append(Trajectory(self.states, self.controls, "ordinary episode"))
        proposals = getattr(self.domain, "witness_proposals", None)
        if proposals is None:
            return
        interpretations = {
            site: (
                copy.deepcopy(part["grounding"]["rule"]),
                tuple(part["explanations"]),
            )
            for site, part in parts.items()
            if "grounding" in part and part["status"] == "search"
        }
        try:
            for index, (start, controls) in enumerate(proposals(case, interpretations)):
                try:
                    state, _ = (
                        self.domain.reset(case)
                        if start is None
                        else self.domain.reset_witness(case, start)
                    )
                    states = [self.measure(state)]
                except EVALUATION_ERRORS as exc:
                    self.probe_errors.append(f"probe {index}: {exc}")
                    continue
                applied = []
                try:
                    for action in controls:
                        state, terminated, truncated = self.domain.step(action)
                        states.append(self.measure(state))
                        applied.append(action)
                        if terminated or truncated:
                            break
                except EVALUATION_ERRORS as exc:
                    self.probe_errors.append(f"probe {index}: {exc}")
                self.paths.append(Trajectory(states, applied, f"probe {index}", start))
        except EVALUATION_ERRORS as exc:
            self.probe_errors.append(str(exc))

    def manifest(self) -> dict:
        """Episode-scoped provenance for certificates, including the control prefix."""
        return {
            "trajectories": [
                {
                    "source": p.source,
                    "start": p.states[0].observation,
                    "reset_token": p.reset_token,
                    "controls": p.controls,
                }
                for p in self.paths
            ],
            "observation_error": self.error or None,
            "probe_errors": self.probe_errors,
            "attributed_policy_work": 0,
        }

    def schedule(
        self, part, call, run, state, after, survivors, results, development
    ) -> None:
        """One physical replay per distinct plan presented at the same invocation."""
        grounding = part["grounding"]
        rule = grounding["rule"]
        chart = (
            _physical_chart(rule)
            if rule["kind"] == "affine-grid" or rule["kind"] in RRT_RULES
            else None
        )
        for identifier, pair in survivors.items():
            record = results[identifier]
            if record.get("reason") != "missing_plan_execution":
                continue
            try:
                output = controller_output(
                    self.domain,
                    part,
                    call,
                    run,
                    state,
                    after,
                    pair,
                    development,
                    chart,
                )
                if output is None:
                    explanation, _ = pair
                    if rule["kind"] in RRT_RULES:
                        if identifier not in grounding.get("proposals", {}):
                            record["reason"] = "rrt_proposal_unavailable"
                        elif explanation.spec.trees == 2 and pair[1].meeting is None:
                            record["reason"] = "rrt_connection_unavailable"
                        else:
                            record["reason"] = "rrt_route_unavailable"
                        continue
                    record["reason"] = (
                        "selection_readout_unavailable"
                        if rule["kind"] == "affine-grid"
                        and isinstance(explanation, GridExplanation)
                        and explanation.spec.goal_timing == "none"
                        else "missing_executable_plan"
                    )
                    continue
                # RRT replays validate the freshly written route on their own trees.
                observed = (
                    None
                    if isinstance(output, RrtOutput)
                    else (
                        call.plans_after[output.attribute]
                        if output.attribute is not None
                        else call.action
                    )
                )
                location = (call.index, run.site, run.ordinal)
                _, _, records = self.pending.setdefault(
                    (location, output), (observed, state, [])
                )
                records.append(record)
            except EVALUATION_ERRORS as exc:
                record.update(reason="plan_readout_unavailable", error=str(exc))

    def finish_executions(self, program, case) -> None:
        """Use the ordinary episode as control. Each replacement gets a fresh reset."""
        for (location, output), (observed, state, records) in self.pending.items():
            regenerated: list[tuple[RrtReplay, Trajectory]] = []
            last = self.states[-1]
            execution: dict = {
                "ordinary": {
                    "solved": last.goal,
                    "steps": len(self.controls),
                    "observation": last.observation,
                }
            }
            try:
                execution.update(
                    paired_rollout(
                        program,
                        self.domain,
                        case,
                        location,
                        output,
                        observed,
                        state,
                        self.controls,
                        self.measure,
                        on_rrt_replay=regenerated.append,
                    )
                )
            except NoTreeConnection as exc:
                execution.update(reason="rrt_connection_unavailable", error=str(exc))
            except EVALUATION_ERRORS as exc:
                execution.update(reason="plan_execution_unavailable", error=str(exc))
            if regenerated:
                ((tree, path),) = regenerated
                entry = PhysicalState(**records[0]["root"]["physical"])
                try:
                    evidence = self._rrt_witness(
                        output, tree, path, entry, case, location, execution
                    )
                    for witness in evidence["witnesses"]:
                        side, parent, child = next(
                            (t, p, c)
                            for t, p, c, a, b in admitted_edges(tree, output.start_tree)
                            if witness["abstract_endpoints"] == [a, b]
                        )
                        witness["candidate_edge"] = {
                            "parent_index": parent,
                            "child_index": child,
                        }
                        if tree.spec.trees == 2:
                            witness["candidate_edge"].update(
                                tree=side,
                                direction=(
                                    "parent_to_child"
                                    if side == output.start_tree
                                    else "child_to_parent"
                                ),
                            )
                except EVALUATION_ERRORS as exc:
                    evidence = {
                        **records[0],
                        "status": "unresolved",
                        "reason": "grounding_evaluation",
                        "error": str(exc),
                        "task_execution": execution,
                    }
                for record in records:
                    record.clear()
                    record.update(evidence)
            else:
                for record in records:
                    score_execution(record, execution)
        self.pending.clear()

    def _rrt_witness(
        self,
        output: RrtOutput,
        tree: RrtReplay,
        rollout: Trajectory,
        entry: PhysicalState,
        case,
        location,
        execution,
    ) -> dict:
        model = rrt_model(
            tree, output.chart, executed=True, start_tree=output.start_tree
        )
        rollout.source = f"RRT controller replay {len(self.paths)}"
        evidence = check_environment(model, entry, [*self.paths, rollout], execution)
        if any(w["trajectory"] == rollout.source for w in evidence["witnesses"]):
            self.paths.append(rollout)
        if not evidence.get("missing_actions") or not hasattr(
            self.domain, "witness_control_to"
        ):
            return evidence
        # A simulator reset and the ordinary control prefix establish a valid start.
        # Approach the parent through the tree when it predates the sampling loop.
        for points in witness_routes(tree, output.chart, output.start_tree):
            try:
                probe = self._approach_edge(model, points, case, location[0])
            except EVALUATION_ERRORS as exc:
                self.probe_errors.append(f"RRT edge probe: {exc}")
                continue
            self.paths.append(probe)
            evidence = check_environment(model, entry, [probe], execution)
            if not evidence.get("missing_actions"):
                break
        return evidence

    def _approach_edge(self, model, points, case, call_index) -> Trajectory:
        state, _ = self.domain.reset(case)
        probe = Trajectory(
            [self.measure(state)], [], f"RRT edge probe {len(self.paths)}"
        )

        def step(action) -> bool:
            nonlocal state
            state, terminated, truncated = self.domain.step(action)
            probe.states.append(self.measure(state))
            probe.controls.append(action_tuple(action))
            return terminated or truncated

        for action in self.controls[: max(0, call_index - 1)]:
            if step(action):
                return probe
        node = model.project(probe.states[-1].observation)
        if node != model.root:
            return probe
        for point, target in points:
            while node != point:
                if len(probe.controls) >= self.domain.max_steps(case):
                    return probe
                if step(self.domain.witness_control_to(state, target)):
                    return probe
                reached = model.project(probe.states[-1].observation)
                if node == reached:
                    return probe
                node = reached
        return probe

    def check(
        self, rule: dict, candidates: dict, *, start_trees=None, development=False
    ) -> dict:
        """Compare every Check 1 survivor with the same physical evidence."""
        results = {}
        for identifier, (explanation, engine) in candidates.items():
            failure = {"status": "unresolved", "attributed_policy_work": 0}
            try:
                if rule["kind"] == "unavailable":
                    result = {**failure, "reason": rule["reason"]}
                elif self.error or self.entry is None:
                    result = {
                        **failure,
                        "reason": "missing_environment_observation",
                        "error": self.error or self.input_error,
                    }
                else:
                    paths = self.paths
                    if rule["kind"] == "domain":
                        model = self.domain.grounding_model(rule, explanation, engine)
                    elif (
                        rule["kind"] == "planar-rrt" and _planar_rrt(explanation)
                    ) or (
                        rule["kind"] == "configuration-rrt"
                        and isinstance(explanation, RrtExplanation)
                        and len(engine.weights) == rule["dimensions"]
                    ):
                        chart = _physical_chart(rule)
                        side = _start_side(
                            rule,
                            engine,
                            chart,
                            self.entry.observation,
                            start_trees,
                            identifier,
                            development,
                        )
                        if side is None:
                            results[identifier] = {
                                **failure,
                                "reason": "rrt_start_tree_unavailable",
                            }
                            continue
                        model = rrt_model(
                            engine, chart, executed=False, start_tree=side
                        )
                        paths = (
                            []
                        )  # Candidate edges become available after the physical replay.
                    else:
                        model = (
                            _grid_model(engine, rule)
                            if rule["kind"] == "affine-grid"
                            and isinstance(engine, GridSearch)
                            else None
                        )
                    result = (
                        check_environment(model, self.entry, paths)
                        if model is not None
                        else {**failure, "reason": "missing_action_model"}
                    )
                    if rule["kind"] == "affine-grid" and isinstance(engine, GridSearch):
                        result["abstract_goal_cell"] = engine.goal
            except EVALUATION_ERRORS as exc:
                result = {
                    **failure,
                    "reason": "grounding_evaluation",
                    "error": str(exc),
                }
            results[identifier] = result
        return results
