"""Standalone BFS (same logic as worklist_programs.bfs, 4-connected, one start,
one goal) with catalogue properties as contracts, for a CrossHair smoke test."""
from collections import deque

MOVES = ((1, 0), (-1, 0), (0, 1), (0, -1))


def neighbors(width: int, height: int, blocked: frozenset, v: tuple) -> list:
    out = []
    for dx, dy in MOVES:
        w = (v[0] + dx, v[1] + dy)
        if 0 <= w[0] < width and 0 <= w[1] < height and w not in blocked:
            out.append(w)
    return out


def _sound(path, start, goal, width, height, blocked) -> bool:
    return path is None or (
        path[0] == start
        and path[-1] == goal
        and all(b in neighbors(width, height, blocked, a) for a, b in zip(path, path[1:]))
    )


def bfs(width: int, height: int, blocked: frozenset[tuple[int, int]],
        start: tuple[int, int], goal: tuple[int, int]) -> list | None:
    """
    pre: 1 <= width <= 3 and 1 <= height <= 3
    pre: 0 <= start[0] < width and 0 <= start[1] < height
    pre: 0 <= goal[0] < width and 0 <= goal[1] < height
    pre: start not in blocked
    post: _sound(__return__, start, goal, width, height, blocked)
    """
    frontier = deque([start])
    parent = {start: None}
    while frontier:
        assert all(f in parent for f in frontier)                      # W2
        assert all(v == start or v in neighbors(width, height, blocked, p)
                   for v, p in parent.items())                         # W4
        v = frontier.popleft()
        if v == goal:
            path = [v]
            while parent[path[-1]] is not None:
                path.append(parent[path[-1]])
            return path[::-1]
        for w in neighbors(width, height, blocked, v):
            if w not in parent:
                parent[w] = v
                frontier.append(w)
    return None


def bfs_wrong_return(width: int, height: int, blocked: frozenset[tuple[int, int]],
                     start: tuple[int, int], goal: tuple[int, int]) -> list | None:
    """Mutant: drops the first cell of the path.
    pre: 1 <= width <= 3 and 1 <= height <= 3
    pre: 0 <= start[0] < width and 0 <= start[1] < height
    pre: 0 <= goal[0] < width and 0 <= goal[1] < height
    pre: start not in blocked
    post: _sound(__return__, start, goal, width, height, blocked)
    """
    frontier = deque([start])
    parent = {start: None}
    while frontier:
        v = frontier.popleft()
        if v == goal:
            path = [v]
            while parent[path[-1]] is not None:
                path.append(parent[path[-1]])
            return path[::-1][1:]
        for w in neighbors(width, height, blocked, v):
            if w not in parent:
                parent[w] = v
                frontier.append(w)
    return None


def bfs_wrong_parent(width: int, height: int, blocked: frozenset[tuple[int, int]],
                     start: tuple[int, int], goal: tuple[int, int]) -> list | None:
    """Mutant: records the start as every node's parent (should break W4).
    pre: 1 <= width <= 3 and 1 <= height <= 3
    pre: 0 <= start[0] < width and 0 <= start[1] < height
    pre: 0 <= goal[0] < width and 0 <= goal[1] < height
    pre: start not in blocked
    """
    frontier = deque([start])
    parent = {start: None}
    while frontier:
        assert all(v == start or v in neighbors(width, height, blocked, p)
                   for v, p in parent.items())                         # W4
        v = frontier.popleft()
        if v == goal:
            return [start, v]
        for w in neighbors(width, height, blocked, v):
            if w not in parent:
                parent[w] = start
                frontier.append(w)
    return None


def bfs_1x(width: int, height: int, blocked: frozenset[tuple[int, int]],
        start: tuple[int, int], goal: tuple[int, int]) -> list | None:
    """
    pre: 1 <= width <= 2 and 1 <= height <= 2
    pre: all(0 <= b[0] < width and 0 <= b[1] < height for b in blocked)
    pre: 0 <= start[0] < width and 0 <= start[1] < height
    pre: 0 <= goal[0] < width and 0 <= goal[1] < height
    pre: start not in blocked
    post: _sound(__return__, start, goal, width, height, blocked)
    """
    frontier = deque([start])
    parent = {start: None}
    while frontier:
        assert all(f in parent for f in frontier)                      # W2
        assert all(v == start or v in neighbors(width, height, blocked, p)
                   for v, p in parent.items())                         # W4
        v = frontier.popleft()
        if v == goal:
            path = [v]
            while parent[path[-1]] is not None:
                path.append(parent[path[-1]])
            return path[::-1]
        for w in neighbors(width, height, blocked, v):
            if w not in parent:
                parent[w] = v
                frontier.append(w)
    return None




def bfs_2x(width: int, height: int, blocked: frozenset[tuple[int, int]],
        start: tuple[int, int], goal: tuple[int, int]) -> list | None:
    """
    pre: 1 <= width <= 3 and 1 <= height <= 2
    pre: all(0 <= b[0] < width and 0 <= b[1] < height for b in blocked)
    pre: 0 <= start[0] < width and 0 <= start[1] < height
    pre: 0 <= goal[0] < width and 0 <= goal[1] < height
    pre: start not in blocked
    post: _sound(__return__, start, goal, width, height, blocked)
    """
    frontier = deque([start])
    parent = {start: None}
    while frontier:
        assert all(f in parent for f in frontier)                      # W2
        assert all(v == start or v in neighbors(width, height, blocked, p)
                   for v, p in parent.items())                         # W4
        v = frontier.popleft()
        if v == goal:
            path = [v]
            while parent[path[-1]] is not None:
                path.append(parent[path[-1]])
            return path[::-1]
        for w in neighbors(width, height, blocked, v):
            if w not in parent:
                parent[w] = v
                frontier.append(w)
    return None


