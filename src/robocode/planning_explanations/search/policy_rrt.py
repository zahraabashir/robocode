"""Sampling-tree searches (RRT and RRT-Connect): bindings, fitting and replay.

An RRT grows a tree of points. Each pass draws a target, finds the tree node
nearest to it, and adds one node a bounded step from that node toward it.
RRT-Connect grows two trees, one from the start and one from the goals: after
the active tree grows, the other tree grows toward the new node, step by step,
until it is blocked or reaches it, and the search ends when the trees meet.
Most implementations swap the trees' roles every pass.

An explanation (grammar sampling-tree-v1) predicts every node a run adds: which
node it hangs off, where it lands, how many nodes the connect phase adds, and
that the search ends once the trees meet. Some things are read from the run,
not predicted, because they are inputs to the search rather than its
decisions: the trees as they stand when the loop starts (roots, or nodes grown
by earlier code), the target each pass drew (random, read from the run's
variables after the pass), and the policy's own collision check: whether it
let a node in (a predicted node that was not added was blocked), and, for
policies that keep the free part of a blocked step, how far that step got.
The engine never reads which node a new one grew from, nor its direction, nor
where a whole step landed; those are what it predicts.

Bindings come from value shapes only. A tree is a list of points (2 to 16
numbers each: positions, poses, joint configurations) with a parallel list of
parents, each a root marker (-1 or None) or the position of an earlier node; or
a preallocated numpy table of points with a parent array and a whole-number
counter saying how many rows are in use. One or two such trees, and a
point-valued variable as the target. Each tree is followed by its contents, not
by the variable holding it, so code that swaps its two tree variables every
pass reads the same as code that indexes them.

The ingredients are fitted on development runs, frozen, and checked on held-out
runs: which dimensions are angles (their differences go the short way round),
one nearest-node weight per dimension, and the step limit, a box (a limit per
dimension) or round (one length, with a radius per dimension). Nothing about
the dimensions is assumed: no dimension is taken to be an angle or a position
because of where it sits in the point.
"""

# Exact built-in types are the representation contract.
# pylint: disable=unidiomatic-typecheck

import hashlib
import json
import math
from collections import deque
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from functools import partial
from itertools import chain, combinations, permutations, product
from typing import Any

import numpy as np

from .policy_runner import TREE_COLUMNS, RunRecord
from .selectors import path_steps

RRT_GRAMMAR = "sampling-tree-v1"
DIMENSIONS = TREE_COLUMNS  # numbers per point: positions, poses, configurations
# A box step limit (each dimension on its own); a round one: one length,
# measured in each dimension's own unit (an ellipse; equal radii: a plain length);
# or groups: a plain length per group of dimensions, the longest one counting
# (`max(hypot(dx, dy) / 0.2, |dθ| / 0.6)`).
NORMS = ("max", "round", "groups")
PARTITION_DIMENSIONS = 4  # grouped step limits are tried up to this many numbers
TURNS = ("alternate", "first")  # two trees: swap roles every pass, or never
ENDINGS = ("exit", "return")
ERRORS = (ValueError, KeyError, TypeError, IndexError, AttributeError)
WALK_DEPTH = 3
WALK_LIMIT = 512
FIT_RUNS_FRAMES = 4096  # passes read per development run when fitting
TOL = 1e-9
REACH = 1e-6  # a target this far beyond one step (relative) was out of reach
KEEP_RECORDS = 4
COUNTERS = 8  # a counter may also sit in a list or tuple of this many whole numbers
WEIGHT_CEILING = 1e6  # a weight no choice bounds from above ranges up to this
WRAP_CHOICES = 3  # candidate angle dimensions whose every subset is tried
CUTS = 200  # rounds of adding comparisons per weight bound
WEIGHT_CANDIDATES = 4  # weight vectors proposed per choice of angle dimensions
DISTANCE_CACHE = 2**22  # numbers kept while re-checking nearest-node choices


def _wrap(value: Any) -> Any:
    """An angle (or array of angles) into [-pi, pi)."""
    return (value + math.pi) % (2 * math.pi) - math.pi


def is_point(value, size: int | None = None) -> bool:
    """A tuple of DIMENSIONS numbers: a position, a pose, a configuration."""
    return (
        type(value) is tuple
        and len(value) in DIMENSIONS
        and (size is None or len(value) == size)
        and all(type(v) in (int, float) for v in value)
    )


def _point_list(value) -> int | None:
    """The size of the points in a non-empty list (or tuple) of same-size points."""
    if type(value) not in (list, tuple) or not value or not is_point(value[0]):
        return None
    size = len(value[0])
    return size if all(is_point(v, size) for v in value) else None


def _root(value) -> bool:
    return value is None or (type(value) is int and value == -1)


def _parent_list(value) -> bool:
    """Indices into the node list, or a root marker (-1 or None)."""
    return type(value) in (list, tuple) and all(
        _root(v) or (type(v) is int and v >= 0) for v in value
    )


def _table(value, size: int, count: int | None) -> np.ndarray | None:
    """A tree's nodes as an (n, size) array: a list or tuple of points, or a
    numpy table (its first `count` rows when a counter says how many are used)."""
    if type(value) is np.ndarray:
        if value.ndim != 2 or value.shape[1] != size or value.dtype.kind not in "iuf":
            return None
        return value if count is None else value[:count]
    if count is not None or _point_list(value) != size:
        return None
    return np.array(value, dtype=float)


def _links(value, count: int | None) -> np.ndarray | None:
    """A tree's parents as an integer array, roots as -1."""
    if type(value) is np.ndarray:
        if value.ndim != 1 or value.dtype.kind not in "iu":
            return None
        return value if count is None else value[:count]
    if not _parent_list(value):
        return None
    live = value if count is None else value[:count]
    return np.array([-1 if v is None else v for v in live], dtype=np.int64)


def _forest(links) -> bool:
    """Parent links of one or more trees: every entry a root marker or the
    position of an earlier node (so the first is a root)."""
    if type(links) is np.ndarray:
        values = links.astype(np.int64, copy=False)
        earlier = (values >= 0) & (values < np.arange(len(values)))
        return bool(len(values)) and bool(np.all((values == -1) | earlier))
    return bool(len(links)) and all(_root(v) or 0 <= v < i for i, v in enumerate(links))


def _close(observed, predicted) -> bool:
    """Equal up to rounding: math.isclose with TOL, element by element."""
    observed = np.asarray(observed, dtype=float)
    predicted = np.asarray(predicted, dtype=float)
    scale = np.maximum(np.maximum(np.abs(observed), np.abs(predicted)), 1.0)
    return bool(np.all(np.abs(observed - predicted) <= TOL * scale))


