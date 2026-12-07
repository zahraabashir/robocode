"""Plans read out of sampling trees (RRT), and the edits that test them.

Read-out (`tree-path-v1`). A search's path runs from a root of one tree to the
node where the trees met and on to a root of the other tree (one tree: from its
root to the last node added). A stored plan is read out of that path when its
waypoints are path nodes, in path order (either direction), the last one being
the path's far end, optionally followed by one final point within a step of it;
and at least one waypoint is a node the search added (a plan that is only the
goal, or only nodes there before the loop, carries no route from it).
Smoothing is not modelled: which nodes a plan keeps is the policy's choice, so
this read-out says only *where* a plan may lie.

Edit (`move_node`). At the checkpoint right after a node was added, the node is
moved sideways by half a step, in the live tree and in the replay engine's copy.
The edited run must keep matching the engine node by node: every later
nearest-node choice and step is predicted from the moved node. On a node a
stored plan kept, this is the tree's detour: the edited plan must change and
lie on the edited search's path to the same far end, and then the four-copy
replay (policy_causality.ChainReplay) tests whether that plan alone carries
the changed action.
"""

import math
import random

import numpy as np

from .policy_causality import ChainReplay
from .policy_rrt import ERRORS, REACH, RrtExplanation, _close, compare_rrt
from .policy_runner import RunRecord, SearchEdit

TREE_READOUT = "tree-path-v1"
DETOUR_CANDIDATES = 3
SHIFT = 0.5  # a moved node goes this fraction of the step limit sideways


def _chain(engine, tree: int, index: int) -> list[tuple[int, int]]:
    """(tree, node) from `index` back to its root."""
    nodes = []
    while index >= 0:
        nodes.append((tree, index))
        index = int(engine.links[tree][index])
    return nodes


def tree_path(engine) -> list[tuple[int, int]] | None:
    """The search's path as (tree, node) pairs, or None if the trees never met."""
    if engine.spec.trees == 1:
        return _chain(engine, 0, engine.sizes[0] - 1)[::-1]
    if engine.meeting is None:
        return None
    first, i, second, j = engine.meeting
    return _chain(engine, first, i)[::-1] + _chain(engine, second, j)


def _point(engine, node: tuple[int, int]) -> np.ndarray:
    return engine.points[node[0]][node[1]]


def _within_step(engine, start: np.ndarray, end) -> bool:
    """`end` is no more than one step from `start` under the step limit."""
    step = np.asarray(end, dtype=float) - start
    for j in engine.spec.wrap:
        step[j] = (step[j] + math.pi) % (2 * math.pi) - math.pi
    return engine.steps(step) <= 1.0 + REACH


def on_tree_path(plan, engine) -> list[tuple[int, int]] | None:
    """The path nodes a stored plan keeps, in plan order, or None if the plan
    is not read out of this search's path (see the module docstring)."""
    path = tree_path(engine)
    size = len(engine.weights)
    if not path or not plan or any(len(p) != size for p in plan):
        return None
    for nodes in (path, path[::-1]):
        kept, position = [], 0
        waypoints = list(plan)
        tail = None
        if not _close(waypoints[-1], _point(engine, nodes[-1])):
            tail = waypoints.pop()
            if not waypoints or not _within_step(
                engine, _point(engine, nodes[-1]), tail
            ):
                continue
        for waypoint in waypoints:
            while position < len(nodes) and not _close(
                waypoint, _point(engine, nodes[position])
            ):
                position += 1
            if position == len(nodes):
                break
            kept.append(nodes[position])
            position += 1
        else:
            added = any(i >= engine.initial[t] for t, i in kept)
            if kept and kept[-1] == nodes[-1] and added:
                return kept
    return None


def _moved(engine, node: tuple[int, int]) -> tuple:
    """The node shifted sideways (perpendicular to its own step, in x and y) by
    SHIFT of the step limit."""
    tree, index = node
    point = _point(engine, node).copy()
    parent = _point(engine, (tree, int(engine.links[tree][index])))
    dx, dy = point[0] - parent[0], point[1] - parent[1]
    length = math.hypot(dx, dy)
    sideways = (-dy / length, dx / length) if length > 0 else (1.0, 0.0)
    shift = SHIFT * float(engine.caps[0])
    point[0] += shift * sideways[0]
    point[1] += shift * sideways[1]
    return tuple(float(v) for v in point)


