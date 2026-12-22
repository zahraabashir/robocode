"""Check 2 of a causal search explanation, using executed environment trajectories."""

import json
from collections.abc import Callable, Hashable, Iterable, Sequence
from dataclasses import asdict, dataclass
from typing import Any

import numpy as np

EVALUATION_ERRORS = (
    ValueError,
    KeyError,
    TypeError,
    IndexError,
    RuntimeError,
    AttributeError,
    ArithmeticError,
    AssertionError,
    OSError,
)


def _goal_label(value: Any) -> bool:
    if not isinstance(value, (bool, np.bool_)):
        raise ValueError("The native task goal must supply a boolean label")
    return bool(value)


@dataclass(frozen=True)
class PhysicalState:
    """A concrete observation (or its declared readout) and the native task label."""

    observation: Any
    goal: bool

    def __post_init__(self) -> None:
        object.__setattr__(self, "goal", _goal_label(self.goal))


@dataclass
class Trajectory:
    """One uninterrupted rollout from a valid state, with the controls actually used."""

    states: list[PhysicalState]
    controls: list
    source: str = ""
    reset_token: Any = None

    def __post_init__(self) -> None:
        if len(self.states) != len(self.controls) + 1:
            raise ValueError("A trajectory needs one more state than controls")


@dataclass(frozen=True)
class ActionModel:
    """The environment interpretation claimed by one Check 1 candidate.

    Project reads a concrete observation. Nodes are hashable and action IDs are
    distinct, hashable JSON-serializable labels. Permits tests the candidate's abstract
    transition relation. An optional exact predecessor index speeds up the same
    endpoint test for models such as a grid. Existing domain adapters may describe
    an abstract goal here. The paired goal verdict uses the native simulator outcomes.
    """

    root: Hashable
    project: Callable
    abstract_goal: Callable | None
    actions: Sequence
    permits: Callable
    predecessors: Callable | None = None


def _witness(path: Trajectory, nodes: list, action, first: int, last: int) -> dict:
    return {
        "action": action,
        "trajectory": path.source,
        "interval": [first, last],
        "abstract_endpoints": [nodes[first], nodes[last]],
        "states": [asdict(s) for s in path.states[first : last + 1]],
        "controls": path.controls[first:last],
    }


def _find_witnesses(
    model: ActionModel, path: Trajectory, nodes: list, missing: list, witnesses: list
) -> None:
    # Keep the latest occurrence of each possible source node, within THIS rollout.
    # A nonempty suffix of any length may realize the action, including a self-loop.
    seen = {nodes[0]: 0}
    for last, target in enumerate(nodes[1:], 1):
        for action in tuple(missing):
            sources = (
                model.predecessors(action, target)
                if model.predecessors is not None
                else seen
            )
            for source in sources:
                if source in seen and model.permits(action, source, target):
                    witnesses.append(_witness(path, nodes, action, seen[source], last))
                    missing.remove(action)
                    break
        if not missing:
            break
        seen[target] = last


def score_execution(evidence: dict, execution: dict | None) -> None:
    """Combine the two actual native outcomes with the existing action evidence."""
    evidence.pop("reason", None)
    if execution is None:
        evidence.update(status="unresolved", reason="missing_plan_execution")
        return
    evidence["task_execution"] = execution
    if "reason" in execution:
        evidence.update(status="unresolved", reason=execution["reason"])
    elif any(
        not isinstance(execution.get(arm, {}).get("solved"), (bool, np.bool_))
        for arm in ("ordinary", "candidate")
    ):
        evidence.update(status="unresolved", reason="missing_plan_execution")
    elif not all(execution[arm]["solved"] for arm in ("ordinary", "candidate")):
        evidence.update(status="rejected", reason="task_not_solved")
    elif evidence["missing_actions"]:
        evidence.update(status="unresolved", reason="witness_budget")
    else:
        evidence["status"] = "supported"


