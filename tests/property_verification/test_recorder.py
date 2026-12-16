"""Tests for the loop-checkpoint recorder."""

from robocode.property_verification.recorder import loop_lines, record, record_calls


def _count(n):
    i = 0
    seen = []
    for _ in range(2):  # a loop before the search loop is not the search loop
        pass
    while i < n:
        i += 1
        if i == 2:
            continue
        if i == 4:
            break
        for _ in range(i):  # the successor loop
            pass
        seen.append(i)
    return seen


def _forever():
    i = 0
    while True:
        i += 1


def _no_loop(x):
    return x + 1


def test_loop_lines_pick_first_while_and_its_inner_loop():
    """The search loop is the first while; the successor loop is the first loop in it."""
    outer, inner = loop_lines(_count)
    first = _count.__code__.co_firstlineno
    assert (outer - first, inner - first) == (5, 11)


def test_checkpoint_before_every_test_and_at_return():
    """Checkpoints come before each loop test and at return; inner hits are counted."""
    trace = record(_count, 10)
    assert trace.returned and trace.result == [1, 3]
    loop_values = [s.values["i"] for s in trace.snapshots if not s.at_exit]
    assert loop_values == [0, 1, 2, 3]  # after continue too; break skips the test
    assert trace.snapshots[-1].at_exit and trace.snapshots[-1].values["i"] == 4
    hits = [s.inner_hits for s in trace.snapshots]
    assert hits == [0, 2, 0, 4, 0]  # the successor loop ran in steps 1 and 3 only


def test_snapshots_are_copies():
    """Later mutation does not change earlier snapshots."""
    trace = record(_count, 10)
    assert trace.snapshots[1].values["seen"] == [1]
    assert trace.snapshots[-1].values["seen"] == [1, 3]


def test_runaway_loop_is_stopped():
    """A loop that never ends is stopped at the checkpoint limit."""
    trace = record(_forever, max_snapshots=50)
    assert not trace.returned and trace.error == "stopped: checkpoint limit"


def test_function_without_loop_is_rejected():
    """A function without a while loop has no search loop to record."""
    try:
        loop_lines(_no_loop)
    except ValueError:
        return
    raise AssertionError("expected ValueError")


def _score(cell):
    return cell[0] + cell[1]


def _pick(cells):
    return min(cells, key=_score)


def test_record_calls_logs_arguments_and_results():
    """Every call to a watched function is logged with its arguments and result."""
    trace = record_calls(_pick, [(2, 2), (0, 1), (1, 3)], watch={"scorer": _score})
    assert trace.returned and trace.result == (0, 1)
    assert [(c.args["cell"], c.returned) for c in trace.calls["scorer"]] == [
        ((2, 2), 4),
        ((0, 1), 1),
        ((1, 3), 4),
    ]
