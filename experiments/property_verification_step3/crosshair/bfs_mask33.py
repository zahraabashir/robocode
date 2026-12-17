"""Same BFS; inputs are bounded ints (walls as a bitmask) so the input space is finite."""
from bfs_target import bfs as _bfs_unchecked, neighbors, _sound  # noqa: F401
from collections import deque


def run(W: int, H: int, walls: int, s: int, g: int) -> list | None:
    """
    pre: 1 <= W <= 3 and 1 <= H <= 3
    pre: 0 <= walls < 2 ** (W * H)
    pre: 0 <= s < W * H and 0 <= g < W * H
    pre: not (walls >> s) & 1
    post: _sound(__return__, (s % W, s // W), (g % W, g // W), W, H, frozenset((i % W, i // W) for i in range(W * H) if (walls >> i) & 1))
    """
    blocked = frozenset((i % W, i // W) for i in range(W * H) if (walls >> i) & 1)
    start, goal = (s % W, s // W), (g % W, g // W)
    frontier = deque([start])
    parent = {start: None}
    while frontier:
        assert all(f in parent for f in frontier)
        v = frontier.popleft()
        if v == goal:
            path = [v]
            while parent[path[-1]] is not None:
                path.append(parent[path[-1]])
            return path[::-1]
        for w in neighbors(W, H, blocked, v):
            if w not in parent:
                parent[w] = v
                frontier.append(w)
    return None
