"""Auditable, deliberately restricted Python AST -> SMT-LIB BFS demonstration.

Uses the installed Z3 executable, not z3py or Nagini. This translator and the
independent mathematical reference are trusted code, not themselves verified.
No production analyzer code is imported or changed.
"""

import argparse
import ast
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys


class Unsupported(Exception):
    """Source is outside the small admitted language; never silently approximate."""


@dataclass(frozen=True)
class Expr:
    sort: str
    text: str


@dataclass(frozen=True)
class Dictionary:
    keys: Expr
    values: Expr


BOOL, INT, CELL = "Bool", "Int", "Cell"
SEQ = "(Seq Cell)"
PARENT = "Parent"
TRUE, FALSE = Expr(BOOL, "true"), Expr(BOOL, "false")
NONE = Expr(PARENT, "none")


def term(sort, operator, *args):
    return Expr(sort, f"({operator} {' '.join(a.text for a in args)})")


def number(value):
    return Expr(INT, str(value) if value >= 0 else f"(- {-value})")


def both(*args):
    args = tuple(dict.fromkeys(a for a in args if a != TRUE))
    if FALSE in args:
        return FALSE
    if len(args) == 1:
        return args[0]
    return term(BOOL, "and", *args) if args else TRUE


def neg(a):
    return FALSE if a == TRUE else TRUE if a == FALSE else term(BOOL, "not", a)


def equal(a, b):
    if a.sort != b.sort:
        return FALSE
    return term(BOOL, "=", a, b)


def python_equal(a, b):
    """Python equality for the admitted types, including optional parents/bools."""
    if a.sort == PARENT and b.sort == CELL:
        b = term(PARENT, "some", b)
    elif a.sort == CELL and b.sort == PARENT:
        a = term(PARENT, "some", a)
    if a.sort == INT and b.sort == BOOL:
        b = choose(b, number(1), number(0))
    elif a.sort == BOOL and b.sort == INT:
        a = choose(a, number(1), number(0))
    return equal(a, b)


def implies(a, b):
    return term(BOOL, "=>", a, b)


def choose(condition, yes, no):
    if yes.sort != no.sort:
        raise Unsupported("Conditional values have different types")
    if condition == TRUE:
        return yes
    if condition == FALSE or yes == no:
        return no
    if yes == TRUE and no in (FALSE, condition):
        return condition
    return term(yes.sort, "ite", condition, yes, no)


def cell(x, y):
    return term(CELL, "cell", x, y)


CELLS = tuple(cell(number(x), number(y)) for x, y in ((0, 0), (1, 0), (0, 1), (1, 1)))
MOVES = ((1, 0), (-1, 0), (0, 1), (0, -1))


def valid(c):
    return term(BOOL, "valid", c)


def length(q):
    return term(INT, "seq.len", q)


def read(array, key):
    sort = array.sort[len("(Array Cell ") : -1]
    return term(sort, "select", array, key)


def write(array, key, value):
    if array.sort != f"(Array Cell {value.sort})" or key.sort != CELL:
        raise Unsupported("Dictionary key/value type mismatch")
    return term(array.sort, "store", array, key, value)


def constant_array(sort, value):
    return Expr(
        f"(Array Cell {sort})", f"((as const (Array Cell {sort})) {value.text})"
    )


def default(sort):
    return {
        BOOL: FALSE,
        INT: number(0),
        CELL: CELLS[0],
        PARENT: NONE,
        SEQ: Expr(SEQ, "(as seq.empty (Seq Cell))"),
    }[sort]


class Logic:
    def __init__(self):
        self.lines = [
            "(set-option :produce-models true)",
            "(set-option :timeout 10000)",
            "(set-logic ALL)",
            "(declare-datatypes () ((Cell (cell (x Int) (y Int)))"
            " (Parent none (some (parent_cell Cell)))))",
            "(define-fun valid ((c Cell)) Bool "
            "(and (<= 0 (x c)) (< (x c) 2) (<= 0 (y c)) (< (y c) 2)))",
        ]
        self.counter = 0

    def declare(self, name, sort):
        self.lines.append(f"(declare-const {name} {sort})")
        return Expr(sort, name)

    def name(self, label, value, note=""):
        self.counter += 1
        name = f"{label}_{self.counter}"
        if note:
            self.lines.append("; " + note.replace("\n", "\n; "))
        self.lines.append(f"(define-fun {name} () {value.sort} {value.text})")
        return Expr(value.sort, name)