def _holds_containers(value) -> bool:
    return type(value) in (list, dict) or (
        type(value) is tuple and any(type(v) in (list, dict) for v in value)
    )


def walk(values: dict) -> dict:
    """Paths to values through lists, tuples and dictionaries, breadth first.

    Only containers that hold other containers are entered: a list of points or
    numbers is a leaf, so a big tree costs one entry.
    """
    queue = deque(
        (name, value, 0)
        for name, value in sorted(values.items())
        if not name.startswith("__")
    )
    found: dict = {}
    while queue and len(found) < WALK_LIMIT:
        path, value, level = queue.popleft()
        found[path] = value
        if level == WALK_DEPTH:
            continue
        if type(value) is dict:
            items = [(k, v) for k, v in value.items() if type(k) in (str, int)]
        elif type(value) in (list, tuple):
            items = list(enumerate(value))
        else:
            continue
        if not any(_holds_containers(v) for _, v in items):
            continue
        for key, child in items[:WALK_LIMIT]:
            queue.append((f"{path}[{json.dumps(key)}]", child, level + 1))
    return found


def check_path(path: str) -> None:
    """A mapped path: a local, literal subscripts and attribute names
    (`trees[0].q`), optionally `@k`, the k-th value the variable took in the
    pass (`target@0`). ValueError otherwise."""
    base, at, index = path.partition("@")
    if at and not index.isdigit():
        raise ValueError("A pass value is named by a whole number")
    path_steps(base)


def read(values: dict, path: str):
    """The value at a literal path; tuples may be entered, unlike edit selectors.
    What only the RRT reader records (numpy arrays, what the policy's own
    objects hold, a variable's earlier values) is keyed by its whole path."""
    if path in values:
        return values[path]
    name, steps = path_steps(path)
    value = values[name]
    for step, key in steps:
        if step == "item" and (
            type(value) is dict or (type(value) in (list, tuple) and type(key) is int)
        ):
            value = value[key]
        else:
            raise ValueError("Paths enter lists, tuples and dictionaries only")
    return value


@dataclass(frozen=True)
class RrtSpec:
    """The fitted ingredients of one sampling-tree search.

    `weights` scale each dimension's squared difference in the nearest-node
    choice (the first is 1). `caps` are the step limit per dimension: a box's
    half-widths, or a round limit's radii. `wrap` lists the angle dimensions,
    whose differences go the short way round; `wrap_new` wraps new angles too.
    With the `groups` norm, `groups` splits the dimensions, and each group's
    plain length is limited by its dimensions' (equal) caps.
    With `partial`, a step the policy's collision check cuts keeps the part of
    the way that was free: the new node may stop short, on the straight way to
    where the full step lands. How far it got is read from the run, like
    whether a step was blocked; its parent and direction are still predicted.
    """

    trees: int
    turns: str
    weights: tuple[float, ...]
    wrap: tuple[int, ...]
    norm: str
    caps: tuple[float, ...]
    wrap_new: bool = False
    partial: bool = False
    groups: tuple[tuple[int, ...], ...] = ()

    def __post_init__(self):
        size = len(self.weights)
        if self.trees not in (1, 2) or self.turns not in TURNS:
            raise ValueError("One tree, or two trees with a turn rule")
        if self.trees == 1 and self.turns != "first":
            raise ValueError("A single tree always grows toward the target")
        if size not in DIMENSIONS or len(self.caps) != size:
            raise ValueError("Weights and step limits cover every dimension")
        if self.norm not in NORMS:
            raise ValueError("Unknown step limit")
        if not all(w > 0 for w in self.weights) or not all(c > 0 for c in self.caps):
            raise ValueError("Weights and step limits are positive")
        if any(not 0 <= j < size for j in self.wrap):
            raise ValueError("Wrapped dimensions are dimensions")
        if self.wrap_new and not self.wrap:
            raise ValueError("Only wrapped dimensions can be wrapped back")
        if (self.norm == "groups") != bool(self.groups):
            raise ValueError("A grouped step limit names its groups")
        if self.groups:
            if sorted(j for g in self.groups for j in g) != list(range(size)):
                raise ValueError("Groups split the dimensions")
            if any(len({self.caps[j] for j in g}) != 1 for g in self.groups):
                raise ValueError("A group has one step limit")


@dataclass(frozen=True)
class RrtMapping:
    """Literal paths at one loop site: each tree's nodes and parents, the target,
    and for trees kept in preallocated arrays the counter of rows in use ("" for
    a tree without one; empty when no tree has one)."""

    site: str
    nodes: tuple[str, ...]
    parents: tuple[str, ...]
    target: str
    counts: tuple[str, ...] = ()

    def __post_init__(self):
        if len(self.nodes) != len(self.parents):
            raise ValueError("Every tree maps nodes and parents")
        if self.counts and len(self.counts) != len(self.nodes):
            raise ValueError("A count path (or none) for every tree")
        paths = self.selectors
        if len(set(paths)) != len(paths):
            raise ValueError("Every mapped path is distinct")
        for path in paths:
            check_path(path)

    @property
    def slots(self) -> tuple[tuple[str, str, str], ...]:
        """Per tree: (nodes, parents, count or "")."""
        counts = self.counts or ("",) * len(self.nodes)
        return tuple(zip(self.nodes, self.parents, counts))

    @property
    def selectors(self) -> tuple[str, ...]:
        """Every mapped path."""
        return (*self.nodes, *self.parents, self.target, *filter(None, self.counts))


@dataclass(frozen=True)
class RrtExplanation:
    """Ingredients plus a path-only mapping, frozen as one identity."""

    spec: RrtSpec
    mapping: RrtMapping
    family: str = "rrt"

    def __post_init__(self):
        if self.spec.trees != len(self.mapping.nodes):
            raise ValueError("The mapping names one path pair per tree")

    @property
    def identifier(self) -> str:
        """Stable identity of the entire frozen explanation."""
        return hashlib.sha256(
            json.dumps(asdict(self), sort_keys=True).encode()
        ).hexdigest()[:16]


def rrt_from_data(data: dict) -> RrtExplanation:
    """Load a declarative RRT explanation (JSON lists back to tuples)."""
    spec = dict(data["spec"])
    for key in ("weights", "wrap", "caps"):
        spec[key] = tuple(spec[key])
    spec["groups"] = tuple(tuple(g) for g in spec.get("groups", ()))
    mapping = dict(data["mapping"])
    for key in ("nodes", "parents", "counts"):
        mapping[key] = tuple(mapping.get(key, ()))
    return RrtExplanation(RrtSpec(**spec), RrtMapping(**mapping))


