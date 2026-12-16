"""Record a function's local variables at every test of its search loop.

The search loop is the first ``while`` loop in the function body. A snapshot is
taken each time its test is about to run (before the first iteration, after each
iteration, after ``continue``) and once more when the function returns, which is
where ``break`` and ``return`` inside the loop end up. The snapshot also says how
many times the first loop nested inside the search loop (the successor loop) ran
its header since the previous snapshot: zero means the step expanded nothing.

``record_calls`` is the second recorder, for decisions without a loop (one-step
choice): it logs every call to the functions it is told to watch, such as the
policy's scoring function, with their arguments and return values.

Nothing in the recorded program is changed; recording uses ``sys.settrace`` and
``sys.setprofile``.
"""

from __future__ import annotations

import ast
import copy
import inspect
import sys
import textwrap
import types
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator


@dataclass
class Snapshot:
    """Deep-copied locals at one checkpoint."""

    values: dict[str, Any]
    inner_hits: int
    at_exit: bool


@dataclass
class Trace:
    """Everything recorded about one call."""

    snapshots: list[Snapshot] = field(default_factory=list)
    result: Any = None
    returned: bool = False
    error: str | None = None


class _Abort(Exception):
    """Raised inside the traced call to stop a run that exceeds its limits."""


def _loops(body: list[ast.stmt]) -> Iterator[ast.While | ast.For]:
    """Loops in source order, not entering nested functions or classes."""
    for stmt in body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(stmt, (ast.While, ast.For)):
            yield stmt
        for name in ("body", "orelse", "finalbody", "handlers"):
            children = getattr(stmt, name, None)
            if isinstance(children, list):
                yield from _loops([c for c in children if isinstance(c, ast.stmt)])
            if name == "handlers" and children:
                for handler in children:
                    yield from _loops(handler.body)


def loop_lines(func: Callable[..., Any]) -> tuple[int, int | None]:
    """Line of the search loop (first ``while``) and of the first loop inside it."""
    source = textwrap.dedent(inspect.getsource(func))
    node = ast.parse(source).body[0]
    assert isinstance(node, ast.FunctionDef)
    offset = func.__code__.co_firstlineno - 1
    outer = next(
        (loop for loop in _loops(node.body) if isinstance(loop, ast.While)), None
    )
    if outer is None:
        raise ValueError(f"{func.__name__} has no while loop")
    inner = next(_loops(outer.body), None)
    return outer.lineno + offset, (inner.lineno + offset if inner else None)


_ATOMS = (int, float, str, bool, bytes, type(None))


def _copy_value(value: Any) -> Any:
    """A deep copy that is fast for the plain data search code keeps (numbers,
    tuples, lists, dicts, sets, deques); anything else goes through deepcopy."""
    if isinstance(value, _ATOMS):
        return value
    if isinstance(value, tuple):
        if all(isinstance(item, _ATOMS) for item in value):
            return value
        return tuple(_copy_value(item) for item in value)
    if isinstance(value, list):
        return [_copy_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _copy_value(item) for key, item in value.items()}
    if isinstance(value, (set, frozenset)):
        return type(value)(value)  # elements are hashable, hence immutable here
    if isinstance(value, deque):
        return deque(_copy_value(item) for item in value)
    return copy.deepcopy(value)


def _copy(values: dict[str, Any], skip: frozenset[str]) -> dict[str, Any]:
    return {
        key: _copy_value(value)
        for key, value in values.items()
        if key not in skip
        and not callable(value)
        and not isinstance(value, types.ModuleType)
    }


def record(
    func: Callable[..., Any],
    *args: Any,
    owner: Callable[..., Any] | None = None,
    skip: frozenset[str] = frozenset({"problem", "rng"}),
    max_snapshots: int = 20_000,
    max_lines: int = 2_000_000,
    **kwargs: Any,
) -> Trace:
    """Call ``func(*args, **kwargs)`` and record its search loop's checkpoints.

    ``owner`` is the function whose body holds the search loop, when ``func`` only
    delegates to it (default: ``func`` itself).

    A run that takes more than ``max_snapshots`` checkpoints or ``max_lines`` line
    events is stopped and reported with ``error`` set (it did not terminate within
    the harness limits).
    """
    owner = owner or func
    outer, inner = loop_lines(owner)
    code = owner.__code__
    trace = Trace()
    counters = {"hits": 0, "lines": 0}

    def local(frame: types.FrameType, event: str, arg: Any) -> Any:
        del arg
        if event == "line":
            counters["lines"] += 1
            if counters["lines"] > max_lines:
                raise _Abort("line limit")
            if frame.f_lineno == outer:
                trace.snapshots.append(
                    Snapshot(_copy(frame.f_locals, skip), counters["hits"], False)
                )
                counters["hits"] = 0
                if len(trace.snapshots) > max_snapshots:
                    raise _Abort("checkpoint limit")
            elif frame.f_lineno == inner:
                counters["hits"] += 1
        elif event == "return" and trace.error is None:
            trace.snapshots.append(
                Snapshot(_copy(frame.f_locals, skip), counters["hits"], True)
            )
        return local

    def global_trace(frame: types.FrameType, event: str, arg: Any) -> Any:
        del arg
        if event == "call" and frame.f_code is code:
            return local
        return None

    previous = sys.gettrace()
    sys.settrace(global_trace)
    try:
        result = func(*args, **kwargs)
        trace.result = copy.deepcopy(result)
        trace.returned = True
    except _Abort as exc:
        trace.error = f"stopped: {exc}"
    except Exception as exc:  # pylint: disable=broad-exception-caught
        trace.error = repr(exc)
    finally:
        sys.settrace(previous)
    if trace.error is not None and trace.snapshots and trace.snapshots[-1].at_exit:
        trace.snapshots.pop()
    return trace


@dataclass
class Call:
    """One call to a watched function: its arguments and what it returned."""

    args: dict[str, Any]
    returned: Any


@dataclass
class CallTrace:
    """Calls to watched functions made while ``func`` ran, by watch name."""

    calls: dict[str, list[Call]] = field(default_factory=dict)
    result: Any = None
    returned: bool = False
    error: str | None = None


def record_calls(
    func: Callable[..., Any],
    *args: Any,
    watch: dict[str, Callable[..., Any]],
    skip: frozenset[str] = frozenset({"problem", "rng"}),
    **kwargs: Any,
) -> CallTrace:
    """Call ``func(*args, **kwargs)`` and log every call to the watched functions."""
    codes = {target.__code__: name for name, target in watch.items()}
    trace = CallTrace(calls={name: [] for name in watch})
    pending: dict[int, tuple[str, dict[str, Any]]] = {}

    def profiler(frame: types.FrameType, event: str, arg: Any) -> None:
        if event == "call" and frame.f_code in codes:
            pending[id(frame)] = (codes[frame.f_code], _copy(frame.f_locals, skip))
        elif event == "return" and id(frame) in pending:
            name, values = pending.pop(id(frame))
            trace.calls[name].append(Call(values, _copy_value(arg)))

    previous = sys.getprofile()
    sys.setprofile(profiler)
    try:
        result = func(*args, **kwargs)
        trace.result = _copy_value(result)
        trace.returned = True
    except Exception as exc:  # pylint: disable=broad-exception-caught
        trace.error = repr(exc)
    finally:
        sys.setprofile(previous)
    return trace