class PythonToLogic:
    """Symbolically execute straight-line statements with guarded SSA updates.

    Only the one outer while is cut at its loop head. A literal finite for loop
    is expanded completely. Break inside that for loop is rejected.
    """

    def __init__(self, logic, label, env=None, functions=None):
        self.logic, self.label = logic, label
        self.env = dict(env or {})
        self.defined = {name: TRUE for name in self.env}
        self.functions = dict(functions or {})
        self.safety = []
        self.halted = FALSE

    def obligation(self, guard, condition, node):
        self.safety.append(
            (f"line {node.lineno}: {ast.unparse(node)}", implies(guard, condition))
        )

    def lookup(self, node, guard):
        if node.id not in self.env:
            raise Unsupported(f"Unknown local {node.id} at line {node.lineno}")
        if self.defined[node.id] != TRUE:
            self.obligation(guard, self.defined[node.id], node)
        return self.env[node.id]

    def truth(self, value):
        if isinstance(value, Expr) and value.sort == SEQ:
            return term(BOOL, ">", length(value), number(0))
        if isinstance(value, Expr) and value.sort == BOOL:
            return value
        raise Unsupported("Only Boolean and queue conditions are supported")

    def expression(self, node, guard=TRUE):
        if isinstance(node, ast.Name):
            return self.lookup(node, guard)
        if isinstance(node, ast.Constant):
            if node.value is None:
                return NONE
            if type(node.value) is bool:
                return TRUE if node.value else FALSE
            if type(node.value) is int:
                return number(node.value)
        if isinstance(node, ast.Tuple):
            values = tuple(self.expression(n, guard) for n in node.elts)
            if len(values) == 2 and all(
                isinstance(v, Expr) and v.sort == INT for v in values
            ):
                return cell(*values)
            return values
        if isinstance(node, ast.List):
            values = [self.expression(n, guard) for n in node.elts]
            if not all(isinstance(v, Expr) and v.sort == CELL for v in values):
                raise Unsupported("Only lists of cells are supported")
            return term(
                SEQ, "seq.++", default(SEQ), *(term(SEQ, "seq.unit", v) for v in values)
            )
        if (
            isinstance(node, ast.Dict)
            and len(node.keys) == 1
            and node.keys[0] is not None
        ):
            key = self.expression(node.keys[0], guard)
            value = self.expression(node.values[0], guard)
            if value.sort == CELL:
                value = term(PARENT, "some", value)
            if value.sort not in (INT, PARENT):
                raise Unsupported(
                    "Only parent and integer-cost dictionaries are supported"
                )
            return Dictionary(
                write(constant_array(BOOL, FALSE), key, TRUE),
                write(constant_array(value.sort, default(value.sort)), key, value),
            )
        if isinstance(node, ast.UnaryOp):
            value = self.expression(node.operand, guard)
            if isinstance(node.op, ast.Not):
                return neg(self.truth(value))
            if isinstance(node.op, ast.USub) and value.sort == INT:
                return term(INT, "-", value)
        if isinstance(node, ast.BinOp):
            left, right = self.expression(node.left, guard), self.expression(
                node.right, guard
            )
            operator = {ast.Add: "+", ast.Sub: "-"}.get(type(node.op))
            if operator and left.sort == right.sort == INT:
                return term(INT, operator, left, right)
        if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.And):
            values = []
            for item in node.values:
                values.append(self.truth(self.expression(item, both(guard, *values))))
            return both(*values)
        if isinstance(node, ast.Compare):
            left = self.expression(node.left, guard)
            results = []
            for operator, rhs in zip(node.ops, node.comparators):
                right = self.expression(rhs, both(guard, *results))
                if isinstance(operator, (ast.In, ast.NotIn)) and isinstance(
                    right, Dictionary
                ):
                    result = read(right.keys, left)
                    if isinstance(operator, ast.NotIn):
                        result = neg(result)
                elif isinstance(operator, (ast.Eq, ast.NotEq)):
                    result = python_equal(left, right)
                    if isinstance(operator, ast.NotEq):
                        result = neg(result)
                elif (
                    type(operator) in (ast.Lt, ast.LtE, ast.Gt, ast.GtE)
                    and left.sort == right.sort == INT
                ):
                    result = term(
                        BOOL,
                        {ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">="}[
                            type(operator)
                        ],
                        left,
                        right,
                    )
                else:
                    raise Unsupported("Unsupported comparison")
                results.append(result)
                left = right
            return both(*results)
        if isinstance(node, ast.Subscript):
            value = self.expression(node.value, guard)
            if isinstance(value, Dictionary):
                key = self.expression(node.slice, guard)
                self.obligation(guard, read(value.keys, key), node)
                return read(value.values, key)
            if (
                isinstance(value, Expr)
                and value.sort == CELL
                and isinstance(node.slice, ast.Constant)
                and type(node.slice.value) is int
                and node.slice.value in (0, 1)
            ):
                return term(INT, ("x", "y")[node.slice.value], value)
        if isinstance(node, ast.Call) and not node.keywords:
            if isinstance(node.func, ast.Name) and node.func.id in self.functions:
                function = self.functions[node.func.id]
                if len(node.args) != 1:
                    raise Unsupported("Helper needs one argument")
                value = self.expression(node.args[0], guard)
                helper = PythonToLogic(self.logic, self.label, self.env)
                helper.env[function.args.args[0].arg] = value
                helper.defined[function.args.args[0].arg] = TRUE
                result = helper.expression(function.body[0].value, guard)
                self.safety.extend(helper.safety)
                return result
            if (
                isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.attr == "pop"
            ):
                name = node.func.value.id
                queue = self.lookup(node.func.value, guard)
                if queue.sort != SEQ or len(node.args) > 1:
                    raise Unsupported(
                        "Only queue pop(0), pop(-1), and pop() are supported"
                    )
                try:
                    index = ast.literal_eval(node.args[0]) if node.args else -1
                except (ValueError, TypeError) as exc:
                    raise Unsupported("Pop index must be a literal") from exc
                if type(index) is not int or index not in (0, -1):
                    raise Unsupported("Pop index must be 0 or -1")
                self.obligation(guard, term(BOOL, ">", length(queue), number(0)), node)
                size = term(INT, "-", length(queue), number(1))
                selected = term(
                    CELL, "seq.nth", queue, number(0) if index == 0 else size
                )
                rest = term(
                    SEQ, "seq.extract", queue, number(1 if index == 0 else 0), size
                )
                self.set_name(name, rest, guard, node)
                return selected
        raise Unsupported(
            f"Unsupported expression at line {node.lineno}: {ast.unparse(node)}"
        )

    def set_name(self, name, value, guard, node):
        if name in self.functions:
            raise Unsupported("Helper rebinding/shadowing is unsupported")
        note = f"Python line {node.lineno}: {ast.unparse(node)}"
        if isinstance(value, Dictionary):
            old = self.env.get(
                name,
                Dictionary(
                    constant_array(BOOL, FALSE),
                    constant_array(
                        value.values.sort[len("(Array Cell ") : -1],
                        default(value.values.sort[len("(Array Cell ") : -1]),
                    ),
                ),
            )
            value = Dictionary(
                self.logic.name(
                    f"{self.label}_{name}_keys",
                    choose(guard, value.keys, old.keys),
                    note,
                ),
                self.logic.name(
                    f"{self.label}_{name}_values",
                    choose(guard, value.values, old.values),
                ),
            )
        elif isinstance(value, Expr):
            old = self.env.get(name, default(value.sort))
            value = self.logic.name(
                f"{self.label}_{name}", choose(guard, value, old), note
            )
        else:
            raise Unsupported("Unsupported local value")
        self.env[name] = value
        self.defined[name] = choose(guard, TRUE, self.defined.get(name, FALSE))

    def assign(self, target, value, guard, node, construction=False):
        if (
            isinstance(target, ast.Tuple)
            and isinstance(value, tuple)
            and len(target.elts) == len(value)
        ):
            for item, val in zip(target.elts, value):
                self.assign(item, val, guard, node, construction)
        elif isinstance(target, ast.Name):
            if (
                isinstance(value, Dictionary)
                or isinstance(value, Expr)
                and value.sort == SEQ
            ) and not construction:
                raise Unsupported(
                    "Container aliases/reassignment need a heap model; not supported"
                )
            self.set_name(target.id, value, guard, node)
        elif isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name):
            old = self.lookup(target.value, guard)
            if not isinstance(old, Dictionary):
                raise Unsupported("Only dictionary item assignments are supported")
            key = self.expression(target.slice, guard)
            if value.sort == CELL:
                value = term(PARENT, "some", value)
            self.set_name(
                target.value.id,
                Dictionary(write(old.keys, key, TRUE), write(old.values, key, value)),
                guard,
                node,
            )
        else:
            raise Unsupported("Unsupported assignment target")

    def block(self, statements, guard=TRUE, inside_for=False):
        for node in statements:
            active = both(guard, neg(self.halted))
            if isinstance(node, ast.Assign) and len(node.targets) == 1:
                # Container creation is only accepted from literal constructors.
                construction = (
                    isinstance(node.value, (ast.List, ast.Dict))
                    or isinstance(node.value, ast.Tuple)
                    and all(isinstance(v, ast.Dict) for v in node.value.elts)
                )
                self.assign(
                    node.targets[0],
                    self.expression(node.value, active),
                    active,
                    node,
                    construction,
                )
            elif isinstance(node, ast.FunctionDef):
                args = node.args
                if (
                    node.decorator_list
                    or node.returns
                    or any(a.annotation for a in args.args)
                    or len(args.args) != 1
                    or args.defaults
                    or args.kw_defaults
                    or args.kwonlyargs
                    or args.posonlyargs
                    or args.vararg
                    or args.kwarg
                    or len(node.body) != 1
                    or not isinstance(node.body[0], ast.Return)
                ):
                    raise Unsupported(
                        "Only one-argument pure expression helpers are supported"
                    )
                if active != TRUE:
                    raise Unsupported("Conditional helper definitions are unsupported")
                if any(
                    isinstance(n, ast.Name) and n.id != args.args[0].arg
                    for n in ast.walk(node.body[0].value)
                ):
                    raise Unsupported(
                        "Pure helpers may read only their parameter and literals"
                    )
                if node.name in self.env or node.name in self.functions:
                    raise Unsupported("Helper rebinding/shadowing is unsupported")
                if any(isinstance(n, ast.Call) for n in ast.walk(node.body[0].value)):
                    raise Unsupported("Pure helper bodies cannot contain calls")
                self.functions[node.name] = node
            elif isinstance(node, ast.If):
                condition = self.logic.name(
                    f"{self.label}_condition",
                    self.truth(self.expression(node.test, active)),
                    f"Python line {node.lineno}: if {ast.unparse(node.test)}",
                )
                self.block(node.body, both(active, condition), inside_for)
                self.block(node.orelse, both(active, neg(condition)), inside_for)
            elif isinstance(node, ast.For) and not node.orelse:
                try:
                    values = ast.literal_eval(node.iter)
                except (ValueError, TypeError) as exc:
                    raise Unsupported("For loops need a finite literal tuple") from exc
                if type(values) is not tuple or len(values) > 4:
                    raise Unsupported("At most four literal iterations are supported")
                for value in values:
                    if not (
                        type(value) is tuple
                        and len(value) == 2
                        and all(type(v) is int for v in value)
                    ):
                        raise Unsupported("For loop values must be integer pairs")
                    self.assign(
                        node.target, tuple(number(v) for v in value), active, node
                    )
                    self.block(node.body, active, True)
            elif isinstance(node, ast.Break) and not inside_for:
                self.halted = self.logic.name(
                    f"{self.label}_break",
                    term(BOOL, "or", self.halted, active),
                    f"Python line {node.lineno}: break",
                )
            elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                call = node.value
                if not (
                    isinstance(call.func, ast.Attribute)
                    and isinstance(call.func.value, ast.Name)
                    and call.func.attr == "append"
                    and len(call.args) == 1
                    and not call.keywords
                ):
                    raise Unsupported(
                        "Only queue.append(cell) expression statements are supported"
                    )
                queue = self.lookup(call.func.value, active)
                value = self.expression(call.args[0], active)
                if queue.sort != SEQ or value.sort != CELL:
                    raise Unsupported("Append requires a cell queue")
                self.set_name(
                    call.func.value.id,
                    term(SEQ, "seq.++", queue, term(SEQ, "seq.unit", value)),
                    active,
                    node,
                )
            else:
                raise Unsupported(
                    f"Unsupported statement at line {node.lineno}: {ast.unparse(node)}"
                )