def limit_ratios(steps, caps, spec) -> np.ndarray:
    """How many step limits long each step (a row of differences) is, under a
    spec's norm and groups (or any object with `norm` and `groups`)."""
    scaled = np.abs(np.asarray(steps, dtype=float)) / np.asarray(caps, dtype=float)
    if spec.norm == "max":
        return np.max(scaled, axis=1)
    if spec.norm == "round":
        return np.sqrt(np.sum(scaled**2, axis=1))
    return np.max(
        [np.sqrt(np.sum(scaled[:, list(g)] ** 2, axis=1)) for g in spec.groups], axis=0
    )


@dataclass(frozen=True)
class _Limit:
    """A step limit's shape, for `limit_ratios` before a spec exists."""

    norm: str
    groups: tuple[tuple[int, ...], ...] = ()


class RrtReplay:
    """The abstract RRT: its own copy of every tree, grown by the explanation."""

    def __init__(self, spec: RrtSpec, start: list, links: list | None = None) -> None:
        """`start`: each tree's nodes when the loop starts (roots, or a tree
        already grown); `links`: their parents (default: all roots)."""
        self.spec = spec
        self.weights = np.array(spec.weights, dtype=float)
        self.caps = np.array(spec.caps, dtype=float)
        # Own copies: recorded arrays are updated in place by later frames.
        self.points = [np.array(r, dtype=float) for r in start]
        self.links = [
            (
                np.full(len(r), -1, dtype=np.int64)
                if links is None
                else np.array(links[i], dtype=np.int64)
            )
            for i, r in enumerate(start)
        ]
        self.sizes = [len(r) for r in start]
        # Nodes before these positions were there when the loop started: read
        # from the run, not grown by the search.
        self.initial = self.sizes[:]
        self.depths: list[list[int]] = []
        for tree in self.links:
            depths: list[int] = []
            for parent in tree:
                depths.append(0 if parent < 0 else depths[parent] + 1)
            self.depths.append(depths)
        self.active = 0
        self.done = False
        self.added = 0
        self.connect = 0
        self.samples = 0
        self.truncated = 0
        self.shortened = 0
        self.max_depth = 0
        # (tree, node, other tree, node) where the trees met; and per node, the
        # (visit, mapped slot) of the first checkpoint showing it (None for
        # nodes there at the start and nodes first seen at a loop's end): where
        # an edit can move it.
        self.meeting: tuple[int, int, int, int] | None = None
        self.born: list[list] = [[None] * len(r) for r in start]

    def _difference(self, delta: np.ndarray) -> np.ndarray:
        for j in self.spec.wrap:
            delta[..., j] = _wrap(delta[..., j])
        return delta

    def steps(self, step: np.ndarray) -> float:
        """How many step limits long `step` is (a wrapped difference)."""
        return float(limit_ratios(step[None], self.caps, self.spec)[0])

    def steps_between(self, start, end) -> float:
        """Distance in steering steps, taking the short way around angular axes."""
        return self.steps(self._difference(np.asarray(end, dtype=float) - start))

    def extend(self, tree: int, target: np.ndarray) -> tuple[int, np.ndarray, float]:
        """The node nearest the target, one bounded step from it toward it, and
        how far beyond one step the target was (1.0: reached)."""
        points = self.points[tree][: self.sizes[tree]]
        delta = self._difference(target - points)
        parent = int(np.argmin(np.sum(delta * delta * self.weights, axis=1)))
        near = points[parent]
        step = self._difference(target - near)
        scale = max(self.steps(step), 1.0)
        new = near + step / scale
        if self.spec.wrap_new:
            for j in self.spec.wrap:
                new[j] = _wrap(new[j])
        return parent, new, scale

    def short_of(self, tree: int, parent: int, full: np.ndarray, point) -> bool:
        """`point` lies on the straight way from node `parent` to `full` (where
        the whole step lands), strictly between them."""
        near = self.points[tree][parent]
        whole = self._difference(full - near)
        part = self._difference(np.asarray(point, dtype=float) - near)
        length = float(whole @ whole)
        if length == 0:
            return False
        share = float(part @ whole) / length
        return REACH < share < 1.0 - REACH and _close(part, share * whole)

    def add(self, tree: int, point: np.ndarray, parent: int) -> None:
        """Append a node; the tree's buffer doubles when full."""
        size = self.sizes[tree]
        if size == len(self.points[tree]):
            grown = np.empty((max(2 * size, 8), len(point)))
            grown[:size] = self.points[tree][:size]
            self.points[tree] = grown
            links = np.full(len(grown), -1, dtype=np.int64)
            links[:size] = self.links[tree][:size]
            self.links[tree] = links
        self.points[tree][size] = point
        self.links[tree][size] = parent
        self.sizes[tree] = size + 1
        depth = self.depths[tree][parent] + 1
        self.depths[tree].append(depth)
        self.max_depth = max(self.max_depth, depth)
        self.added += 1

    def holds(self, tree: int, nodes: np.ndarray, links: np.ndarray) -> bool:
        """An observed tree still begins with every node predicted for `tree`."""
        size = self.sizes[tree]
        return (
            len(nodes) >= size
            and bool(np.array_equal(links[:size], self.links[tree][:size]))
            and _close(nodes[:size], self.points[tree][:size])
        )

    def met(self) -> bool:
        """The two trees have met: the search is over."""
        return self.done

    def turn(self) -> None:
        """The trees swap roles after a pass, if the turn rule says so."""
        if self.spec.trees == 2 and self.spec.turns == "alternate":
            self.active = 1 - self.active

    def features(self) -> dict:
        """Effort in nodes: the same keys as a grid search's, plus RRT counts."""
        return {
            "N": sum(self.sizes),
            "M": self.added,
            "expansion_events": self.added,
            "generated_alternatives": self.samples,
            "distinct_generated_states": self.added,
            "max_frontier_size": 0,
            "search_expansions": self.added,
            "reexpansions": 0,
            "cost_improvements": 0,
            "max_expanded_depth": self.max_depth,
            "max_discovery_depth": self.max_depth,
            "unit": "node",
            "samples": self.samples,
            "truncated_steps": self.truncated,
            "shortened_steps": self.shortened,
            "connect_nodes": self.connect,
            "trees_met": self.done,
        }


