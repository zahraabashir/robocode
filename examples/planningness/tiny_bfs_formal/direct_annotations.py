"""A narrow, reviewed annotation injector; never generates implementation code.

Input source is restricted to one stateless GeneratedApproach.search method,
with the statement structure documented in DIRECT_README.md. Expressions in
that structure are read from the supplied source, including buggy expressions.
The independent reference and manual invariant templates below stay fixed.
"""

import ast
from copy import deepcopy
import difflib
import hashlib
import keyword

SPEC = {
    "id": "bfs_open_2x2_ids_v1",
    "input_domain": "exact built-in integers start,target in {0,1,2,3}",
    "representation": "cell = 2*x+y; parent[root] = -1; unit integer edge costs",
    "moves": [[1, 0], [-1, 0], [0, 1], [0, -1]],
    "selection": "FIFO; remove before goal test",
    "discovery": "once, on enqueue; append to queue tail",
    "observations": "selected nodes, queue order, discovered domain, parent/cost maps, goal decision and returned map contents",
    "termination": "MustTerminate budget; loop rank 2*(4-len(parents))+len(frontier)+1",
    "excluded": [
        "resource exhaustion",
        "asynchronous interference",
        "dictionary iteration order",
        "environment validity",
        "action choice or causal use",
        "arbitrary graphs",
    ],
}
ROLES = (
    "root",
    "goal",
    "frontier",
    "parents",
    "costs",
    "selected",
    "neighbor_x",
    "neighbor_y",
    "neighbor",
)
CONTRACTS = {
    "Requires",
    "Ensures",
    "Result",
    "Acc",
    "dict_pred",
    "list_pred",
    "Pure",
    "PSeq",
    "PSet",
    "Forall",
    "Implies",
    "ToSeq",
    "Invariant",
    "Assert",
    "MustTerminate",
}
PREFIX = "_proof_"

HELPER = """from nagini_contracts.contracts import Requires, Ensures, Result, Acc, dict_pred, list_pred, Pure, PSeq, PSet, Forall, Implies, ToSeq, Invariant, Assert
from nagini_contracts.obligations import MustTerminate

@Pure
def _proof_agree(p: Dict[int, int], d: Dict[int, int],
                 seen: PSet[int], parents: PSeq[int], costs: PSeq[int]) -> bool:
    Requires(Acc(dict_pred(p), 1/2))
    Requires(Acc(dict_pred(d), 1/2))
    Requires(len(parents) == 4 and len(costs) == 4)
    return (len(p) == len(seen) and len(d) == len(seen)
            and Forall(int, lambda k: Implies(0 <= k < 4,
                ((k in p) == (k in seen)) and ((k in d) == (k in seen))
                and Implies(k in p and k in d,
                    p[k] == parents[k] and d[k] == costs[k]))))

"""


class Unsupported(ValueError):
    pass


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def same_ast(a, b):
    return ast.dump(a, include_attributes=False) == ast.dump(
        b, include_attributes=False
    )


def require(condition, reason):
    if not condition:
        raise Unsupported(reason)


def is_name(node, name):
    return isinstance(node, ast.Name) and node.id == name


def assignment(node, name):
    return (
        isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and is_name(node.targets[0], name)
    )