def parse(source):
    compile(source, "<proof-source>", "exec")  # Syntax/scope check, without execution.
    tree = ast.parse(source)
    body = [
        n
        for n in tree.body
        if not (
            isinstance(n, ast.Expr)
            and isinstance(n.value, ast.Constant)
            and isinstance(n.value.value, str)
        )
    ]
    if len(body) != 1 or not isinstance(body[0], ast.ClassDef):
        raise Unsupported("Expected one class and no executable module statements")
    cls = body[0]
    if (
        cls.name != "GeneratedApproach"
        or cls.bases
        or cls.keywords
        or cls.decorator_list
        or len(cls.body) != 1
    ):
        raise Unsupported("Expected a plain GeneratedApproach class with one method")
    method = cls.body[0]
    if (
        not isinstance(method, ast.FunctionDef)
        or method.name != "search"
        or method.decorator_list
    ):
        raise Unsupported("Expected search(self, start, target)")
    args = method.args
    if (
        [a.arg for a in args.args] != ["self", "start", "target"]
        or args.defaults
        or args.kw_defaults
        or args.kwonlyargs
        or args.posonlyargs
        or args.vararg
        or args.kwarg
    ):
        raise Unsupported("Expected search(self, start, target) without defaults")
    # Annotation expressions can execute at definition time; reject them too.
    if method.returns or any(a.annotation for a in args.args):
        raise Unsupported("Annotations are outside this demo's source language")
    loops = [i for i, node in enumerate(method.body) if isinstance(node, ast.While)]
    if len(loops) != 1:
        raise Unsupported("Expected exactly one outer while")
    index = loops[0]
    loop = method.body[index]
    if (
        loop.orelse
        or len(method.body[index + 1 :]) != 1
        or not isinstance(method.body[-1], ast.Return)
    ):
        raise Unsupported("Expected while without else, then one return")
    return method.body[:index], loop, method.body[-1]