def _slot(values: dict, slot: tuple[str, str, str], size: int) -> tuple:
    """One mapped tree's nodes in use (an (n, size) array) and their parents."""
    nodes_path, parents_path, count_path = slot
    count = None
    if count_path:
        count = read(values, count_path)
        if type(count) is not int or count < 0:
            raise ValueError("A counter is a whole number")
    nodes = _table(read(values, nodes_path), size, count)
    links = _links(read(values, parents_path), count)
    if nodes is None or links is None:
        raise ValueError("A tree is a table of points with a list of parents")
    if len(nodes) != len(links) or (count is not None and len(nodes) != count):
        raise ValueError("Nodes and parents differ in length")
    return nodes, links


def _order(slots: list, holds, order: list[int]) -> list[int] | None:
    """Which mapped slot holds each tree: the same as before if every tree is
    still there, else the two swapped (code that swaps its tree variables)."""
    options = [order] if len(order) == 1 else [order, order[::-1]]
    for option in options:
        if all(holds(tree, *slots[slot]) for tree, slot in enumerate(option)):
            return option
    return None


def _same_point(observed, predicted: np.ndarray) -> bool:
    return _close(observed, predicted)


def _show(point) -> list[float]:
    return [round(float(v), 6) for v in point]


def _grow(
    engine: RrtReplay, tree: int, target: np.ndarray, nodes: list, parents: list
) -> tuple[dict | None, np.ndarray, float, bool]:
    """Predict the next node of `tree` and compare it with the observed one: the
    mismatch (None if it matches), the node added, the whole step's scale, and
    whether a blocked step stopped short (only with `partial`)."""
    index = engine.sizes[tree]
    parent, new, scale = engine.extend(tree, target)
    seen_parent, seen = int(parents[tree][index]), nodes[tree][index]
    if seen_parent == parent and _same_point(seen, new):
        engine.add(tree, new, parent)
        return None, new, scale, False
    if (
        seen_parent == parent
        and engine.spec.partial
        and engine.short_of(tree, parent, new, seen)
    ):
        point = np.array(seen, dtype=float)
        engine.add(tree, point, parent)
        engine.shortened += 1
        return None, point, scale, True
    return (
        {
            "tree": tree,
            "predicted": {"parent": parent, "node": _show(new)},
            "observed": {"parent": seen_parent, "node": _show(seen)},
        },
        new,
        scale,
        False,
    )


def _pass(
    engine: RrtReplay, target, nodes: list, parents: list
) -> tuple[str, dict] | None:
    """One pass of the loop; a mismatch reason and its details, or None."""
    spec = engine.spec
    added = [len(nodes[t]) - engine.sizes[t] for t in range(spec.trees)]
    active = engine.active
    engine.samples += 1
    if added[active] == 0:
        if any(added):
            return "other_tree_grew_first", {"added": added}
        engine.turn()  # blocked: the policy's collision check refused the node
        return None
    if added[active] != 1:
        return "nodes_per_pass", {"added": added, "active": active}
    if not is_point(target, len(engine.weights)):
        return "target_shape", {"target": repr(target)[:80]}
    goal = np.array(target, dtype=float)
    mismatch, new, scale, short = _grow(engine, active, goal, nodes, parents)
    if mismatch:
        return "node_mismatch", mismatch
    # The step limit is tested only by whole steps toward targets clearly out
    # of reach; a step of exactly the limit can round either way.
    engine.truncated += not short and scale > 1.0 + REACH
    if spec.trees == 2:
        other = 1 - active
        for _ in range(added[other]):
            if engine.done:
                return "ran_past_meeting", {"added": added}
            mismatch, _, scale, short = _grow(engine, other, new, nodes, parents)
            if mismatch:
                return "connect_mismatch", mismatch
            engine.connect += 1
            engine.done = not short and scale <= 1.0
            if engine.done:
                engine.meeting = (
                    active,
                    engine.sizes[active] - 1,
                    other,
                    engine.sizes[other] - 1,
                )
    engine.turn()
    return None


def compare_rrt(
    explanation: RrtExplanation, run: RunRecord, edit=None
) -> tuple[dict, RrtReplay | None]:
    """Grow the abstract trees beside every frame of a run; stop at a mismatch.

    With `edit` (a `move_node` edit, policy_rrt_plans), the run's edited frame
    moves the same node in the engine's copy, and every later node is predicted
    from the moved one.
    """
    spec, mapping = explanation.spec, explanation.mapping
    size = len(spec.weights)
    result: dict = {
        "site": run.site,
        "ordinal": run.ordinal,
        "status": "supported",
        "records": [],
    }
    engine: RrtReplay | None = None
    passes = 0

    def reject(reason: str, **extra) -> tuple[dict, None]:
        result.update(status="rejected", reason=reason, step=passes, **extra)
        return result, None

    try:
        frames = run.capture.frames(arrays=True)
        _, values = next(frames)
        slots = [_slot(values, slot, size) for slot in mapping.slots]
        if not all(_forest(links) for _, links in slots):
            return reject("configuration_mismatch", detail="links point forward")
        engine = RrtReplay(
            spec, [nodes for nodes, _ in slots], [links for _, links in slots]
        )
        order: list[int] | None = list(range(spec.trees))
        visit = 0
        for kind, values in frames:
            if kind == "edited":
                if edit is None or edit.operation != "move_node":
                    raise ValueError("Unexpected edit frame")
                tree = (order or []).index(
                    [nodes for nodes, _, _ in mapping.slots].index(edit.selector)
                )
                engine.points[tree][edit.cell[0]] = np.array(edit.entry, dtype=float)
                slots = [_slot(values, slot, size) for slot in mapping.slots]
                order = _order(slots, engine.holds, order or [])
                if order is None:
                    return reject("edit_mismatch")
                continue
            visit += kind == "visit"
            if engine.done:
                return reject("ran_past_meeting", checkpoint=kind)
            slots = [_slot(values, slot, size) for slot in mapping.slots]
            order = _order(slots, engine.holds, order or [])
            if order is None:
                return reject("tree_changed")
            nodes = [slots[slot][0] for slot in order]
            parents = [slots[slot][1] for slot in order]
            grew = any(len(n) != s for n, s in zip(nodes, engine.sizes))
            # A loop's last transition may have no pass in it (a while loop's
            # final false test) or a blocked one; neither changes the trees.
            if grew or kind not in ENDINGS:
                target = read(values, mapping.target) if grew else None
                before = engine.sizes[:]
                failure = _pass(engine, target, nodes, parents)
                passes += 1
                if failure:
                    return reject(failure[0], detail=failure[1], checkpoint=kind)
                for tree, count in enumerate(before):
                    born = (visit, order[tree]) if kind == "visit" else None
                    engine.born[tree].extend([born] * (engine.sizes[tree] - count))
                if passes <= KEEP_RECORDS:
                    result["records"].append(
                        {"step": passes, "checkpoint": kind, "sizes": engine.sizes[:]}
                    )
            if engine.met() and kind not in ENDINGS:
                return reject("ran_past_meeting", checkpoint=kind)
        if not run.exited:
            return reject("no_termination_checkpoint")
    except StopIteration:
        return reject("empty_run")
    except ERRORS as exc:
        return reject("decode_or_alignment", error=f"{type(exc).__name__}: {exc}")
    result.update(
        steps=passes,
        reached_goal=engine.done if spec.trees == 2 else None,
        features=engine.features(),
    )
    return result, engine