def inspect_source(source, mapping):
    require(type(mapping) is dict, "Manual mapping must be a JSON object")
    require(
        set(mapping) == {"entrypoint", "specification", "roles"},
        "Unexpected mapping fields",
    )
    require(
        mapping["entrypoint"] == "GeneratedApproach.search",
        "Only GeneratedApproach.search is supported",
    )
    require(mapping["specification"] == SPEC["id"], "Unsupported specification")
    r = mapping["roles"]
    require(type(r) is dict, "Manual roles must be a JSON object")
    require(set(r) == set(ROLES), "All nine manual roles are required")
    require(
        all(
            type(v) is str and v.isidentifier() and not keyword.iskeyword(v)
            for v in r.values()
        ),
        "Role bindings must be identifiers",
    )
    require(len(set(r.values())) == len(r), "Manual role bindings must be distinct")
    reserved = CONTRACTS | {"self", "int", "Dict", "List", "Tuple", "type", "len"}
    require(
        not any(v.startswith(PREFIX) or v in reserved for v in r.values()),
        "Reserved role binding",
    )
    tree = ast.parse(source)
    body = list(tree.body)
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and type(body[0].value.value) is str
    ):
        body.pop(0)
    require(
        len(body) == 2,
        "Expected only typing import and one class (no external helpers or side effects)",
    )
    require(
        same_ast(body[0], ast.parse("from typing import Dict, List, Tuple").body[0]),
        "Only the fixed typing import is supported",
    )
    cls = body[1]
    require(
        isinstance(cls, ast.ClassDef)
        and cls.name == "GeneratedApproach"
        and not cls.bases
        and not cls.keywords
        and not cls.decorator_list
        and len(cls.body) == 1,
        "Expected a stateless class containing only search",
    )
    fn = cls.body[0]
    signature = ast.parse(
        f"def search(self, {r['root']}: int, {r['goal']}: int) -> Tuple[Dict[int, int], Dict[int, int]]: pass"
    ).body[0]
    require(
        isinstance(fn, ast.FunctionDef)
        and fn.name == "search"
        and not fn.decorator_list
        and same_ast(fn.args, signature.args)
        and same_ast(fn.returns, signature.returns),
        "Unsupported search signature",
    )
    require(
        len(fn.body) == 5, "Expected three initializers, one while loop and one return"
    )
    for node, role, annotation, container in zip(
        fn.body[:3],
        ("frontier", "parents", "costs"),
        ("List[int]", "Dict[int, int]", "Dict[int, int]"),
        (ast.List, ast.Dict, ast.Dict),
    ):
        require(
            isinstance(node, ast.AnnAssign)
            and is_name(node.target, r[role])
            and node.simple == 1
            and same_ast(node.annotation, ast.parse(annotation, mode="eval").body)
            and isinstance(node.value, container),
            f"Expected fresh typed {role} literal; aliases are unsupported",
        )
    loop, ret = fn.body[3:]
    require(
        isinstance(loop, ast.While)
        and is_name(loop.test, r["frontier"])
        and not loop.orelse,
        "Expected while frontier without else",
    )
    require(
        isinstance(ret, ast.Return)
        and isinstance(ret.value, ast.Tuple)
        and len(ret.value.elts) == 2
        and all(
            isinstance(n, ast.Name) and n.id in (r["parents"], r["costs"])
            for n in ret.value.elts
        ),
        "Return must contain two mapped dictionaries",
    )
    require(
        len(loop.body) == 19,
        "Expected selection, queue update, goal branch, and four explicit neighbor blocks",
    )
    require(
        assignment(loop.body[0], r["selected"])
        and assignment(loop.body[1], r["frontier"]),
        "Unsupported selection structure",
    )
    require(
        isinstance(loop.body[0].value, ast.Subscript)
        and is_name(loop.body[0].value.value, r["frontier"])
        and not isinstance(loop.body[0].value.slice, ast.Slice),
        "Selection must index the local frontier",
    )
    require(
        isinstance(loop.body[1].value, ast.Subscript)
        and is_name(loop.body[1].value.value, r["frontier"])
        and isinstance(loop.body[1].value.slice, ast.Slice),
        "Queue update must slice the local frontier",
    )
    goal_if = loop.body[2]
    require(
        isinstance(goal_if, ast.If)
        and len(goal_if.body) == 1
        and isinstance(goal_if.body[0], ast.Break)
        and not goal_if.orelse,
        "Expected a pure goal test followed by break",
    )
    groups = []
    for offset in range(3, 19, 4):
        group = loop.body[offset : offset + 4]
        require(
            all(
                assignment(n, r[k])
                for n, k in zip(group[:3], ("neighbor_x", "neighbor_y", "neighbor"))
            ),
            "Unsupported neighbor computation structure",
        )
        branch = group[3]
        require(
            isinstance(branch, ast.If) and not branch.orelse and len(branch.body) == 3,
            "Expected a neighbor guard and three updates",
        )
        for node, role in zip(branch.body[:2], ("parents", "costs")):
            require(
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Subscript)
                and is_name(node.targets[0].value, r[role]),
                "Unsupported map update",
            )
        call = branch.body[2]
        require(
            isinstance(call, ast.Expr)
            and isinstance(call.value, ast.Call)
            and isinstance(call.value.func, ast.Attribute)
            and is_name(call.value.func.value, r["frontier"])
            and call.value.func.attr == "append"
            and len(call.value.args) == 1
            and not call.value.keywords,
            "Expected one frontier append",
        )
        groups.append(group)
    allowed = (
        ast.FunctionDef,
        ast.arguments,
        ast.arg,
        ast.AnnAssign,
        ast.Assign,
        ast.While,
        ast.If,
        ast.Break,
        ast.Return,
        ast.Expr,
        ast.Name,
        ast.Constant,
        ast.List,
        ast.Dict,
        ast.Tuple,
        ast.Subscript,
        ast.Slice,
        ast.BinOp,
        ast.UnaryOp,
        ast.BoolOp,
        ast.Compare,
        ast.Call,
        ast.Attribute,
        ast.Load,
        ast.Store,
        ast.Add,
        ast.Sub,
        ast.Mult,
        ast.FloorDiv,
        ast.Mod,
        ast.USub,
        ast.UAdd,
        ast.Not,
        ast.And,
        ast.Or,
        ast.Eq,
        ast.NotEq,
        ast.Lt,
        ast.LtE,
        ast.Gt,
        ast.GtE,
        ast.In,
        ast.NotIn,
    )
    for node in ast.walk(fn):
        require(
            isinstance(node, allowed),
            f"Unsupported syntax {type(node).__name__} at line {getattr(node, 'lineno', '?')}",
        )
        if isinstance(node, ast.Name):
            require(
                node.id in set(r.values()) | {"int", "Dict", "List", "Tuple"},
                f"Unknown/reserved name {node.id}",
            )
        if isinstance(node, ast.Constant):
            require(
                type(node.value) in (int, bool),
                "Only integer/bool constants are supported",
            )
        if isinstance(node, ast.Call):
            require(
                any(node is group[3].body[2].value for group in groups),
                "Only the four local list.append calls are supported",
            )
        if isinstance(node, ast.Attribute):
            require(
                node.attr == "append" and is_name(node.value, r["frontier"]),
                "No object attributes or external calls are supported",
            )
    return tree, cls, fn, loop, ret, groups