def state(logic, prefix):
    return {
        "root": logic.declare(f"{prefix}_root", CELL),
        "goal": logic.declare(f"{prefix}_goal", CELL),
        "todo": logic.declare(f"{prefix}_queue", SEQ),
        "pred": Dictionary(
            logic.declare(f"{prefix}_discovered", "(Array Cell Bool)"),
            logic.declare(f"{prefix}_parents", "(Array Cell Parent)"),
        ),
        "dist": Dictionary(
            logic.declare(f"{prefix}_cost_keys", "(Array Cell Bool)"),
            logic.declare(f"{prefix}_costs", "(Array Cell Int)"),
        ),
    }


def dictionary_equal(a, b):
    if not isinstance(a, Dictionary) or not isinstance(b, Dictionary):
        return FALSE
    return both(
        equal(a.keys, b.keys),
        *(
            implies(read(a.keys, c), equal(read(a.values, c), read(b.values, c)))
            for c in CELLS
        ),
    )


def relation(python, abstract):
    return both(
        *(equal(python[k], abstract[k]) for k in ("root", "goal", "todo")),
        dictionary_equal(python["pred"], abstract["pred"]),
        dictionary_equal(python["dist"], abstract["dist"]),
    )


def well_formed(s):
    q, discovered = s["todo"], s["pred"].keys
    finite_domain = constant_array(BOOL, FALSE)
    for c in CELLS:
        finite_domain = write(finite_domain, c, read(discovered, c))
    entries = [term(CELL, "seq.nth", q, number(i)) for i in range(4)]
    return both(
        valid(s["root"]),
        valid(s["goal"]),
        equal(discovered, finite_domain),
        equal(discovered, s["dist"].keys),
        read(discovered, s["root"]),
        equal(read(s["pred"].values, s["root"]), NONE),
        equal(read(s["dist"].values, s["root"]), number(0)),
        term(BOOL, "<=", length(q), number(4)),
        *(
            implies(
                term(BOOL, "<", number(i), length(q)),
                both(valid(c), read(discovered, c)),
            )
            for i, c in enumerate(entries)
        ),
        *(
            implies(
                term(BOOL, "<", number(j), length(q)),
                neg(equal(entries[i], entries[j])),
            )
            for i in range(4)
            for j in range(i + 1, 4)
        ),
    )