# ---------------------------------------------------------------- bindings ---


def _counters(found: dict) -> dict[str, int]:
    """Whole numbers by path, including the items of short lists or tuples of
    whole numbers (`ns[0]`): where a preallocated tree counts its rows."""
    counters: dict[str, int] = {}
    for path, value in found.items():
        if type(value) is int:
            counters[path] = value
        elif (
            type(value) in (list, tuple)
            and 0 < len(value) <= COUNTERS
            and all(type(v) is int for v in value)
        ):
            counters.update((f"{path}[{i}]", v) for i, v in enumerate(value))
    return counters


def _tree_slots(values: dict) -> dict[tuple[str, str, str], int]:
    """(nodes, parents, count or "") -> point size, for trees: the parents in
    use link every node to a root marker or an earlier node (roots only, or a
    tree already grown before the loop). Without a counter the nodes and
    parents are equally long; a numpy table with a counter uses its first
    `count` rows (at least one, fewer than the table holds)."""
    found = walk(values)
    tables = {}
    for path, value in found.items():
        if type(value) is np.ndarray:
            if value.ndim == 2 and value.shape[1] in DIMENSIONS:
                tables[path] = value.shape[1]
        elif size := _point_list(value):
            tables[path] = size
    links = {
        path: value
        for path, value in found.items()
        if (type(value) is np.ndarray and value.ndim == 1 and value.dtype.kind == "i")
        or (type(value) in (list, tuple) and value and _parent_list(value))
    }
    counters = _counters(found)
    slots = {}
    for nodes, size in tables.items():
        table = found[nodes]
        for parents, link in links.items():
            if len(table) == len(link) and _forest(link):
                slots[(nodes, parents, "")] = size
            if type(table) is not np.ndarray:
                continue
            for count, used in counters.items():
                if 1 <= used < len(table) and used <= len(link):
                    if _forest(link[:used]):
                        slots[(nodes, parents, count)] = size
    return slots


def _live_size(values: dict, slot: tuple[str, str, str]) -> Any:
    nodes, _, count = slot
    try:
        return read(values, count) if count else len(read(values, nodes))
    except ERRORS:
        return None


def _inside(path: str, containers) -> bool:
    return any(path == c or path.startswith(c + "[") for c in containers)


def rrt_bindings(runs: list[RunRecord]) -> list[dict]:
    """Shape-only tree roles common to every development run of a part.

    A tree is a forest of parent links at the run's first checkpoint (see
    `_tree_slots`) and grows in some development run. The target is a
    point-valued path after the first pass, outside every tree.
    """
    slots: dict | None = None
    targets: dict | None = None
    grown: set = set()
    for run in runs:
        frames = run.capture.frames(arrays=True)
        _, values = next(frames)
        found = _tree_slots(values)
        slots = (
            found
            if slots is None
            else {k: v for k, v in slots.items() if found.get(k) == v}
        )
        if not slots:
            return []
        start = {slot: _live_size(values, slot) for slot in slots}
        second = next(frames, None)
        if second is None:
            continue
        kind, values = second
        containers = {p for slot in slots for p in slot[:2]}
        points = {
            p: len(v)
            for p, v in walk(values).items()
            if is_point(v) and not _inside(p, containers)
        }
        if not (kind in ENDINGS and not points):  # else no pass ran
            targets = (
                points
                if targets is None
                else {k: v for k, v in targets.items() if points.get(k) == v}
            )
        for _, values in chain([second], frames):
            if len(grown) == len(start):
                break
            grown.update(
                slot
                for slot, size in start.items()
                if slot not in grown and _live_size(values, slot) != size
            )
    slots = {k: v for k, v in (slots or {}).items() if k in grown}
    if not slots or not targets:
        return []
    roles = []
    trees = sorted(slots)
    for tree in trees:
        for target in sorted(t for t, s in targets.items() if s == slots[tree]):
            roles.append({"trees": (tree,), "target": target, "size": slots[tree]})
    for first, second_tree in permutations(trees, 2):
        if slots[first] != slots[second_tree] or set(filter(None, first)) & set(
            second_tree
        ):
            continue
        for target in sorted(t for t, s in targets.items() if s == slots[first]):
            roles.append(
                {
                    "trees": (first, second_tree),
                    "target": target,
                    "size": slots[first],
                }
            )
    return roles


# ----------------------------------------------------------------- fitting ---


def _shortest_between(low: float, high: float) -> float | None:
    """The shortest positive decimal in [low, high], up to rounding at both ends."""
    low = max(low - TOL * max(1.0, abs(low)), 0.0)
    high = high + TOL * max(1.0, abs(high))
    if low > high:
        return None
    for digits in range(0, 13):
        scale = 10**digits
        value = max(math.ceil(low * scale), 1) / scale
        if value <= high:
            return value
    return None


def _places(value: float) -> int:
    """Digits after the decimal point of a short decimal."""
    text = f"{value:.12f}".rstrip("0")
    return len(text.split(".")[1]) if "." in text else 0


def _weight(low: float, high: float) -> float | None:
    """The angle weight: the shortest decimal in [low, high], or the square of
    the shortest decimal factor in [sqrt(low), sqrt(high)] (code often scales
    the angle difference, `d[2] * 0.25`, before squaring). Fewer digits wins; a
    factor wins ties."""
    direct = _shortest_between(low, high)
    factor = _shortest_between(math.sqrt(max(low, 0.0)), math.sqrt(high))
    if factor is None:
        return direct
    if direct is None or _places(factor) <= _places(direct):
        return _snap(factor * factor)
    return direct