def _move(explanation: RrtExplanation, run: RunRecord, engine, node) -> SearchEdit:
    tree, index = node
    visit, slot = engine.born[tree][index]
    return SearchEdit(
        run.site,
        run.ordinal,
        visit,
        "move_node",
        explanation.mapping.slots[slot][0],
        entry=_moved(engine, node),
        cell=(index,),
    )


def tree_detours(
    explanation: RrtExplanation, run: RunRecord, engine, plans: dict, seed: str
) -> list[SearchEdit]:
    """Predeclared edits, chosen from the ordinary run alone.

    For every plan stored in this call that is read out of this run's path: the
    first of its first DETOUR_CANDIDATES kept nodes (in plan order, nodes there
    before the loop excluded) that was added at a visit checkpoint is moved
    there. Plus one
    seeded random node, to test the tree as the search's memory when no plan
    shows the change.
    """
    edits: list[SearchEdit] = []
    movable = {
        (tree, index)
        for tree, born in enumerate(engine.born)
        for index, when in enumerate(born)
        if when is not None
    }
    for attribute in sorted(plans):
        kept = on_tree_path(plans[attribute], engine)
        candidates = [n for n in kept or () if n[1] >= engine.initial[n[0]]]
        for node in candidates[:DETOUR_CANDIDATES]:
            if node in movable:
                edit = _move(explanation, run, engine, node)
                if edit not in edits:
                    edits.append(edit)
                break
    if movable:
        node = random.Random(seed).choice(sorted(movable))
        edit = _move(explanation, run, engine, node)
        if edit not in edits:
            edits.append(edit)
    return edits


def check_tree_edit(explanation: RrtExplanation, executed: dict, edit) -> dict:
    """The edited run against the engine moved the same way."""
    record: dict = {
        "edit": {
            "visit": edit.visit,
            "operation": edit.operation,
            "selector": edit.selector,
            "entry": repr(edit.entry),
            "cell": repr(edit.cell),
            "value": None,
        },
        "prefix_preserved": executed["prefix_preserved"],
    }
    if executed["target"] is None:
        record.update(
            passed=False, reason="edited_run_missing", error=executed.get("error")
        )
        return record
    comparison, _ = compare_rrt(explanation, executed["target"], edit)
    record.update(
        passed=executed["prefix_preserved"] and comparison["status"] == "supported",
        comparison={k: v for k, v in comparison.items() if k != "records"},
        observed_plans_changed=executed["plans_changed"],
        observed_action_changed=executed["action_changed"],
    )
    return record


def check_tree_chain(
    rule: dict, points, engine, explanation, executions, ordinary
) -> tuple[dict, list]:
    """Per tree edit: the edited stored plan must change and lie on the edited
    search's path to the same far end; then the four-copy replay decides."""
    evidence: dict = {"rule": dict(rule), "status": "unresolved", "probes": []}
    replays: list[ChainReplay] = []
    kept = on_tree_path(points, engine)
    if kept is None:
        evidence.update(status="not_applicable", reason="ordinary_readout")
        return evidence, replays
    path = tree_path(engine)
    assert path is not None
    end = _point(engine, path[-1]) if kept[-1] == path[-1] else _point(engine, path[0])
    evidence.update(kept=len(points) if points else 0, ordinary_plan=points)
    for edit, executed, check in executions:
        probe: dict = {"edit": check["edit"], "status": "unresolved"}
        evidence["probes"].append(probe)
        if not check["passed"] or executed.get("error"):
            probe.update(reason="search_edit_failed", error=executed.get("error"))
            continue
        try:
            _, patched = compare_rrt(explanation, executed["target"], edit)
        except ERRORS as exc:
            probe.update(reason="search_prediction_missing", error=str(exc))
            continue
        if patched is None or tree_path(patched) is None:
            probe.update(reason="endpoint_lost")
            continue
        observed = executed["plans"].get(rule["attribute"])
        probe["observed_plan"] = observed
        if not observed or tuple(observed) == tuple(points):
            probe.update(reason="plan_unchanged")
            continue
        moved = on_tree_path(observed, patched)
        if moved is None:
            probe.update(reason="plan_not_on_edited_path")
            continue
        if not _close(_point(patched, moved[-1]), end):
            probe.update(reason="destination_changed")
            continue
        probe.update(
            readout=TREE_READOUT,
            predicted_plan=observed,
            prediction_matches=True,
            on_edited_path=True,
            changed=True,
        )
        replays.append(
            ChainReplay(
                probe,
                rule["attribute"],
                ordinary,
                executed["policy"],
                observed,
                points,
            )
        )
    return evidence, replays
