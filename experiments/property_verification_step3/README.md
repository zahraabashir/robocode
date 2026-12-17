# Step 3: which tools can check the catalogue's properties on every input?

Step 2 checked the properties of `docs/property-catalogue.md` on recorded runs
(strength 1). Step 3 (16–17 Dec 2026) tried to reach strength 2 (every input up to
a size bound) and strength 3 (proof) on the reference programs, on an Intel x86-64
Mac with 16 GB of memory. The files here are the exact inputs and scripts that
produced the results below. Only two hard-coded scratch paths were changed (in
`enumerate_4x4.py` and `l02_cases.py`). The folder is excluded from lint and
formatting (`run_ci_checks.sh`, `run_autoformat.sh`) so the files stay as they were
run; the tool inputs use names such as `nondet_int()` that only the tools define.

## Results

**Grid search (family W, and O).** Enumeration, which runs the step-2 checks on every
problem, was the strongest method at every size tried.

| Method | What was checked | Result |
| --- | --- | --- |
| Enumeration, all grids up to 3×3 (46,514 problems) | bfs, dfs, dijkstra, astar, greedy, one_step_lookahead: every default-run property | all pass; 75–115 s each, 4.5 s for one-step look-ahead. Controls (reactive, feasibility_turn, fixed_order) fail L0.2 on 16,440 and O1 on 18,604 |
| Enumeration, every 4×4 problem (16,777,216) | bfs: L0.1, L0.2, W1–W12 | all pass; 105 min on 12 processes. W6 not applicable (BFS keeps no costs) |
| CrossHair 0.0.118, walls as an int bitmask | BFS: path is valid | confirmed for 2×2 (27 s); not confirmed for 3×2 or 3×3 in 240 s |
| ESBMC 8.8, grid size unknown up to 2×2 | BFS: parent links, returned path | verified (about 36 s, 2.1 GB); both mutants caught |
| ESBMC, grid size unknown up to 3×3 | same | out of memory (8.3 GB Docker limit) |
| ESBMC, fixed 3×3, walls/start/goal unknown | returned path only (`exit_only`) | verified, 178 s |
| ESBMC, fixed 3×3 | each parent link checked when written, plus the path (`incremental`) | verified, 530 s, 2.9 GB; mutant caught in 200 s |
| ESBMC, fixed 4×4 | `exit_only`, `incremental` | timed out (15 min) |

**Sampling tree (family T).** The integer RRT (`esbmc/make_rrt.py`): a 12×12 lattice,
one circular obstacle, a step of at most 3 in x and 3 in y, an exact 5-point edge
check, K samples. Asserted: T2, T3, T4, T6, T8 when a node is added; T9 on the
returned path. T1, T5 and T10 hold by construction of the file; L0.2 and T7 are not
asserted (T7 does not hold under box steering).

| Setting | Correct RRT | Mutants (no edge check, long step, random parent) |
| --- | --- | --- |
| Map unknown (circle, start, goal), K = 2 to 8 | timed out at 15 min, default solver; K = 2 also timed out with `--ir --z3` | all caught at K = 2 and K = 4 (27 s to 7 min) |
| Fixed map: circle (6,6) r=2, start (2,6), goal (9,7); only the samples unknown, K = 2 | verified: 118 s (default solver), 19 s (`--ir --z3`) | all caught in 18–31 s, each on its own property (T4, T6, T8) |
| Fixed circle, start and goal unknown, K = 2 | verified, 831 s | not run |
| Brute force of the fixed map, K = 2 (`esbmc/enumerate_rrt.py`, 28,561 sample pairs) | 0 failures, 200 runs reach the goal | 970 and 6,802 failures (random parent not run) |

With too small a loop bound (`--unwind 3`), ESBMC reports an unwinding-assertion
failure, so "verified" covers all K iterations.

**Proof (strength 3).** Nagini 1.3.1 rejects `collections.deque` ("Translation failed:
Encountered Any type"); the same loop over a list translates (`nagini/`). Proofs would
need rewritten code and hand-written loop invariants; not attempted.

**Catalogue changes found here.** L0.2 is not applicable when the start is already a
goal (BFS failed L0.2 on all 4,500 such grids up to 3×3; `l02_cases.py`), and, for
sampling trees, when every tried step was blocked (625 of 28,561 sample pairs on the
fixed map).

## Files

- `enumerate.py W H PROGRAM...`: every grid up to W×H, default-run checks (Appendix A
  left out). `enumerate_4x4.py PROGRAM WORKERS`: every 4×4 problem across processes;
  finished chunks are saved under `outputs/property_verification_step3/`, so a rerun
  resumes. `l02_cases.py`: the BFS L0.2 failures up to 3×3, by kind.
- `esbmc/`: `run.sh` (runs one file inside the container; prints time, peak memory and
  verdict); generators `make_int_bfs.py` (`bfs_int_*`), `make_rrt.py` (`rrt_k*`),
  `make_rrt_fixed.py` (`rrt_k2_fixed*`, `rrt_k2_circle*`); fixed-size BFS files
  `fix_*` (`exit_only`: the returned path only; `w2_only`, `w4_only`: one invariant at
  every loop step; `incremental`: each parent link checked when written); `probes/` (Python features ESBMC must read, each verified) and `neg/`
  (the same with a false assertion, each failing); `enumerate_rrt.py` and
  `sanity_rrt.py` (brute-force and random runs of the RRT files in CPython).
- `crosshair/`: BFS targets for CrossHair (frozenset walls, then bitmask walls).
- `nagini/`: the deque and list smoke tests.
- `logs/`: the raw output of the runs above. In `esbmc_bfs_unknown_size.txt` the times
  read 0.0 s because `bc` was missing in the container; the 2×2 times above come from
  the rerun. The K = 2 timeout in `esbmc_rrt_unknown_map.txt` partly overlapped heavy
  swapping, but the K = 2 rerun with `--ir --z3` also timed out.

## Running

Enumeration uses the project environment, from the repo root:

```sh
.venv/bin/python experiments/property_verification_step3/enumerate.py 3 3 bfs dfs
.venv/bin/python experiments/property_verification_step3/enumerate_4x4.py bfs 12
```

ESBMC 8.8's macOS build and Homebrew bottles are arm64-only, so on an Intel Mac use
the Linux build (`https://github.com/esbmc/esbmc/releases/download/v8.8/esbmc-linux.zip`)
inside Docker. With the zip unpacked to `$ESBMC` (the folder holding `bin/esbmc`):

```sh
cd experiments/property_verification_step3/esbmc
docker run --rm -v $ESBMC:/esbmc:ro -v $PWD:/work -w /work python:3.12-slim \
  ./run.sh rrt_k2_fixed.py --unwind 6 --ir --z3
```

Loop bounds used: `--unwind 10` for probes; cells + 2 for the BFS files (6 for 2×2,
11 for 3×3, 18 for 4×4); for the RRT, 6 for K ≤ 4, then K + 2. Each run had a 15-minute
limit (in `run.sh`). Do not run ESBMC and the multi-process enumeration at the same
time on a 16 GB machine: together they exhaust memory and swap.

CrossHair: `pip install crosshair-tool==0.0.118`, then from `crosshair/`, for example
`crosshair check bfs_mask.run --report_all --per_condition_timeout 240`.