def _snap(raw: float) -> float:
    """The shortest decimal within rounding of a measured constant."""
    for digits in range(1, 18):
        value = float(f"{raw:.{digits}g}")
        if math.isclose(value, raw, rel_tol=TOL, abs_tol=1e-12):
            return value
    return raw


def _grows_from(trees: list, tree: int, nodes: np.ndarray, links) -> bool:
    """Observed nodes and links still begin with `trees[tree]`."""
    return _extends(trees[tree], nodes, links)


def _extends(old: tuple, nodes: np.ndarray, links: np.ndarray) -> bool:
    """A tree observed now still begins with the tree observed before."""
    size = len(old[0])
    return (
        len(nodes) >= size
        and bool(np.array_equal(nodes[:size], old[0]))
        and bool(np.array_equal(links[:size], old[1]))
    )


def _observed(role: dict, runs: list[RunRecord]) -> list[tuple]:
    """(table, index, parent, aims) for every node the development runs added.

    `table[0]` is the node's tree as it stood when the run ended. Trees only
    grow within a run (checked frame by frame), so its first `index` rows are
    the nodes the new one could have grown from, and row `index` is the node.
    The aims are the pass's target and the nodes the other tree added in the
    same pass (a connect step heads for one of them).
    """
    slots, size = role["trees"], role["size"]
    found: list[tuple] = []
    for run in runs:
        frames = run.capture.frames(arrays=True)
        try:
            _, values = next(frames)
            known = [_copied(_slot(values, slot, size)) for slot in slots]
        except (StopIteration, *ERRORS):
            continue
        tables = [[nodes] for nodes, _ in known]
        order: list[int] | None = list(range(len(slots)))
        for count, (_, values) in enumerate(frames):
            if count >= FIT_RUNS_FRAMES:
                break
            try:
                observed = [_slot(values, slot, size) for slot in slots]
                target = read(values, role["target"])
            except ERRORS:
                break  # not a tree under this role
            before = known
            order = _order(observed, partial(_grows_from, before), order or [])
            if order is None:
                break
            known = [_copied(observed[slot]) for slot in order]
            added = [range(len(old[0]), len(new[0])) for old, new in zip(before, known)]
            for tree, (nodes, links) in enumerate(known):
                tables[tree][0] = nodes
                aims = [target] + [
                    tuple(float(v) for v in known[other][0][i])
                    for other in range(len(known))
                    if other != tree
                    for i in added[other]
                ]
                found.extend(
                    (tables[tree], i, int(links[i]), aims)
                    for i in added[tree]
                    if 0 <= links[i] < i
                )
    return found


def _copied(tree: tuple) -> tuple:
    return tree[0].copy(), tree[1].copy()


def _aimed(near, point, aims, wrap) -> tuple | None:
    """The aim the step from `near` to `point` heads for, the step, and whether
    the step stopped short of the aim."""
    step = np.subtract(point, near, dtype=float)
    for j in wrap:
        step[j] = _wrap(step[j])
    length = float(np.linalg.norm(step))
    if length == 0:
        return None
    for aim in aims:
        if not is_point(aim, len(point)):
            continue
        delta = np.subtract(aim, near, dtype=float)
        for j in wrap:
            delta[j] = _wrap(delta[j])
        reach = float(np.linalg.norm(delta))
        if reach == 0 or reach + 1e-9 < length:
            continue
        if float(np.linalg.norm(delta / reach - step / length)) < 1e-6:
            return aim, step, reach > length * (1.0 + REACH)
    return None


def _angle_choices(observed: list[tuple], size: int) -> list[tuple[int, ...]]:
    """Which dimensions to treat as angles: none, or some of those in which an
    aim lay more than half a turn from the node a step left from, so that
    wrapping the difference could change a choice. Every subset of up to
    WRAP_CHOICES such dimensions; with more, none, each one, or all."""
    far = np.zeros(size, dtype=bool)
    for table, _, parent, aims in observed:
        near = table[0][parent]
        for aim in aims:
            if is_point(aim, size):
                far |= np.abs(np.subtract(aim, near, dtype=float)) > math.pi
    dimensions = [int(j) for j in np.flatnonzero(far)]
    if len(dimensions) <= WRAP_CHOICES:
        return [
            tuple(c)
            for k in range(len(dimensions) + 1)
            for c in combinations(dimensions, k)
        ]
    return [(), *((j,) for j in dimensions), tuple(dimensions)]


