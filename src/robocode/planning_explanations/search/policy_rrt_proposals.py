"""Locate and freeze the numerical steering computations an RRT candidate replaces."""

import ast
import keyword
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass

from .policy_rrt import RrtExplanation
from .policy_runner import RECORDER, PolicyProgram, import_aliases
from .selectors import path_steps


def _names(statements, context) -> set[str]:
    return {
        n.id
        for stmt in statements
        for n in ast.walk(stmt)
        if isinstance(n, ast.Name) and isinstance(n.ctx, context)
    }


def _stored_name(loop, path: str) -> str | None:
    """The value appended to a mapped table or assigned to its next row."""
    table = ast.dump(ast.parse(path, mode="eval").body)
    found = set()
    for stmt in ast.walk(loop):
        if isinstance(stmt, ast.Call) and isinstance(stmt.func, ast.Attribute):
            if (
                stmt.func.attr == "append"
                and ast.dump(stmt.func.value) == table
                and len(stmt.args) == 1
            ):
                found.add(ast.unparse(stmt.args[0]))
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if (
                    isinstance(target, ast.Subscript)
                    and ast.dump(target.value) == table
                ):
                    found.add(ast.unparse(stmt.value))
    return next(iter(found)) if len(found) == 1 else None


@dataclass(frozen=True)
class ProposalBinding:
    """The straight-line statements computing a parent index and a proposed point."""

    first: int
    stop: int
    parent: str
    point: str

    def __post_init__(self) -> None:
        if not 0 <= self.first < self.stop or self.parent == self.point:
            raise ValueError("Invalid RRT proposal binding")
        if not all(
            name.isidentifier() and not keyword.iskeyword(name)
            for name in (self.parent, self.point)
        ):
            raise ValueError("The proposed point and parent must be local variables")

    def patch(self, loop, site) -> None:
        """Replace the bound statements only when the replay supplies a proposal."""
        if self.stop > len(loop.body):
            raise ValueError("Frozen RRT proposal is outside its sampling loop")
        branch = ast.parse(
            f"if (__m8_propose__ := {RECORDER}.proposal_for({site!r})) is not None:\n"
            f"    {self.parent}, {self.point} = __m8_propose__(locals())"
        ).body[0]
        assert isinstance(branch, ast.If)
        branch.orelse = loop.body[self.first : self.stop]
        ast.copy_location(branch, branch.orelse[0])
        loop.body[self.first : self.stop] = [branch]


def _proposal_slice(body: list, start: int, outputs: set, target: str) -> tuple | None:
    """Follow local assignments backwards, keeping the sampler and unrelated code."""
    assigned: set[str] = set()
    for last in range(start, len(body)):
        stmt = body[last]
        if isinstance(stmt, ast.Assign):
            assigned.update(_names(stmt.targets, ast.Store))
        if not outputs <= assigned:
            continue
        needed, bound, used = set(outputs), set(), []
        for i in range(last, start - 1, -1):
            stmt = body[i]
            if not isinstance(stmt, ast.Assign):
                continue
            writes = _names(stmt.targets, ast.Store)
            if writes & needed:
                if any(
                    isinstance(n, (ast.Subscript, ast.Attribute))
                    for dest in stmt.targets
                    for n in ast.walk(dest)
                ):
                    return None
                used.append(i)
                bound.update(writes)
                needed.difference_update(writes)
                needed.update(_names([stmt.value], ast.Load))
        if (
            not used
            or used != list(range(last, used[-1] - 1, -1))
            or target not in needed
        ):
            return None
        return used[-1], last + 1, bound
    return None