def measure(s):
    count = term(
        INT,
        "+",
        *(choose(read(s["pred"].keys, c), number(1), number(0)) for c in CELLS),
    )
    return term(
        INT,
        "+",
        term(INT, "*", number(2), term(INT, "-", number(4), count)),
        length(s["todo"]),
    )


def abstract_initial(start, goal):
    return {
        "root": start,
        "goal": goal,
        "todo": term(SEQ, "seq.unit", start),
        "pred": Dictionary(
            write(constant_array(BOOL, FALSE), start, TRUE),
            constant_array(PARENT, NONE),
        ),
        "dist": Dictionary(
            write(constant_array(BOOL, FALSE), start, TRUE),
            constant_array(INT, number(0)),
        ),
    }


def abstract_step(logic, before):
    """Independent BFS definition; never calls the Python AST translator."""
    after = dict(before)
    queue = before["todo"]
    has_node = term(BOOL, ">", length(queue), number(0))
    node = logic.name(
        "a_selected",
        term(CELL, "seq.nth", queue, number(0)),
        "Reference BFS selects the queue head",
    )
    after["todo"] = logic.name(
        "a_queue_tail",
        choose(
            has_node,
            term(
                SEQ,
                "seq.extract",
                queue,
                number(1),
                term(INT, "-", length(queue), number(1)),
            ),
            queue,
        ),
    )
    reached = equal(node, before["goal"])
    for dx, dy in MOVES:
        child = logic.name(
            "a_neighbor",
            cell(
                term(INT, "+", term(INT, "x", node), number(dx)),
                term(INT, "+", term(INT, "y", node), number(dy)),
            ),
        )
        add = logic.name(
            "a_add",
            both(
                has_node,
                neg(reached),
                valid(child),
                neg(read(after["pred"].keys, child)),
            ),
        )
        after["todo"] = logic.name(
            "a_queue",
            choose(
                add,
                term(SEQ, "seq.++", after["todo"], term(SEQ, "seq.unit", child)),
                after["todo"],
            ),
        )
        new_cost = term(INT, "+", read(after["dist"].values, node), number(1))
        for name, value in (("pred", term(PARENT, "some", node)), ("dist", new_cost)):
            old = after[name]
            after[name] = Dictionary(
                logic.name(
                    f"a_{name}_keys",
                    choose(add, write(old.keys, child, TRUE), old.keys),
                ),
                logic.name(
                    f"a_{name}_values",
                    choose(add, write(old.values, child, value), old.values),
                ),
            )
    return after, term(BOOL, "or", neg(has_node), reached)


