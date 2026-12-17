
MAXW: int = 4
MAXH: int = 4
MAXN: int = 16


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
                    parent[w] = s
                    assert parent[w] != -1                                   # W2 at the write
                    assert adjacent(W, parent[w], w) and free(W, walls, w)  # W4 at the write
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
        first: int = cur
        assert first == s
        assert found == g


W: int = MAXW
H: int = MAXH
walls: int = nondet_int()
s: int = nondet_int()
g: int = nondet_int()
__ESBMC_assume(0 <= walls and walls < (1 << (W * H)))
__ESBMC_assume(0 <= s and s < W * H and 0 <= g and g < W * H)
__ESBMC_assume(free(W, walls, s))
bfs_check(W, H, walls, s, g)