def _numeric_only(tree, statements, paths: tuple, target: str, receiver: str) -> bool:
    """Restrict the replacement to numeric code on the mapped tree and sample."""
    aliases = import_aliases(tree)
    helpers: dict[str, list[ast.FunctionDef]] = defaultdict(list)
    for definition in ast.walk(tree):
        if isinstance(definition, ast.FunctionDef):
            helpers[definition.name].append(definition)
    builtins = {
        "abs",
        "enumerate",
        "float",
        "int",
        "len",
        "list",
        "max",
        "min",
        "range",
        "sum",
        "tuple",
        "zip",
    }
    numpy_functions = {
        "numpy." + name
        for name in (
            "abs",
            "argmin",
            "array",
            "asarray",
            "clip",
            "dot",
            "hypot",
            "linalg.norm",
            "max",
            "maximum",
            "min",
            "minimum",
            "sqrt",
            "sum",
        )
    }

    def numeric(block, allowed, owner, seen, mapped=()) -> bool:
        nodes = [n for stmt in block for n in ast.walk(stmt)]
        reads = _names(block, ast.Load)
        locals_ = _names(block, ast.Store) | {
            n.arg for n in nodes if isinstance(n, ast.arg)
        }
        allowed = allowed | locals_ | builtins | set(aliases)
        calls = {call.func for call in nodes if isinstance(call, ast.Call)}
        for func in calls:
            name = ast.unparse(func)
            if name in builtins:
                continue
            root, _, rest = name.partition(".")
            library = ".".join(filter(None, (aliases.get(root, ""), rest)))
            if library.startswith("math.") or library in numpy_functions:
                continue
            method = (
                isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.value.id == owner
            )
            key = func.attr if method and isinstance(func, ast.Attribute) else name
            if len(helpers[key]) != 1 or key in seen:
                return False
            helper = helpers[key][0]
            args = [
                a.arg
                for a in (
                    *helper.args.posonlyargs,
                    *helper.args.args,
                    *helper.args.kwonlyargs,
                )
            ]
            if not numeric(
                helper.body,
                set(args),
                args[0] if args and method else None,
                seen | {key},
            ):
                return False
            allowed.add(root)
        for node in nodes:
            if isinstance(
                node,
                (
                    ast.Global,
                    ast.Nonlocal,
                    ast.Delete,
                    ast.AugAssign,
                    ast.Raise,
                    ast.Try,
                    ast.With,
                    ast.Yield,
                ),
            ):
                return False
            if isinstance(node, ast.keyword) and node.arg in ("out", None):
                return False
            if isinstance(node, (ast.Attribute, ast.Subscript)) and isinstance(
                node.ctx, ast.Store
            ):
                return False
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == owner
                and node not in calls
                and ast.dump(node) not in mapped
            ):
                return False
        return reads <= allowed

    inputs = {path_steps(path)[0] for path in paths} | {target}
    mapped = {
        ast.dump(n)
        for path in paths
        for n in ast.walk(ast.parse(path, mode="eval"))
        if isinstance(n, ast.Attribute)
    }
    return numeric(statements, inputs, receiver, set(), mapped)


@dataclass(frozen=True)
class SteeringCall:
    """A numerical call's position, target argument and unpacked result size."""

    line: int
    column: int
    target_arg: int
    arity: int

    def __post_init__(self):
        if self.target_arg not in (0, 1) or self.arity not in (2, 3):
            raise ValueError("Invalid RRT-Connect steering binding")

    def patch(self, loop, site, phase) -> None:
        """Call the candidate at this source position on the designated replay."""
        for stmt in ast.walk(loop):
            if not isinstance(stmt, ast.Assign):
                continue
            call = stmt.value
            if not isinstance(call, ast.Call) or (call.lineno, call.col_offset) != (
                self.line,
                self.column,
            ):
                continue
            branch = ast.parse(
                f"__m8_steer__(locals(), {phase!r}, nodes, target)[:{self.arity}] "
                f"if (__m8_steer__ := {RECORDER}.proposal_for({site!r})) is not None "
                "else original",
                mode="eval",
            ).body
            assert isinstance(branch, ast.IfExp) and isinstance(
                branch.body, ast.Subscript
            )
            invoke = branch.body.value
            assert isinstance(invoke, ast.Call)
            invoke.args[-2:] = [
                call.args[1 - self.target_arg],
                call.args[self.target_arg],
            ]
            branch.orelse = call
            stmt.value = ast.copy_location(branch, call)
            return
        raise ValueError("Frozen steering call is outside its sampling loop")


@dataclass(frozen=True)
class ConnectBinding:
    """The active step towards a sample and repeated opposite steps towards its tip."""

    extend: SteeringCall
    connect: SteeringCall

    def patch(self, loop, site) -> None:
        """Enable both halves of this frozen steering binding."""
        self.extend.patch(loop, site, "extend")
        self.connect.patch(loop, site, "connect")