class _Nearest:
    """Nearest-node weights under which every observed parent was the node
    nearest its aim.

    Each observed choice says: for every other node, the weighted sum of
    squared differences to the aim was no smaller than the parent's. That is
    linear in the weights. Only ratios matter, so the first weight is 1. Each
    other weight's range is found by a linear program over the comparisons that
    bind, collected by checking the program's answer against every observed
    choice and adding each comparison it gets wrong (cutting planes). The
    weights are then fixed one at a time, each to the shortest number in its
    range given the ones before, as `_weight` writes it.
    """

    def __init__(self, steps: list[tuple], size: int, wrap: tuple) -> None:
        self.steps = steps  # (table, index, parent, aim)
        self.size = size
        self.wrap = wrap
        self.rows: list[np.ndarray] = []
        self.seen: set[tuple[int, int]] = set()
        self.cache: dict[int, np.ndarray] = {}
        self.cached = 0

    def _squares(self, k: int) -> np.ndarray:
        """Squared differences from each candidate node to step k's aim."""
        if k in self.cache:
            return self.cache[k]
        table, index, _, aim = self.steps[k]
        delta = np.subtract(aim, table[0][:index], dtype=float)
        for j in self.wrap:
            delta[:, j] = _wrap(delta[:, j])
        squares = delta * delta
        if self.cached + squares.size <= DISTANCE_CACHE:
            self.cache[k] = squares
            self.cached += squares.size
        return squares

    def wrong(self, weights: np.ndarray) -> list[np.ndarray]:
        """New comparison rows from the observed choices these weights get wrong."""
        rows = []
        for k, (_, _, parent, _) in enumerate(self.steps):
            squares = self._squares(k)
            scores = squares @ weights
            best = int(np.argmin(scores))
            if scores[best] >= scores[parent] - TOL * max(1.0, abs(scores[parent])):
                continue
            if (k, best) not in self.seen:
                self.seen.add((k, best))
                rows.append(squares[parent] - squares[best])
        return rows

    def bound(self, fixed: dict[int, float], j: int, upper: bool) -> float | None:
        """The smallest (or largest) weight j allows, given the fixed ones;
        None when no weights explain every choice."""
        # pylint: disable-next=import-outside-toplevel
        from scipy.optimize import linprog  # only fitting a sampling tree needs it

        free = [k for k in range(1, self.size) if k not in fixed]
        goal = np.zeros(len(free))
        goal[free.index(j)] = -1.0 if upper else 1.0
        weights = np.ones(self.size)
        for k, value in fixed.items():
            weights[k] = value
        limits = [(0.0, WEIGHT_CEILING)] * len(free)
        for _ in range(CUTS):
            if self.rows:
                rows = np.array(self.rows)
                known = rows[:, [0, *fixed]] @ weights[[0, *fixed]]
                result = linprog(
                    goal,
                    A_ub=rows[:, free],
                    b_ub=-known,
                    bounds=limits,
                    method="highs",
                )
            else:
                result = linprog(goal, bounds=limits, method="highs")
            if result.status != 0:
                return None
            weights[free] = result.x
            rows_added = self.wrong(weights)
            if not rows_added:
                return float(weights[j])
            self.rows.extend(rows_added)
        return None

    def fit(self) -> list[tuple[tuple[float, ...], list]]:
        """Candidate weights, each with every weight's range when it was fixed;
        empty when no weights explain every observed choice.

        A weight is 1 (the dimension counts like the first) unless that is
        ruled out: every weight that can be 1, given the ones fixed before it,
        is fixed to 1 first. The others are fixed in order, each written both
        ways code tends to write one (`_written`): every combination is a
        candidate (at most WEIGHT_CANDIDATES), and probes and held-out runs
        decide between them.
        """
        fixed: dict[int, float] = {}
        ranges: dict[int, list[float]] = {}
        for j in range(1, self.size):
            low = self.bound(fixed, j, upper=False)
            high = self.bound(fixed, j, upper=True)
            if low is None or high is None:
                return []
            if low - TOL <= 1.0 <= high + TOL:
                fixed[j], ranges[j] = 1.0, [low, high]
        partial_fits = [(fixed, ranges)]
        for j in range(1, self.size):
            if j in fixed:
                continue
            grown = []
            for done, spans in partial_fits:
                low = self.bound(done, j, upper=False)
                high = self.bound(done, j, upper=True)
                if low is None or high is None:
                    continue
                for value in _written(max(low, 0.0), high):
                    grown.append(({**done, j: value}, {**spans, j: [low, high]}))
            partial_fits = grown[:WEIGHT_CANDIDATES]
        order = range(1, self.size)
        return [
            ((1.0, *(done[j] for j in order)), [spans[j] for j in order])
            for done, spans in partial_fits
        ]


def _written(low: float, high: float) -> list[float]:
    """A weight's range written the two ways code tends to write a weight: the
    shortest decimal in it, and the square of the shortest decimal factor
    (`(d * 0.45) ** 2`); `_weight`'s choice first."""
    first = _weight(low, high)
    direct = _shortest_between(low, high)
    factor = _shortest_between(math.sqrt(max(low, 0.0)), math.sqrt(high))
    values = [first, direct, None if factor is None else _snap(factor * factor)]
    found: list[float] = []
    for value in values:
        if value is not None and value > 0 and value not in found:
            found.append(value)
    return found


def _as_written(value: float) -> float:
    """A measured ratio as code writes it: itself, or the square of a factor
    (`(d * 0.45) ** 2`), whichever is shorter (a factor wins ties)."""
    direct, factor = _snap(value), _snap(math.sqrt(value))
    if _places(factor) <= _places(direct):
        return _snap(factor * factor)
    return direct


def _radii(cut: list[np.ndarray], moves: np.ndarray) -> tuple | None:
    """The radii of a round step limit, one per dimension.

    Every whole step toward a target out of reach is one limit long: summed
    over dimensions, (difference / radius)^2 is 1. A plain length (equal radii)
    when every step that stopped short of its target is equally long. Otherwise
    radii are solved from those steps (linear in 1 / radius^2); steps a
    collision cut further short lie inside the limit, so while the steps do not
    all lie on one limit, the one furthest inside is set aside, and every
    set-aside step must end up inside. The radii are written as one length and
    per-dimension ratios when that still fits every step. A dimension no step
    moved in gets the first moving one's radius. With no step short of its
    target, the longest step (the limit is then untested). None when the steps
    lie on no such limit.
    """
    size = moves.shape[1]
    if not cut:
        return (_snap(float(np.max(np.linalg.norm(moves, axis=1)))),) * size
    steps = np.abs(np.array(cut))
    plain = np.linalg.norm(steps, axis=1)
    if np.all(np.abs(plain - plain.max()) <= REACH * plain.max()):
        return (_snap(float(plain.max())),) * size
    squares = steps**2
    moving = np.flatnonzero(np.any(squares > 0, axis=0))
    kept = np.ones(len(steps), dtype=bool)
    while kept.sum() > len(moving):
        used = squares[kept][:, moving]
        if np.linalg.matrix_rank(used) < len(moving):
            return None
        solution = np.linalg.lstsq(used, np.ones(len(used)), rcond=None)[0]
        if np.any(solution <= 0):
            return None
        lengths = squares[:, moving] @ solution
        if np.all(np.abs(lengths[kept] - 1.0) <= REACH):
            if np.any(lengths > 1.0 + REACH):
                return None
            break
        inside = np.flatnonzero(kept)
        kept[inside[np.argmin(lengths[inside])]] = False
    else:
        return None
    inverse = np.full(size, solution[0])
    inverse[moving] = solution
    raw = tuple(float(v) for v in 1.0 / np.sqrt(inverse))
    length = _snap(raw[moving[0]])
    written = tuple(
        length / math.sqrt(_as_written(float(inverse[j] / inverse[moving[0]])))
        for j in range(size)
    )
    return written if _within(steps, written, kept) else raw


def _within(steps: np.ndarray, radii, on: np.ndarray) -> bool:
    """The steps marked `on` are one round limit long, the others no longer."""
    lengths = np.sum((steps / np.asarray(radii, dtype=float)) ** 2, axis=1)
    return bool(
        np.all(np.abs(lengths[on] - 1.0) <= REACH) and np.all(lengths <= 1.0 + REACH)
    )


def _shortened(cut: list[np.ndarray], caps, limit) -> bool:
    """Some step stopped short of both its target and the step limit: a
    collision cut it, and the policy kept the free part."""
    if not cut or caps is None or min(caps) <= 0:
        return False
    return bool(np.any(limit_ratios(np.array(cut), caps, limit) < 1.0 - REACH))