def check_environment(
    model: ActionModel,
    entry: PhysicalState,
    trajectories: Sequence[Trajectory],
    execution: dict | None = None,
) -> dict:
    """Test the actual root, existential action witnesses and paired task success."""
    mapped = model.project(entry.observation)
    evidence: dict = {
        "root": {"physical": asdict(entry), "mapped": mapped, "expected": model.root},
        "required_actions": list(model.actions),
        "witnesses": [],
        "attributed_policy_work": 0,
    }
    missing = list(model.actions)
    if len(set(missing)) != len(missing):
        raise ValueError("Action IDs must be unique within an explanation")
    if mapped != model.root:
        return {**evidence, "status": "rejected", "reason": "root_mismatch"}
    try:
        for path in trajectories:
            if not missing:
                break
            nodes = [model.project(state.observation) for state in path.states]
            _find_witnesses(model, path, nodes, missing, evidence["witnesses"])
    except EVALUATION_ERRORS as exc:
        return {
            **evidence,
            "error": str(exc),
            "status": "unresolved",
            "reason": "grounding_evaluation",
        }
    evidence["missing_actions"] = missing
    score_execution(evidence, execution)
    return evidence


def joint_status(statuses: Iterable[str]) -> str:
    """Conjunction of tested requirements, with counterexamples taking precedence."""
    outcomes = set(statuses)
    if "rejected" in outcomes:
        return "rejected"
    if outcomes == {"supported"}:
        return "supported"
    if not outcomes or outcomes == {"not_executed"}:
        return "not_executed"
    if outcomes == {"untested"}:
        return "untested"
    return "unresolved"


def _coverage(records: list, previous: dict | None = None) -> tuple[dict, str]:
    """Combine roots/goals universally and action witnesses existentially."""
    required, witnessed = {}, {}
    conditions = []
    if previous:
        conditions.append(previous["conditions"])
        for action in previous["required_actions"]:
            required[json.dumps(action)] = action
        for certificate in previous["certificates"]:
            witnessed[json.dumps(certificate["action"])] = certificate
    for case, run, result in records:
        status = result.get("status", "untested")
        # Lack of a witness here is the only obligation another run can discharge.
        conditions.append(
            "supported" if result.get("reason") == "witness_budget" else status
        )
        for action in result.get("required_actions", ()):
            required[json.dumps(action)] = action
        for witness in result.get("witnesses", ()):
            action = witness["action"]
            witnessed.setdefault(
                json.dumps(action),
                {
                    "action": action,
                    "case": case,
                    "call": run.get("call"),
                    "ordinal": run.get("ordinal"),
                    "trajectory": witness["trajectory"],
                    "interval": witness["interval"],
                    "abstract_endpoints": witness["abstract_endpoints"],
                },
            )
    missing = [a for k, a in required.items() if k not in witnessed]
    condition = joint_status(conditions)
    coverage = {
        "conditions": condition,
        "required_actions": list(required.values()),
        "witnessed_actions": [w["action"] for w in witnessed.values()],
        "certificates": list(witnessed.values()),
        "missing_actions": missing,
    }
    verdict = "unresolved" if condition == "supported" and missing else condition
    return coverage, verdict


def grounding_summary(episodes, site, identifiers, development=None) -> dict:
    """Phase-local results and cumulative verdicts for the same frozen candidates."""
    runs = [
        (episode.get("case"), r)
        for episode in episodes
        for r in episode["runs"]
        if r["site"] == site
    ]
    candidates = {}
    example: dict = {}
    priority = {"rejected": 3, "unresolved": 2, "supported": 1}
    for identifier in identifiers:
        check1 = joint_status(r["explanations"][identifier]["status"] for _, r in runs)
        evidence = [
            (case, r, r["explanations"][identifier].get("environment", {}))
            for case, r in runs
        ]
        for case, run, result in evidence:
            if priority.get(result.get("status", ""), 0) > priority.get(
                example.get("status", ""), 0
            ):
                example = {
                    "case": case,
                    "call": run.get("call"),
                    "candidate": identifier,
                    **{
                        k: result[k]
                        for k in (
                            "status",
                            "reason",
                            "task_execution",
                            "abstract_goal_cell",
                            "root",
                            "missing_actions",
                        )
                        if k in result
                    },
                }
        local, check2 = _coverage(evidence)
        earlier = development[identifier] if development is not None else None
        total, through = (
            _coverage(evidence, earlier["coverage"]) if earlier else (local, check2)
        )
        history = ([earlier["check1"]] if earlier else []) + ([check1] if runs else [])
        combined = joint_status([joint_status(history), through])
        candidates[identifier] = {
            "check1": check1,
            "check2": check2,
            "coverage": total,
            "combined": combined,
        }
    return {
        "runs": len(runs),
        "example": example,
        "candidates": candidates,
        **{
            f"{name}_supported": sum(
                c[name] == "supported" for c in candidates.values()
            )
            for name in ("check1", "check2", "combined")
        },
    }
