"""Generate the integer-list BFS for ESBMC at several grid bounds.

Same algorithm as worklist_programs.bfs (FIFO queue, parent map, goal tested when a
cell leaves the queue), 4-connected, one start, one goal. Cells are numbered
y * W + x; walls are a bitmask; parent[c] is -1 (not reached), -2 (the start) or a cell.
Properties: W2 and W4 at every loop test (the checkpoint), W9 at exit.
MUTANT=wrong_parent records the start as every parent (should break W4);
MUTANT=wrong_return drops the start from the returned path (should break W9).
"""
import sys

TEMPLATE = '''
MAXW: int = {maxw}
MAXH: int = {maxh}
MAXN: int = {maxn}


def free(W: int, walls: int, c: int) -> bool:
    return ((walls >> c) & 1) == 0


def adjacent(W: int, a: int, b: int) -> bool:
    dx: int = a % W - b % W
    dy: int = a // W - b // W
    return (dx == 1 or dx == -1) and dy == 0 or (dy == 1 or dy == -1) and dx == 0


def bfs_check(W: int, H: int, walls: int, s: int, g: int) -> None:
    N: int = W * H
    parent: list[int] = [-1] * MAXN
    queue: list[int] = [0] * MAXN
    head: int = 0
    tail: int = 0
    queue[tail] = s
    tail = tail + 1
    parent[s] = -2
    found: int = -1
    while head < tail:
        # W2: every queued cell is reached
        i: int = head
        while i < tail:
            assert parent[queue[i]] != -1
            i = i + 1
        # W4: every parent link is a legal move into a free cell
        c: int = 0
        while c < N:
            if parent[c] >= 0:
                assert adjacent(W, parent[c], c) and free(W, walls, c)
            c = c + 1
        v: int = queue[head]
        head = head + 1
        if v == g:
            found = v
            break
        vx: int = v % W
        vy: int = v // W
        k: int = 0
        while k < 4:
            nx: int = vx
            ny: int = vy
            if k == 0:
                nx = vx + 1
            elif k == 1:
                nx = vx - 1
            elif k == 2:
                ny = vy + 1
            else:
                ny = vy - 1
            if 0 <= nx and nx < W and 0 <= ny and ny < H:
                w: int = ny * W + nx
                if free(W, walls, w) and parent[w] == -1:
                    parent[w] = {parent_expr}
                    queue[tail] = w
                    tail = tail + 1
            k = k + 1
    if found >= 0:
        # W9: the returned path follows parent links back to the start by legal moves
        cur: int = found
        steps: int = 0
        while parent[cur] != -2 and steps < N:
            p: int = parent[cur]
            assert p >= 0 and adjacent(W, p, cur) and free(W, walls, cur)
            cur = p
            steps = steps + 1
        first: int = {first_expr}
        assert first == s
        assert found == g


W: int = nondet_int()
H: int = nondet_int()
walls: int = nondet_int()
s: int = nondet_int()
g: int = nondet_int()
__ESBMC_assume(1 <= W and W <= MAXW and 1 <= H and H <= MAXH)
__ESBMC_assume(0 <= walls and walls < (1 << (W * H)))
__ESBMC_assume(0 <= s and s < W * H and 0 <= g and g < W * H)
__ESBMC_assume(free(W, walls, s))
bfs_check(W, H, walls, s, g)
'''

for maxw, maxh in [(2, 2), (3, 3), (4, 4), (5, 5)]:
    for mutant in ("", "wrong_parent", "wrong_return"):
        parent_expr = "s" if mutant == "wrong_parent" else "v"
        # wrong_return: the path is reported from the cell after the start
        first_expr = "found if cur == s and found != s else cur" if mutant == "wrong_return" else "cur"
        name = f"bfs_int_{maxw}x{maxh}" + (f"_{mutant}" if mutant else "") + ".py"
        with open(name, "w") as f:
            f.write(TEMPLATE.format(maxw=maxw, maxh=maxh, maxn=maxw * maxh,
                                    parent_expr=parent_expr, first_expr=first_expr))
        print(name)
