"""Generate an integer RRT for ESBMC (same algorithm as tree_programs.rrt, abstracted to
integers): K iterations, each with an unknown sample; one unknown circular obstacle;
unknown start and goal. Properties are checked when a node is added (T2, T3, T4, T6, T8)
and on the returned path (T9)."""

TEMPLATE = '''
K: int = {k}
SIZE: int = 12
ETA: int = {eta}
E: int = 4
GR2: int = 2


def d2(ax: int, ay: int, bx: int, by: int) -> int:
    return (ax - bx) * (ax - bx) + (ay - by) * (ay - by)


def free(cx: int, cy: int, r: int, x: int, y: int) -> bool:
    return 0 <= x and x <= SIZE and 0 <= y and y <= SIZE and d2(x, y, cx, cy) > r * r


def edge_free(cx: int, cy: int, r: int, ax: int, ay: int, bx: int, by: int) -> bool:
    # the policy's own edge check: E + 1 evenly spaced points, compared exactly (scaled by E)
    k: int = 0
    while k <= E:
        px: int = ax * E + (bx - ax) * k
        py: int = ay * E + (by - ay) * k
        if d2(px, py, cx * E, cy * E) <= r * r * E * E:
            return False
        k = k + 1
    return True


def clamp(d: int, m: int) -> int:
    if d > m:
        return m
    if d < -m:
        return -m
    return d


def rrt_check(cx: int, cy: int, r: int, sx: int, sy: int, gx: int, gy: int) -> None:
    xs: list[int] = [0] * (K + 1)
    ys: list[int] = [0] * (K + 1)
    par: list[int] = [-1] * (K + 1)
    xs[0] = sx
    ys[0] = sy
    n: int = 1
    found: int = -1
    it: int = 0
    while it < K:
        it = it + 1
        tx: int = nondet_int()
        ty: int = nondet_int()
        __ESBMC_assume(0 <= tx and tx <= SIZE and 0 <= ty and ty <= SIZE)
        best: int = 0
        bd: int = d2(xs[0], ys[0], tx, ty)
        j: int = 1
        while j < n:
            dj: int = d2(xs[j], ys[j], tx, ty)
            if dj < bd:
                best = j
                bd = dj
            j = j + 1
{parent_choice}
        nx: int = xs[best] + clamp(tx - xs[best], {step})
        ny: int = ys[best] + clamp(ty - ys[best], {step})
        if not free(cx, cy, r, nx, ny):
            continue
{edge_check}
        xs[n] = nx
        ys[n] = ny
        par[n] = best
        # checks when the node is added
        assert 0 <= par[n] and par[n] < n                                   # T2
        assert free(cx, cy, r, nx, ny)                                      # T3
        assert edge_free(cx, cy, r, xs[par[n]], ys[par[n]], nx, ny)         # T4
        assert -ETA <= nx - xs[par[n]] and nx - xs[par[n]] <= ETA           # T6
        assert -ETA <= ny - ys[par[n]] and ny - ys[par[n]] <= ETA           # T6
        m: int = 0
        while m < n:                                                         # T8
            assert d2(xs[par[n]], ys[par[n]], tx, ty) <= d2(xs[m], ys[m], tx, ty)
            m = m + 1
        n = n + 1
        if d2(nx, ny, gx, gy) <= GR2:
            found = n - 1
            break
    if found >= 0:
        # T9: the returned path is the parent chain from the start, every edge valid
        cur: int = found
        steps: int = 0
        while par[cur] != -1 and steps < n:
            p: int = par[cur]
            assert p < cur and edge_free(cx, cy, r, xs[p], ys[p], xs[cur], ys[cur])
            cur = p
            steps = steps + 1
        assert cur == 0
        assert d2(xs[found], ys[found], gx, gy) <= GR2


cx: int = nondet_int()
cy: int = nondet_int()
r: int = nondet_int()
sx: int = nondet_int()
sy: int = nondet_int()
gx: int = nondet_int()
gy: int = nondet_int()
__ESBMC_assume(0 <= cx and cx <= SIZE and 0 <= cy and cy <= SIZE and 1 <= r and r <= 3)
__ESBMC_assume(0 <= gx and gx <= SIZE and 0 <= gy and gy <= SIZE)
__ESBMC_assume(free(cx, cy, r, sx, sy))
rrt_check(cx, cy, r, sx, sy, gx, gy)
'''

EDGE = "        if not edge_free(cx, cy, r, xs[best], ys[best], nx, ny):\n            continue"
RANDOM_PARENT = ("        best = nondet_int()\n        __ESBMC_assume(0 <= best and best < n)")
VARIANTS = {
    "": dict(edge_check=EDGE, step="ETA", parent_choice=""),
    "_no_edge_check": dict(edge_check="", step="ETA", parent_choice=""),
    "_long_step": dict(edge_check=EDGE, step="2 * ETA", parent_choice=""),
    "_random_parent": dict(edge_check=EDGE, step="ETA", parent_choice=RANDOM_PARENT),
}
for k in (2, 3, 4, 6, 8):
    for suffix, parts in VARIANTS.items():
        name = f"rrt_k{k}{suffix}.py"
        with open(name, "w") as f:
            f.write(TEMPLATE.format(k=k, eta=3, **parts))