def build_annotations(source, mapping):
    tree, cls, fn, loop, ret, groups = inspect_source(source, mapping)
    r = mapping["roles"]
    root, goal, q, p, d, cur = (
        r[k] for k in ("root", "goal", "frontier", "parents", "costs", "selected")
    )
    blocks = []

    def add(line, indent, label, code):
        text = "".join(
            " " * indent + part + "\n" if part else "\n"
            for part in code.strip("\n").splitlines()
        )
        blocks.append({"before_source_line": line, "purpose": label, "code": text})

    add(cls.lineno, 0, "Trusted contract imports and pure read-only relation", HELPER)
    add(
        fn.body[0].lineno,
        8,
        "Manual scope and termination contract",
        f"""Requires(type({root}) == int and type({goal}) == int)
Requires(0 <= {root} < 4 and 0 <= {goal} < 4)
Requires(MustTerminate(20))
Ensures(Acc(dict_pred(Result()[0])))
Ensures(Acc(dict_pred(Result()[1])))""",
    )
    add(
        loop.lineno,
        8,
        "Initialize independent BFS reference",
        f"""_proof_q = PSeq({root})
_proof_seen = PSet({root})
_proof_parents = PSeq(-1, -1, -1, -1)
_proof_costs = PSeq(0, 0, 0, 0)""",
    )
    add(
        loop.body[0].lineno,
        12,
        "Manual relational loop invariant",
        f"""Invariant(Acc(list_pred({q})))
Invariant(Acc(dict_pred({p})))
Invariant(Acc(dict_pred({d})))
Invariant(0 <= {root} < 4 and 0 <= {goal} < 4)
Invariant(ToSeq({q}) == _proof_q)
Invariant(len(_proof_parents) == 4 and len(_proof_costs) == 4)
Invariant(len(_proof_seen - PSet(0, 1, 2, 3)) == 0)
Invariant(0 <= len({p}) <= 4)
Invariant(_proof_agree({p}, {d}, _proof_seen, _proof_parents, _proof_costs))
Invariant(Forall({q}, lambda _proof_k: 0 <= _proof_k < 4 and _proof_k in {p} and _proof_k in {d}))
Invariant(MustTerminate(2 * (4 - len({p})) + len({q}) + 1))""",
    )
    goal_expression = ast.unparse(loop.body[2].test)
    add(
        loop.body[2].lineno,
        12,
        "Reference FIFO selection; compare actual selection, queue and goal condition",
        f"""_proof_cur = _proof_q[0]
_proof_q = _proof_q.drop(1)
Assert({cur} == _proof_cur)
Assert(ToSeq({q}) == _proof_q)
Assert(({goal_expression}) == (_proof_cur == {goal}))""",
    )
    for i, (dx, dy) in enumerate(SPEC["moves"]):
        anchor = groups[i + 1][0].lineno if i < 3 else ret.lineno
        add(
            anchor,
            12,
            f"Independent reference neighbor {i+1}: ({dx},{dy}); compare queue and tree/cost maps",
            f"""_proof_nx = _proof_cur // 2 + ({dx})
_proof_ny = _proof_cur % 2 + ({dy})
_proof_nxt = 2 * _proof_nx + _proof_ny
if 0 <= _proof_nx < 2 and 0 <= _proof_ny < 2 and _proof_nxt not in _proof_seen:
    _proof_parents = _proof_parents.update(_proof_nxt, _proof_cur)
    _proof_costs = _proof_costs.update(_proof_nxt, _proof_costs[_proof_cur] + 1)
    _proof_seen = _proof_seen + PSet(_proof_nxt)
    _proof_q = _proof_q + PSeq(_proof_nxt)
Assert(ToSeq({q}) == _proof_q)
Assert(_proof_agree({p}, {d}, _proof_seen, _proof_parents, _proof_costs))""",
        )
    returned = [ast.unparse(n) for n in ret.value.elts]
    add(
        ret.lineno,
        8,
        "Check the actual return expressions and exit queue",
        f"""Assert(ToSeq({q}) == _proof_q)
Assert(_proof_agree({returned[0]}, {returned[1]}, _proof_seen, _proof_parents, _proof_costs))""",
    )
    original_lines = source.splitlines(keepends=True)
    require(
        bool(original_lines) and source.endswith("\n"), "Source must end with a newline"
    )
    output, provenance = [], []
    for lineno, line in enumerate(original_lines, 1):
        for block in (b for b in blocks if b["before_source_line"] == lineno):
            inserted = block["code"].splitlines(keepends=True)
            block["annotated_start_line"] = len(output) + 1
            output.extend(inserted)
            provenance.extend([None] * len(inserted))
            block["annotated_end_line"] = len(output)
        output.append(line)
        provenance.append(lineno)
    annotated = "".join(output)
    audit = audit_annotations(source, annotated, provenance, blocks, mapping)
    return annotated, blocks, provenance, audit


