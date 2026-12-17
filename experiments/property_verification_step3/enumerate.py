"""Baseline for strength 2: enumerate EVERY grid up to a size bound (all wall layouts,
every free start, every goal, 4- and 8-connected) and run the step-2 checks on each."""
import sys, time
from robocode.property_verification import validate, worklist
from robocode.property_verification.grid import GridProblem

def all_grids(max_w, max_h):
    for w in range(1, max_w + 1):
        for h in range(1, max_h + 1):
            cells = [(x, y) for y in range(h) for x in range(w)]
            for mask in range(2 ** len(cells)):
                blocked = frozenset(c for i, c in enumerate(cells) if mask >> i & 1)
                free = [c for c in cells if c not in blocked]
                for s in free:
                    for g in cells:
                        for diag in (False, True):
                            yield GridProblem(w, h, blocked, ((s, 0.0),), frozenset({g}), diag)

progs = {p.name: p for p in validate.ALL_PROGRAMS}
default_for = lambda p: [pid for pid in validate.FAMILY_CHECKS[p.family] if pid not in worklist.OPTIONAL]
max_w, max_h = int(sys.argv[1]), int(sys.argv[2])
grids = list(all_grids(max_w, max_h))
print(f"grids up to {max_w}x{max_h}: {len(grids)} problems")
for name in sys.argv[3:]:
    t = time.time()
    tallies = validate.run_program(progs[name], grids)
    fails = {pid: tallies[pid].counts["fail"] for pid in default_for(progs[name]) if tallies[pid].counts["fail"]}
    print(f"{name:28s} {time.time() - t:6.1f}s  default-run failures: {fails or 'none'}")