def _connect_binding(tree, loop, target, receiver) -> ConnectBinding | None:
    # Infer roles from data flow, including aliased tables and slices of arrays.
    # Keep sampling, mutation, collision predicates and control flow live.
    def calls(block, aim) -> Iterator[tuple[ast.Assign, str, SteeringCall]]:
        for stmt in ast.walk(block):
            if not isinstance(stmt, ast.Assign) or len(stmt.targets) != 1:
                continue
            dest, call = stmt.targets[0], stmt.value
            if not (
                isinstance(dest, (ast.Tuple, ast.List))
                and len(dest.elts) in (2, 3)
                and all(isinstance(x, ast.Name) for x in dest.elts)
                and isinstance(call, ast.Call)
                and len(call.args) == 2
                and not call.keywords
            ):
                continue
            for arg, expr in enumerate(call.args):
                if not isinstance(expr, ast.Name) or expr.id != aim:
                    continue
                table = call.args[1 - arg]
                if not isinstance(table, (ast.Name, ast.Subscript, ast.Attribute)):
                    continue
                inputs = tuple(_names([table], ast.Load))
                if not _numeric_only(tree, [stmt], inputs, aim, receiver):
                    continue
                tip = dest.elts[1]
                assert isinstance(tip, ast.Name)
                yield stmt, tip.id, SteeringCall(
                    call.lineno, call.col_offset, arg, len(dest.elts)
                )

    matches: list[ConnectBinding] = []
    for outer, tip, active in calls(loop, target):
        for inner in ast.walk(loop):
            if inner is loop or not isinstance(inner, (ast.For, ast.While)):
                continue
            if inner.lineno <= outer.lineno:
                continue
            matches.extend(
                ConnectBinding(active, other) for _, _, other in calls(inner, tip)
            )
    return matches[0] if len(matches) == 1 else None


def find_proposal(
    program: PolicyProgram, explanation: RrtExplanation
) -> ProposalBinding | ConnectBinding | None:
    """Find a replaceable numerical proposal by data flow on the frozen source."""
    mapping = explanation.mapping
    info = program.sites[mapping.site]
    source = (
        program.modules[info["file"][:-3]].source
        if info.get("file")
        else program.source
    )
    tree = ast.parse(source)
    _, column, _ = mapping.site.rsplit(":", 2)
    loop = next(
        (
            n
            for n in ast.walk(tree)
            if isinstance(n, (ast.For, ast.While))
            and (n.lineno, n.col_offset) == (info["line"], int(column))
        ),
        None,
    )
    if loop is None:
        return None
    function = min(
        (
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.FunctionDef)
            and n.lineno < loop.lineno <= (n.end_lineno or 0)
        ),
        key=lambda n: (n.end_lineno or 0) - n.lineno,
        default=None,
    )
    if function is None:
        return None
    receiver = function.args.args[0].arg if function.args.args else ""
    target, _, version = mapping.target.partition("@")
    if explanation.spec.trees == 2:
        if not target.isidentifier() or version not in ("", "0"):
            return None
        return _connect_binding(tree, loop, target, receiver)
    parent = _stored_name(loop, mapping.parents[0])
    point = _stored_name(loop, mapping.nodes[0])
    if (
        not parent
        or not point
        or not all(n.isidentifier() for n in (parent, point, target))
        or len({parent, point, target}) != 3
        or version not in ("", "0")
    ):
        return None
    after_sample = next(
        (
            i + 1
            for i, stmt in enumerate(loop.body)
            if target in _names([stmt], ast.Store)
        ),
        None,
    )
    if after_sample is None:
        return None
    outputs = {parent, point}
    section = _proposal_slice(loop.body, after_sample, outputs, target)
    if section is None:
        return None
    first, stop, bound = section
    # Other outputs (e.g. a steering helper's reached flag) must not feed a
    # later consumer or the next loop pass.
    if not _numeric_only(
        tree,
        loop.body[first:stop],
        (*mapping.nodes, *mapping.parents, *filter(None, mapping.counts)),
        target,
        receiver,
    ):
        return None
    start_line, end_line = loop.body[first].lineno, loop.body[stop - 1].end_lineno
    if any(
        isinstance(n, ast.Name)
        and isinstance(n.ctx, ast.Load)
        and n.id in bound - outputs
        and not start_line <= n.lineno <= end_line
        for n in ast.walk(function)
    ):
        return None
    return ProposalBinding(first, stop, parent, point)