def _partitions(items: list) -> Iterator[list[list]]:
    """Every way to split `items` into groups."""
    if not items:
        yield []
        return
    first, rest = items[0], items[1:]
    for smaller in _partitions(rest):
        for i, group in enumerate(smaller):
            yield smaller[:i] + [[first, *group]] + smaller[i + 1 :]
        yield [[first], *smaller]


def _grouped(cut: list[np.ndarray], moves: np.ndarray) -> list[tuple]:
    """Grouped step limits that fit: (groups, caps, some step cut short).

    Each group of dimensions has one plain length, and a step is as many
    limits long as its longest group. Box (every dimension alone) and one
    plain length are the two extremes, fitted elsewhere; every grouping in
    between is tried for points of up to PARTITION_DIMENSIONS numbers. A
    group's limit is its longest observed step. Kept: groupings under which
    the steps that stopped short of their target end on the limit at least as
    often as inside it (inside: a collision cut them).
    """
    size = moves.shape[1]
    if size > PARTITION_DIMENSIONS or not cut:
        return []
    steps = np.abs(np.array(cut))
    found = []
    for partition in _partitions(list(range(size))):
        if len(partition) in (1, size):
            continue
        groups = tuple(sorted(tuple(sorted(g)) for g in partition))
        caps = [0.0] * size
        for group in groups:
            length = _snap(float(np.max(np.linalg.norm(moves[:, group], axis=1))))
            for j in group:
                caps[j] = length
        if min(caps) <= 0:
            continue
        ratios = limit_ratios(steps, caps, _Limit("groups", groups))
        on = int(np.sum(np.abs(ratios - 1.0) <= REACH))
        inside = int(np.sum(ratios < 1.0 - REACH))
        if on and inside <= on:
            found.append((groups, tuple(caps), bool(inside)))
    return found


def fit_rrt(role: dict, runs: list[RunRecord], notes: dict | None = None) -> list[dict]:
    """Proposed ingredients, one set per choice of angle dimensions that heads
    as many observed steps straight for an aim as any choice does. Empty when
    no step was observed, or no weights make every observed parent the nearest
    node. `notes["aimed"]` adds up the steps seen heading for an aim."""
    size = role["size"]
    observed = _observed(role, runs)
    choices = {}
    for wrap in _angle_choices(observed, size):
        steps = []
        for table, index, parent, aims in observed:
            nodes = table[0]
            aimed = _aimed(nodes[parent], nodes[index], aims, wrap)
            if aimed is not None:
                steps.append((table, index, parent, *aimed))
        choices[wrap] = steps
    most = max((len(steps) for steps in choices.values()), default=0)
    if notes is not None:
        notes["aimed"] = notes.get("aimed", 0) + most
    fits = []
    for wrap, steps in choices.items():
        if not steps or len(steps) < most:
            continue
        candidates = _Nearest([s[:4] for s in steps], size, wrap).fit()
        if not candidates:
            continue
        moves = np.array([np.abs(s[4]) for s in steps])
        cut = [s[4] for s in steps if s[5]]
        caps = {
            "max": tuple(_snap(float(c)) for c in moves.max(axis=0)),
            "round": _radii(cut, moves),
        }
        limits = [
            (norm, (), caps[norm], _shortened(cut, caps[norm], _Limit(norm)))
            for norm in ("max", "round")
            if caps[norm] is not None
        ]
        limits += [("groups", g, c, short) for g, c, short in _grouped(cut, moves)]
        for weights, ranges in candidates:
            fits.append(
                {
                    "wrap": wrap,
                    "weights": weights,
                    "caps": caps,
                    "limits": limits,
                    "steps": len(steps),
                    "weight_ranges": ranges,
                }
            )
    return fits


def mostly_read(explanation: RrtExplanation, results: list[dict]) -> bool:
    """A partial explanation that reads more step lengths than it tests.

    A step a collision cut short is read from the run, and it can hide a step
    limit fitted too large; only whole steps ending at the limit test it. So
    an explanation that keeps blocked steps short is accepted only if whole
    steps at the limit are at least as many as the steps it read.
    """
    if not explanation.spec.partial:
        return False
    tested = sum(r["features"]["truncated_steps"] for r in results)
    return sum(r["features"]["shortened_steps"] for r in results) > tested


def fewest_read(found: list[tuple[RrtExplanation, list[dict]]]) -> list:
    """Of explanations supported on every run (with their comparisons), those
    that read the fewest step lengths from the runs: a step a collision kept
    short is accepted, not predicted. Among equals, those that allow no such
    step at all, and then those whose target is a variable's value at the
    checkpoint rather than an earlier value in the pass (`q` over `q@0`)."""
    keys = [
        (
            sum(r["features"]["shortened_steps"] for r in results),
            e.spec.partial,
            "@" in e.mapping.target,
        )
        for e, results in found
    ]
    fewest = min(keys, default=None)
    return [e for (e, _), key in zip(found, keys) if key == fewest]


def rrt_proposals(
    site: str, roles: list[dict], runs: list[RunRecord], notes: dict | None = None
) -> Iterator:
    """Every role with each fitted ingredient set, step limit and turn rule;
    blocked steps that keep their free part only where a development step
    stopped short of the limit (`notes` as in `fit_rrt`)."""
    seen: set = set()
    for role in roles:
        trees = len(role["trees"])
        counts = tuple(c for _, _, c in role["trees"])
        mapping = RrtMapping(
            site,
            tuple(n for n, _, _ in role["trees"]),
            tuple(p for _, p, _ in role["trees"]),
            role["target"],
            counts if any(counts) else (),
        )
        for fit in fit_rrt(role, runs, notes):
            for norm, groups, caps, shortened in fit["limits"]:
                if any(c <= 0 for c in caps):
                    continue
                options = product(
                    (False, True) if fit["wrap"] else (False,),
                    TURNS if trees == 2 else ("first",),
                    (False, True) if shortened else (False,),
                )
                for wrap_new, turns, keeps_free_part in options:
                    explanation = RrtExplanation(
                        RrtSpec(
                            trees,
                            turns,
                            fit["weights"],
                            fit["wrap"],
                            norm,
                            caps,
                            wrap_new,
                            keeps_free_part,
                            groups,
                        ),
                        mapping,
                    )
                    if explanation.identifier not in seen:
                        seen.add(explanation.identifier)
                        yield explanation