def build(source):
    prefix, loop, returned = parse(source)
    logic = Logic()
    start, target = logic.declare("start", CELL), logic.declare("target", CELL)
    precondition = logic.name("PRE", both(valid(start), valid(target)))
    entry = PythonToLogic(logic, "init", {"start": start, "target": target})
    entry.block(prefix)
    required = {"root", "goal", "todo", "pred", "dist"}
    if not required <= entry.env.keys():
        raise Unsupported(
            "This demo uses the explicit root/goal/todo/pred/dist mapping"
        )
    initial_reference = abstract_initial(start, target)
    p, a = state(logic, "p"), state(logic, "a")
    inv = logic.name("INVARIANT", both(well_formed(p), well_formed(a), relation(p, a)))
    vm = PythonToLogic(logic, "py", p, entry.functions)
    guard = logic.name(
        "PY_GUARD",
        vm.truth(vm.expression(loop.test)),
        f"Python line {loop.lineno}: while {ast.unparse(loop.test)}",
    )
    vm.block(loop.body, guard)
    p_next = vm.env
    a_next, a_exit = abstract_step(logic, a)
    p_exit = logic.name("PY_EXIT", term(BOOL, "or", neg(guard), vm.halted))
    returned_value = vm.expression(returned.value, p_exit)
    if not isinstance(returned_value, tuple) or len(returned_value) != 2:
        raise Unsupported("Return value must be a pair of dictionaries")
    results_agree = both(
        dictionary_equal(returned_value[0], a_next["pred"]),
        dictionary_equal(returned_value[1], a_next["dist"]),
    )
    safety = logic.name(
        "OPERATIONS_DEFINED", both(*(condition for _, condition in vm.safety))
    )
    entry_safety = both(
        *(condition for _, condition in entry.safety),
        *(entry.defined[name] for name in required),
    )
    initialized = logic.name(
        "INITIALIZED",
        both(
            entry_safety, well_formed(entry.env), relation(entry.env, initial_reference)
        ),
    )
    preserved = logic.name(
        "WELL_FORMED_AFTER", both(well_formed(p_next), well_formed(a_next))
    )
    related = logic.name("RELATED_AFTER", relation(p_next, a_next))
    exits_agree = logic.name("EXITS_AGREE", equal(p_exit, a_exit))
    results_agree = logic.name("RESULTS_AGREE", results_agree)
    rank_before = logic.name("RANK_BEFORE", measure(p))
    rank_after = logic.name("RANK_AFTER", measure(p_next))
    obligations = [
        ("01_precondition_nonempty", "sat", precondition),
        ("02_initialization", "unsat", both(precondition, neg(initialized))),
        ("03_invariant_nonempty", "sat", inv),
        ("04_python_operations_defined", "unsat", both(inv, neg(safety))),
        ("05_invariant_preserved", "unsat", both(inv, neg(preserved))),
        ("06_state_correspondence", "unsat", both(inv, neg(related))),
        ("07_exit_agreement", "unsat", both(inv, neg(exits_agree))),
        ("08_return_agreement", "unsat", both(inv, p_exit, neg(results_agree))),
        (
            "09_rank_nonnegative",
            "unsat",
            both(inv, neg(term(BOOL, ">=", rank_before, number(0)))),
        ),
        (
            "10_rank_decreases",
            "unsat",
            both(inv, neg(p_exit), neg(term(BOOL, "<", rank_after, rank_before))),
        ),
    ]
    views = [
        start,
        target,
        p["root"],
        p["goal"],
        p["todo"],
        a["todo"],
        p_next["todo"],
        a_next["todo"],
        p_exit,
        a_exit,
    ]
    views += [read(p["pred"].keys, c) for c in CELLS]
    views += [read(p_next["pred"].values, c) for c in CELLS]
    views += [read(a_next["pred"].values, c) for c in CELLS]
    return logic, obligations, views, entry.safety + vm.safety


