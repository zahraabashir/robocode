"""Generate a typed integer-cell counterpart and Nagini proof annotations.

This is an explicit representation adapter, not a general Python compiler.
Cells (x,y) become 2*x+y; the root parent None becomes -1. The generated
annotated source is Nagini's proof subject. A separate runner checks its
erasure and compares the counterpart to policy.py on all 16 permitted inputs.
"""

import ast


MOVES = ((1, 0), (-1, 0), (0, 1), (0, -1))

HEADER = '''from typing import Dict, List, Tuple
from nagini_contracts.contracts import *
from nagini_contracts.obligations import MustTerminate


@Pure
def _model_agree(pred: Dict[int, int], dist: Dict[int, int],
                 seen: PSet[int], parents: PSeq[int], costs: PSeq[int]) -> bool:
    Requires(Acc(dict_pred(pred), 1/2))
    Requires(Acc(dict_pred(dist), 1/2))
    Requires(len(parents) == 4 and len(costs) == 4)
    return (len(pred) == len(seen) and len(dist) == len(seen)
            and Forall(int, lambda k: Implies(0 <= k < 4,
                ((k in pred) == (k in seen)) and ((k in dist) == (k in seen))
                and Implies(k in pred and k in dist,
                    pred[k] == parents[k] and dist[k] == costs[k]))))


def search_ids(start: int, target: int) -> Tuple[Dict[int, int], Dict[int, int]]:
    Requires(type(start) == int and type(target) == int)
    Requires(0 <= start < 4 and 0 <= target < 4)
    Requires(MustTerminate(20))
    Ensures(Acc(dict_pred(Result()[0])))
    Ensures(Acc(dict_pred(Result()[1])))
    todo: List[int] = [start]
    pred: Dict[int, int] = {start: -1}
    dist: Dict[int, int] = {start: 0}
    _model_q = PSeq(start)
    _model_seen = PSet(start)
    _model_parents = PSeq(-1, -1, -1, -1)
    _model_costs = PSeq(0, 0, 0, 0)
    while todo:
        Invariant(Acc(list_pred(todo)))
        Invariant(Acc(dict_pred(pred)))
        Invariant(Acc(dict_pred(dist)))
        Invariant(0 <= start < 4 and 0 <= target < 4)
        Invariant(ToSeq(todo) == _model_q)
        Invariant(len(_model_parents) == 4 and len(_model_costs) == 4)
        Invariant(len(_model_seen - PSet(0, 1, 2, 3)) == 0)
        Invariant(0 <= len(pred) <= 4)
        Invariant(_model_agree(pred, dist, _model_seen, _model_parents, _model_costs))
        Invariant(Forall(todo, lambda k: 0 <= k < 4 and k in pred and k in dist))
        Invariant(MustTerminate(2 * (4 - len(pred)) + len(todo) + 1))
'''


def annotated_source(mutation="none"):
    if mutation not in ("none", "lifo", "wrong_cost", "wrong_return"):
        raise ValueError("Unsupported demo mutation")
    pop = "        cur = todo[-1]\n        todo = todo[:-1]\n" if mutation == "lifo" else "        cur = todo[0]\n        todo = todo[1:]\n"
    code = HEADER + pop + '''        _model_cur = _model_q[0]
        _model_q = _model_q.drop(1)
        Assert(cur == _model_cur)  # The implementation must select the FIFO head.
        Assert((cur == target) == (_model_cur == target))
        if cur == target:
            break
'''
    for dx, dy in MOVES:
        increment = 2 if mutation == "wrong_cost" else 1
        code += f'''        # Source neighbor ({dx}, {dy}); the literal loop is expanded exactly.
        nx = cur // 2 + ({dx})
        ny = cur % 2 + ({dy})
        nxt = 2 * nx + ny
        if 0 <= nx < 2 and 0 <= ny < 2 and nxt not in pred:
            pred[nxt] = cur
            dist[nxt] = dist[cur] + {increment}
            todo.append(nxt)
        # Reference transition uses its own selected node and state.
        _model_nx = _model_cur // 2 + ({dx})
        _model_ny = _model_cur % 2 + ({dy})
        _model_nxt = 2 * _model_nx + _model_ny
        if 0 <= _model_nx < 2 and 0 <= _model_ny < 2 and _model_nxt not in _model_seen:
            _model_parents = _model_parents.update(_model_nxt, _model_cur)
            _model_costs = _model_costs.update(_model_nxt, _model_costs[_model_cur] + 1)
            _model_seen = _model_seen + PSet(_model_nxt)
            _model_q = _model_q + PSeq(_model_nxt)
        Assert(ToSeq(todo) == _model_q)
        Assert(_model_agree(pred, dist, _model_seen, _model_parents, _model_costs))
'''
    returned = "dist, pred" if mutation == "wrong_return" else "pred, dist"
    code += f'''    returned_pred, returned_dist = {returned}
    Assert(_model_agree(returned_pred, returned_dist, _model_seen, _model_parents, _model_costs))
    return returned_pred, returned_dist
'''
    return code


class EraseAnnotations(ast.NodeTransformer):
    """Remove only the proof scaffolding reserved by this generated template."""

    def visit_ImportFrom(self, node):
        return None if (node.module or "").startswith("nagini_contracts") else node

    def visit_FunctionDef(self, node):
        if node.name.startswith("_model_"):
            return None
        node.decorator_list = []
        return self.generic_visit(node)

    def visit_Expr(self, node):
        if isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name) and node.value.func.id in {"Requires", "Ensures", "Invariant", "Assert"}:
            return None
        return node

    def visit_Assign(self, node):
        if any(isinstance(target, ast.Name) and target.id.startswith("_model_") for target in node.targets):
            return None
        return node

    def visit_If(self, node):
        if any(isinstance(item, ast.Name) and item.id.startswith("_model_") for item in ast.walk(node.test)):
            return None
        return self.generic_visit(node)


def erased_source(source):
    return ast.unparse(ast.fix_missing_locations(EraseAnnotations().visit(ast.parse(source)))) + "\n"


def expected_counterpart(mutation="none"):
    """Independent plain template used to check the annotation erasure."""
    pop = "cur = todo[-1]\n        todo = todo[:-1]" if mutation == "lifo" else "cur = todo[0]\n        todo = todo[1:]"
    code = f'''from typing import Dict, List, Tuple

def search_ids(start: int, target: int) -> Tuple[Dict[int, int], Dict[int, int]]:
    todo: List[int] = [start]
    pred: Dict[int, int] = {{start: -1}}
    dist: Dict[int, int] = {{start: 0}}
    while todo:
        {pop}
        if cur == target:
            break
'''
    for dx, dy in MOVES:
        code += f'''        nx = cur // 2 + ({dx})
        ny = cur % 2 + ({dy})
        nxt = 2 * nx + ny
        if 0 <= nx < 2 and 0 <= ny < 2 and nxt not in pred:
            pred[nxt] = cur
            dist[nxt] = dist[cur] + {2 if mutation == 'wrong_cost' else 1}
            todo.append(nxt)
'''
    code += f"    returned_pred, returned_dist = {'dist, pred' if mutation == 'wrong_return' else 'pred, dist'}\n    return returned_pred, returned_dist\n"
    return code
