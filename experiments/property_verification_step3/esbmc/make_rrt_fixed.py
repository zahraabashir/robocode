"""Make fixed-map versions of the generated RRT files (run make_rrt.py first).

fixed:  circle (6,6) r=2, start (2,6), goal (9,7); only the K samples are unknown.
        The straight line start->goal crosses the circle; going around it reaches the
        goal in 2 steps, e.g. (2,6) -> (5,9) -> (8,8), so T9 is exercised at K = 2.
circle: same circle; start and goal unknown again (next rung of the ladder)."""

import sys

TAIL_START = "cx: int = nondet_int()"
FIXED = "rrt_check(6, 6, 2, 2, 6, 9, 7)\n"
CIRCLE = """sx: int = nondet_int()
sy: int = nondet_int()
gx: int = nondet_int()
gy: int = nondet_int()
__ESBMC_assume(0 <= gx and gx <= SIZE and 0 <= gy and gy <= SIZE)
__ESBMC_assume(free(6, 6, 2, sx, sy))
rrt_check(6, 6, 2, sx, sy, gx, gy)
"""

for k in sys.argv[1:]:
    for suffix in ("", "_no_edge_check", "_long_step", "_random_parent"):
        src = open(f"rrt_k{k}{suffix}.py").read()
        head = src[: src.index(TAIL_START)]
        for mode, tail in (("fixed", FIXED), ("circle", CIRCLE)):
            with open(f"rrt_k{k}_{mode}{suffix}.py", "w") as f:
                f.write(head + tail)