def audit_annotations(source, annotated, provenance, blocks, mapping):
    """Check source recovery, AST recovery, and the vetted inserted-code boundary.

    This is a checked annotation boundary, not a formal proof of the injector.
    The fixed templates, parser, pure model libraries and verifier remain trusted.
    """
    original = ast.parse(source)
    lines = annotated.splitlines(keepends=True)
    require(len(lines) == len(provenance), "Bad line provenance")
    require(
        [p for p in provenance if p is not None]
        == list(range(1, len(source.splitlines()) + 1)),
        "Source lines were dropped, duplicated or reordered",
    )
    recovered = "".join(line for line, p in zip(lines, provenance) if p is not None)
    require(recovered == source, "Executable source text was changed")
    covered = set()
    for block in blocks:
        begin, end = block["annotated_start_line"] - 1, block["annotated_end_line"]
        require(
            "".join(lines[begin:end]) == block["code"],
            "Inserted proof block differs from its recorded template",
        )
        require(
            all(provenance[i] is None and i not in covered for i in range(begin, end)),
            "Invalid/overlapping annotation range",
        )
        covered.update(range(begin, end))
    require(
        covered == {i for i, p in enumerate(provenance) if p is None},
        "Unrecorded insertion",
    )
    parsed = ast.parse(annotated)
    inserted = []

    class EraseRecorded(ast.NodeTransformer):
        def visit(self, node):
            if isinstance(node, ast.stmt) and provenance[node.lineno - 1] is None:
                inserted.append(node)
                return None
            return super().visit(node)

    erased = EraseRecorded().visit(deepcopy(parsed))
    require(
        same_ast(original, erased), "Original AST/control flow was changed by insertion"
    )
    root, goal = (mapping["roles"][role] for role in ("root", "goal"))
    expected_preconditions = ast.parse(
        f"""Requires(type({root}) == int and type({goal}) == int)
Requires(0 <= {root} < 4 and 0 <= {goal} < 4)
Requires(MustTerminate(20))"""
    ).body
    actual_preconditions = [
        node
        for statement in inserted
        if not isinstance(statement, ast.FunctionDef)
        for node in ast.walk(statement)
        if isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Call)
        and is_name(node.value.func, "Requires")
    ]
    require(
        len(actual_preconditions) == len(expected_preconditions)
        and all(
            same_ast(a, b) for a, b in zip(actual_preconditions, expected_preconditions)
        ),
        "Entry preconditions differ from the fixed nonempty scope",
    )
    reference_helper = next(
        n for n in ast.parse(HELPER).body if isinstance(n, ast.FunctionDef)
    )
    allowed_imports = [
        n for n in ast.parse(HELPER).body if isinstance(n, ast.ImportFrom)
    ]
    pure_calls = CONTRACTS | {"len", "type", "_proof_agree"}
    for statement in inserted:
        if isinstance(statement, ast.ImportFrom):
            require(
                any(same_ast(statement, n) for n in allowed_imports),
                "Untrusted inserted import",
            )
            continue
        if isinstance(statement, ast.FunctionDef):
            require(same_ast(statement, reference_helper), "Untrusted inserted helper")
            continue
        require(
            isinstance(statement, (ast.Assign, ast.If, ast.Expr)),
            "Unsupported proof statement",
        )
        for node in ast.walk(statement):
            if isinstance(node, ast.Assign):
                require(
                    len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name)
                    and node.targets[0].id.startswith(PREFIX),
                    "Proof code writes implementation state",
                )
            require(
                not isinstance(
                    node,
                    (
                        ast.AnnAssign,
                        ast.AugAssign,
                        ast.Delete,
                        ast.Return,
                        ast.Break,
                        ast.Continue,
                        ast.While,
                        ast.For,
                        ast.Raise,
                        ast.With,
                        ast.Try,
                        ast.NamedExpr,
                    ),
                ),
                "Proof code can change control flow or state",
            )
            if isinstance(node, ast.Call):
                name = node.func
                safe = isinstance(name, ast.Name) and name.id in pure_calls
                safe |= (
                    isinstance(name, ast.Attribute)
                    and isinstance(name.value, ast.Name)
                    and name.value.id.startswith(PREFIX)
                    and name.attr in ("update", "drop")
                )
                require(safe, "Proof code calls an unapproved or mutating operation")
            if isinstance(node, ast.Assign):
                # Model values may depend on immutable inputs or other model values;
                # do not alias an implementation container into model variables.
                loaded = {n.id for n in ast.walk(node.value) if isinstance(n, ast.Name)}
                require(
                    not loaded.intersection(
                        {mapping["roles"][k] for k in ("frontier", "parents", "costs")}
                    ),
                    "Proof assignment aliases/depends on implementation containers",
                )
    return {
        "all_original_lines_preserved_in_order": True,
        "original_source_recovered_byte_for_byte": True,
        "original_ast_and_control_flow_recovered": True,
        "inserted_writes_only_to_reserved_model_locals": True,
        "inserted_calls_restricted_to_contracts_and_pure_model_operations": True,
        "model_assignments_cannot_alias_source_containers": True,
        "entry_preconditions_exactly_match_fixed_scope": True,
        "preconditions_and_invariants_origin": "fixed reviewed templates, manually mapped; no LLM or inferred assumptions",
        "trust_note": "These are executable audit checks, not a mechanically proved injector-correctness theorem. Nagini checks the fixed @Pure relation; the annotation templates and Nagini/Viper/Z3 semantics are trusted.",
    }


def diff(source, annotated):
    return "".join(
        difflib.unified_diff(
            source.splitlines(True),
            annotated.splitlines(True),
            fromfile="supplied source",
            tofile="source plus proof annotations",
        )
    )