SCOPE = """SCOPE: 2x2 obstacle-free grid; any start and target cell in the grid.
Inputs are exact built-in tuples of two exact Python ints, not subclasses.
Python integer arithmetic is unbounded. Ignore resource exhaustion/asynchrony.
Observe ordered queues and dictionary key/value contents, not dictionary order.
No environment consistency, causal-use, or production GridSearch proof is claimed.
MAPPING (supplied): root->root; goal->goal; todo->frontier; pred->parents; dist->costs.
The free(c) helper is translated from its source, not assumed correct.

INVARIANT I(P,A):
  roots, goals, ordered queues, discovered domains, parent values and costs agree;
  in both states: roots/goals are valid, discovered cells belong to the four-cell grid;
  parent and cost dictionaries have the same domain; root is discovered;
  parent[root] is None and cost[root] is 0;
  queue length <= 4; every queued cell is valid/discovered; queue has no duplicates.
  Dictionary values outside their domains are irrelevant.
TERMINATION RANK: 2 * (4 - number_of_discovered_cells) + len(queue).
  Each continuing iteration removes one queued cell and discovers k new cells:
  the rank decreases by 1+k. The inner for has exactly four literal iterations.

TRANSLATION RULES:
  tuple (x,y) -> Cell datatype; list -> Seq Cell;
  dictionary -> membership array plus value array (None is a datatype constructor);
  x = expression -> fresh SSA definition; conditional writes -> ite(condition,new,old);
  q.pop(0) -> seq.nth(q,0), then seq.extract(q,1,len(q)-1), with nonempty obligation;
  q.append(v) -> seq.++(q,seq.unit(v)); d[k]=v -> store of membership and value;
  d[k] -> select, with key-present obligation; 'k in d' -> membership select;
  if -> guarded statements; break -> exit flag; pure helper -> body substitution;
  literal for -> exact expansion; outer while -> ONE symbolic iteration plus induction.
No enumeration of start/goal pairs or unrolling of the outer while is used.
TRUST: this small translator, the independent BFS specification, SMT-LIB semantics,
Z3 and the host runtime. This is a relative proof, not a verified compiler.
"""


