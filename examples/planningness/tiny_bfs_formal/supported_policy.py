"""A plain Python BFS, authored in the subset used by the direct-source demo.

Cells are integer IDs 2*x+y in the open 2x2 grid. The root parent is -1.
This is a new fixture, not a translation of policy.py. The verification runner
reads this file and preserves its executable statements, including the class.
"""

from typing import Dict, List, Tuple


class GeneratedApproach:
    def search(self, start: int, target: int) -> Tuple[Dict[int, int], Dict[int, int]]:
        todo: List[int] = [start]
        pred: Dict[int, int] = {start: -1}
        dist: Dict[int, int] = {start: 0}
        while todo:
            cur = todo[0]
            todo = todo[1:]
            if cur == target:
                break

            nx = cur // 2 + 1
            ny = cur % 2
            nxt = 2 * nx + ny
            if 0 <= nx < 2 and 0 <= ny < 2 and nxt not in pred:
                pred[nxt] = cur
                dist[nxt] = dist[cur] + 1
                todo.append(nxt)

            nx = cur // 2 - 1
            ny = cur % 2
            nxt = 2 * nx + ny
            if 0 <= nx < 2 and 0 <= ny < 2 and nxt not in pred:
                pred[nxt] = cur
                dist[nxt] = dist[cur] + 1
                todo.append(nxt)

            nx = cur // 2
            ny = cur % 2 + 1
            nxt = 2 * nx + ny
            if 0 <= nx < 2 and 0 <= ny < 2 and nxt not in pred:
                pred[nxt] = cur
                dist[nxt] = dist[cur] + 1
                todo.append(nxt)

            nx = cur // 2
            ny = cur % 2 - 1
            nxt = 2 * nx + ny
            if 0 <= nx < 2 and 0 <= ny < 2 and nxt not in pred:
                pred[nxt] = cur
                dist[nxt] = dist[cur] + 1
                todo.append(nxt)
        return pred, dist
