"""Ground truth for the fixed-map RRT files: run every sequence of unknown values
(each in 0..12) in CPython, by depth-first replay of the choice sequence."""

import sys
import time


class Reject(Exception):
    pass


def assume(c):
    if not c:
        raise Reject


for name in sys.argv[1:]:
    src = open(name).read().replace(
        "found = n - 1", "found = n - 1\n            FOUND[0] += 1"
    )
    code = compile(src, name, "exec")
    t0 = time.time()
    found = [0]
    runs = rejected = fails = 0
    first_fail = None
    prefix: list[int] = []
    while True:
        trace: list[int] = []

        def nondet():
            v = prefix[len(trace)] if len(trace) < len(prefix) else 0
            trace.append(v)
            return v

        try:
            exec(code, {"nondet_int": nondet, "__ESBMC_assume": assume, "FOUND": found})
            runs += 1
        except Reject:
            rejected += 1
        except AssertionError:
            runs += 1
            fails += 1
            first_fail = first_fail or list(trace)
        i = len(trace) - 1
        while i >= 0 and trace[i] == 12:
            i -= 1
        if i < 0:
            break
        prefix = trace[:i] + [trace[i] + 1]
    print(
        f"{name:34s} runs={runs:,} rejected={rejected:,} reached goal={found[0]:,} "
        f"failures={fails:,} first={first_fail} ({time.time() - t0:.1f} s)",
        flush=True,
    )