def solve(z3, script, views):
    def execute(text):
        try:
            run = subprocess.run(
                [z3, "-in", "-smt2"],
                input=text,
                text=True,
                capture_output=True,
                timeout=15,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return "timeout"
        if run.returncode or "(error" in run.stdout or run.stderr:
            return "error\n" + run.stdout + run.stderr
        return run.stdout.strip()

    output = execute(script)
    status = output.splitlines()[0] if output else "error"
    if status == "sat":
        output = execute(
            script + f"\n(get-value ({' '.join(v.text for v in views)}))\n"
        )
    elif status == "unknown":
        output = execute(script + "\n(get-info :reason-unknown)\n")
    if output.splitlines()[0] not in ("sat", "unsat", "unknown"):
        status = output.splitlines()[0]
    return status, output


def concrete_trace(source):
    """A separate execution illustration, never an input to the symbolic proof.

    Only call after build() admits the source. A line budget stops bad mutations.
    """
    _, loop, _ = parse(source)
    namespace = {}
    exec(compile(source, "<tiny-bfs-trace>", "exec"), namespace)
    routine = namespace["GeneratedApproach"].search
    rows, ticks = [], 0

    def trace(frame, event, _argument):
        nonlocal ticks
        if frame.f_code is routine.__code__:
            ticks += 1
            if ticks > 10000:
                raise RuntimeError("Concrete illustration exceeded its line budget")
            if event == "return" or event == "line" and frame.f_lineno == loop.lineno:
                values = deepcopy(
                    {
                        name: frame.f_locals.get(name)
                        for name in ("root", "goal", "todo", "pred", "dist")
                    }
                )
                rows.append(
                    {
                        "checkpoint": "return" if event == "return" else "loop_head",
                        "state": repr(values),
                    }
                )
        return trace

    previous = sys.gettrace()
    try:
        sys.settrace(trace)
        result = routine(namespace["GeneratedApproach"](), (0, 0), (1, 1))
    finally:
        sys.settrace(previous)
    return rows, repr(result)


def verify(source, output_dir, z3, title):
    output_dir.mkdir(parents=True, exist_ok=True)
    transcript = []

    def log(value=""):
        text = str(value)
        print(text, flush=True)
        transcript.append(text)

    digest = hashlib.sha256(source.encode()).hexdigest()
    log(f"=== {title} ===\nSOURCE SHA256: {digest}\n")
    log(
        "ACTUAL SOURCE:\n"
        + "\n".join(f"{i:3}: {line}" for i, line in enumerate(source.splitlines(), 1))
    )
    log(SCOPE)
    version = subprocess.run(
        [z3, "-version"], capture_output=True, text=True, check=True
    ).stdout.strip()
    summary = {
        "source_sha256": digest,
        "verifier_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "z3": version,
        "scope": SCOPE,
        "results": [],
    }
    log(version)
    try:
        logic, obligations, views, safety = build(source)
        log("GENERATED PYTHON/REFERENCE SSA AND INVARIANT DEFINITIONS:")
        log("\n".join(logic.lines))
        log("GENERATED PYTHON SAFETY CONDITIONS:")
        for note, condition in safety:
            log(f"; {note}\n{condition.text}")
        for name, expected, formula in obligations:
            query = f"(assert {formula.text})\n(check-sat)\n"
            script = "\n".join(logic.lines) + "\n" + query
            path = output_dir / f"{name}.smt2"
            shown = views[:2] if name.startswith("01_") else views
            status, response = solve(z3, script, shown)
            if status == "sat":
                script += f"(get-value ({' '.join(v.text for v in shown)}))\n"
            elif status == "unknown":
                script += "(get-info :reason-unknown)\n"
            path.write_text(script)
            log(f"\nOBLIGATION {name}\nExpected: {expected}\n{query}Z3:\n{response}")
            summary["results"].append(
                {
                    "name": name,
                    "expected": expected,
                    "actual": status,
                    "query": path.name,
                }
            )
        summary["status"] = (
            "proved_within_scope"
            if all(r["expected"] == r["actual"] for r in summary["results"])
            else "unproved"
        )
        log("\nCONCRETE ILLUSTRATION: start=(0,0), goal=(1,1); separate from the proof")
        try:
            rows, returned = concrete_trace(source)
            summary["example_trace"] = rows
            summary["example_return"] = returned
            for i, row in enumerate(rows):
                log(f"Checkpoint {i} ({row['checkpoint']}): {row['state']}")
            log("Returned: " + returned)
        except Exception as exc:  # A buggy admitted source can raise at runtime.
            log(f"Concrete illustration stopped: {type(exc).__name__}: {exc}")
    except (Unsupported, SyntaxError, AttributeError, KeyError, TypeError) as exc:
        summary["status"], summary["reason"] = "unsupported", str(exc)
        log(f"UNSUPPORTED: {exc}")
    log("\nFINAL REPORT:\n" + json.dumps(summary, indent=2))
    (output_dir / "source.py").write_text(source)
    (output_dir / "report.json").write_text(json.dumps(summary, indent=2) + "\n")
    (output_dir / "walkthrough.txt").write_text("\n".join(transcript) + "\n")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source", type=Path, default=Path(__file__).with_name("policy.py")
    )
    parser.add_argument(
        "--output", type=Path, default=Path(__file__).with_name("artifacts")
    )
    parser.add_argument(
        "--mutation",
        action="store_true",
        help="Also check changing the source's pop(0) to pop() against the same BFS specification",
    )
    args = parser.parse_args()
    z3 = shutil.which("z3")
    if not z3:
        parser.error(
            "Install the Z3 executable or put it on PATH; no z3 Python package is needed"
        )
    source = args.source.read_text()
    report = verify(source, args.output / "bfs", z3, "BFS SOURCE PROOF")
    if args.mutation:
        changed = source.replace("todo.pop(0)", "todo.pop()", 1)
        if changed == source:
            parser.error("Mutation target todo.pop(0) not found")
        mutation = verify(
            changed, args.output / "lifo", z3, "LIFO MUTATION AGAINST BFS"
        )
        if mutation["status"] == "proved_within_scope":
            raise SystemExit("ERROR: the deliberate FIFO mutation was accepted")
    raise SystemExit(0 if report["status"] == "proved_within_scope" else 1)


if __name__ == "__main__":
    main()
