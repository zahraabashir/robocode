import sys
sys.argv = ["x", "3", "3"]
import os
exec(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "enumerate.py")).read().split("progs =")[0])
from collections import Counter
from robocode.property_verification import worklist, validate
from robocode.property_verification.recorder import record
from robocode.property_verification.worklist_programs import bfs
kinds = Counter()
example = None
for p in all_grids(3, 3):
    run = worklist.build_run(record(bfs, p), p, validate.QUEUE)
    v = worklist.CHECKS["L0.2"](run)
    if v.status == "fail":
        s = p.starts[0][0]
        kinds["start is the goal" if p.is_goal(s) else "other"] += 1
        if not p.is_goal(s) and example is None:
            example = (p, v.detail)
print(dict(kinds))
print(example)
