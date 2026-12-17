"""Strength 2 by enumeration: run the default-run checks (Layers 0-1) on EVERY 4x4 grid
problem: all 2^16 wall layouts, every free start, every goal cell, 4- and 8-connected.
Smaller grids are covered: a W'xH' grid behaves like the 4x4 grid with the other cells
walled. Work is split by wall layout across processes."""
import sys
import time
from multiprocessing import Pool

SIZE = 4
OUT = "outputs/property_verification_step3/enum4x4_chunks"  # run from the repo root
CHUNK = 64  # wall layouts per task; each finished task is saved, so a rerun resumes


def work(args):
    import json, os
    name, first_mask = args
    done_file = os.path.join(OUT, f"{name}_{first_mask:05d}.json")
    if os.path.exists(done_file):
        with open(done_file) as f:
            n, result = json.load(f)
        return n, result
    from robocode.property_verification import validate, worklist
    from robocode.property_verification.grid import GridProblem

    program = {p.name: p for p in validate.ALL_PROGRAMS}[name]
    cells = [(x, y) for y in range(SIZE) for x in range(SIZE)]
    problems = []
    for mask in range(first_mask, first_mask + CHUNK):
        blocked = frozenset(c for i, c in enumerate(cells) if mask >> i & 1)
        for s in cells:
            if s in blocked:
                continue
            for g in cells:
                for diag in (False, True):
                    problems.append(GridProblem(SIZE, SIZE, blocked, ((s, 0.0),), frozenset({g}), diag))
    tallies = validate.run_program(program, problems)
    default = [pid for pid in worklist.CHECKS if pid not in worklist.OPTIONAL]
    result = {pid: (dict(tallies[pid].counts), tallies[pid].first_failure) for pid in default}
    with open(done_file + ".tmp", "w") as f:
        json.dump([len(problems), result], f)
    os.replace(done_file + ".tmp", done_file)
    return len(problems), result


if __name__ == "__main__":
    import os
    os.makedirs(OUT, exist_ok=True)
    name = sys.argv[1]
    procs = int(sys.argv[2]) if len(sys.argv) > 2 else 16
    tasks = [(name, m) for m in range(0, 2 ** (SIZE * SIZE), CHUNK)]
    start, total, summary = time.time(), 0, {}
    with Pool(procs) as pool:
        for done, (n, result) in enumerate(pool.imap_unordered(work, tasks), 1):
            total += n
            for pid, (counts, first) in result.items():
                agg = summary.setdefault(pid, {"pass": 0, "fail": 0, "na": 0, "first": ""})
                for k in ("pass", "fail", "na"):
                    agg[k] += counts.get(k, 0)
                if first and not agg["first"]:
                    agg["first"] = first
            if done % 32 == 0 or done == len(tasks):
                el = time.time() - start
                print(f"{done}/{len(tasks)} chunks, {total:,} problems, {el / 60:.1f} min, "
                      f"~{el / done * (len(tasks) - done) / 60:.0f} min left", flush=True)
    print(f"\n{name}: {total:,} problems in {(time.time() - start) / 60:.1f} min")
    for pid, agg in summary.items():
        flag = f"FAIL {agg['fail']:,}  first: {agg['first']}" if agg["fail"] else "holds on every problem"
        print(f"  {pid:5s} pass {agg['pass']:>11,}  n/a {agg['na']:>10,}  {flag}")
