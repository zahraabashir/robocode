# Tiny BFS: source-to-logic proof walkthrough

**New: direct-source Nagini verification.** See [DIRECT_README.md](DIRECT_README.md)
for the supported `GeneratedApproach` fixture, manual mapping/invariants, and a
runner that preserves the supplied implementation and prints every proof stage:

```sh
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B examples/planningness/tiny_bfs_formal/direct_verify.py
```

This is separate from the earlier adapted-counterpart comparison below.

This isolated example adds a formal proof stage to the four-node BFS audit.
`policy.py` contains the Python routine being proved. Start and goal are now
parameters: the proof covers **any start and goal in the fixed, open 2x2 grid**.
It does not cover arbitrary graphs, arbitrary Python, the production analyzer,
environment consistency, interventions, or causal use.

From the repository root:

```sh
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B examples/planningness/tiny_bfs_formal/verify.py --mutation
```

The command prints every source line, the invariant and assumptions, generated
source-linked logical definitions, every query, Z3's result, counterexample
values where applicable, and a concrete execution illustration. It saves the
same output in `artifacts/bfs/walkthrough.txt` and `artifacts/lifo/walkthrough.txt`.
Each obligation has a standalone `.smt2` file; replay one with `z3 PATH.smt2`.
`report.json` records source and verifier SHA256 hashes, scope, Z3 version, and
each result. `source.py` preserves the exact source used for that report.

For this original `verify.py` command, only Python's standard library and the
`z3` executable are needed; there is no Nagini or z3py dependency. This is a small custom educational frontend, not a
new production verification backend. The mapping and invariant are supplied;
this script does not claim automatic invariant or mapping discovery.

## What is being proved?

At corresponding outer-loop checkpoints, Python's `todo`, `pred`, and `dist`
agree with the reference BFS queue, parent map, and cost map. Root and goal also
agree. The routines stop together and return the same dictionary contents.
The proof establishes termination under the stated precondition.

The reference uses FIFO removal, right/left/up/down neighbor order, discovery
when enqueuing, and a goal test after removal. Thus agreement is stronger than
merely returning a path of the same length.

## 1. Preconditions and representations

Inputs are exact built-in tuples of exact integers. Both coordinates are 0 or 1.
The grid has four cells, but its start/goal pairs are not enumerated. Z3 reasons
about symbolic inputs and arbitrary loop-head states satisfying the invariant.

* Integer pairs become an SMT `Cell` datatype.
* Queues become ordered SMT sequences of cells.
* Each dictionary becomes two arrays: membership and values. This models
  membership and `KeyError` conditions separately. Parent values use `none` or
  `some(cell)`, so a missing key and a root with parent `None` stay different.
* Values outside a dictionary's domain and dictionary insertion order are not
  observed. Costs use exact mathematical integers, matching Python integers.

The proof ignores resource exhaustion and asynchronous interference. It does
not silently substitute real arithmetic for floating-point arithmetic.

## 2. The invariant

Write the Python state as P and reference state as A. The invariant is:

```text
I(P,A) = well_formed(P) AND well_formed(A) AND related(P,A)

related:
    roots and goals agree
    queues agree in order
    dictionary domains agree
    parent/cost values agree on discovered cells

well_formed:
    root and goal are in the four-cell grid
    discovered cells belong to that grid
    parent and cost dictionaries have identical domains
    root is discovered, parent[root] = None, cost[root] = 0
    queue contains at most four cells
    queued cells are discovered and valid
    queue contains no duplicates
```

This invariant includes unreachable states. A `sat` inductive counterexample
therefore need not be an actual failing input. The LIFO mutation also has a
separately executed concrete counterexample, which is printed after the proof.

## 3. Translation from actual Python

The frontend parses `policy.py` with `ast`, then translates its expressions and
statements. For example:

```text
cur = todo.pop(0)
    safety: len(todo) > 0
    cur'  = seq.nth(todo, 0)
    todo' = seq.extract(todo, 1, len(todo)-1)

if free(nxt) and nxt not in pred:
    pred[nxt] = cur
    dist[nxt] = dist[cur] + 1
    todo.append(nxt)

    add = translated_free_body(nxt) AND NOT discovered[nxt]
    parent_values' = ite(add, store(parent_values,nxt,some(cur)), parent_values)
    discovered'    = ite(add, store(discovered,nxt,true), discovered)
    costs'         = ite(add, store(costs,nxt,costs[cur]+1), costs)
    queue'         = ite(add, queue ++ [nxt], queue)
```

Every assignment gets a fresh logical name (SSA: single static assignment).
The generated log links these names to source lines. The actual `free` helper
body is translated too. The reference BFS is constructed independently of the
Python AST translator.

The literal four-neighbor `for` loop is expanded exactly. The outer `while` is
**not** unfolded four times or checked only along the displayed run. Its proof
uses one symbolic iteration and induction. The finite four-cell domain is used
to express set membership and queue well-formedness without quantifiers.

Unsupported operations, container aliases, helper closures, and incompatible
source shapes are rejected. Solver `unknown`, timeout, and errors cannot yield
`proved_within_scope`. This frontend is deliberately narrow, and its correctness
is a trust assumption, not a theorem established by these solver calls.

## 4. The obligations

| Check | Formula asks whether... | Required Z3 answer |
| --- | --- | --- |
| Preconditions nonempty | Any permitted input exists | `sat` |
| Initialization | A permitted input can violate the initial relation/well-formedness | `unsat` |
| Invariant nonempty | Any state satisfies the invariant | `sat` |
| Python operations defined | A guarded pop, dictionary lookup, or local read can be invalid | `unsat` |
| Well-formedness preserved | A symbolic step can leave the permitted state representation | `unsat` |
| State correspondence | Python/reference states can disagree after a step | `unsat` |
| Exit agreement | Only one side can terminate | `unsat` |
| Returned maps agree | Python can return different parent/cost maps | `unsat` |
| Rank nonnegative | A state satisfying the invariant can have negative rank | `unsat` |
| Rank decreases | A continuing iteration can fail to decrease the rank | `unsat` |

The nonemptiness checks guard against vacuous success from an inconsistent
precondition/invariant. Here `sat` is the desired result for those two queries.
All other queries seek a violation; their desired result is `unsat`.

Termination uses:

```text
rank = 2 * (4 - number of discovered cells) + queue length
```

A continuing iteration removes one item and discovers k new cells. Queue length
changes by k-1 and discovered count increases by k, so rank decreases by k+1.
The rank is a nonnegative integer. The helper terminates, and the inner loop has
four literal iterations, so an infinite execution is excluded under the scope.

## 5. Inspect the mutation

`--mutation` changes the actual source from `todo.pop(0)` to `todo.pop()` and
reruns the same pipeline against the same FIFO reference. It does not alter the
reference to make the mutated policy pass.

For start A=(0,0), goal D=(1,1), with B=(1,0), C=(0,1):

```text
                         original BFS       mutated LIFO
After expanding A:       queue [B,C]         queue [B,C]
Next node selected:      B                   C
Next checkpoint:         queue [C,D]         queue [B,D]
                         parent[D]=B         parent[D]=C
```

The LIFO source produces `sat` for state correspondence, exit agreement, and
return agreement. It still passes initialization, safety, and termination:
those are distinct properties, and terminating does not establish BFS behavior.

## Checks for the harness

```sh
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B -m unittest discover \
  -s examples/planningness/tiny_bfs_formal -p test_verify.py -v
```

These check the baseline obligations, LIFO, incorrect costs, swapped return
values, a changed free-cell predicate, Python parent/bool equality, and explicit
rejection of unsupported aliasing, opaque operations, helper closures, and name
shadowing. Some mutation tests constrain the symbolic state to a reachable
initial state to give Z3 a small counterexample search. They exercise the trusted
frontend but do not formally prove the frontend correct.

SMT operation references: [Z3 sequences](https://microsoft.github.io/z3guide/docs/theories/Sequences/)
and [Z3 arrays](https://microsoft.github.io/z3guide/docs/theories/Arrays/).

## Alternative frontend: Nagini, with both options retained

The new `compare.py` runner supports `--backend custom`, `--backend nagini`, and
`--backend both`. It does not change the production planningness analyzer.

```sh
# One-time setup (requires uv and network; downloads stay in this example's .runtime).
python3 examples/planningness/tiny_bfs_formal/setup_nagini.py

# Compare the baseline and a LIFO mutation against the same FIFO specification.
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B examples/planningness/tiny_bfs_formal/compare.py --backend both --mutation

# Also try incorrect costs and swapped return maps.
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B examples/planningness/tiny_bfs_formal/compare.py --backend both --all-mutations
```

Use `--verbose` to print the complete saved walkthroughs. Nagini can take about
a minute per case on this machine; a runner timeout is an inconclusive result.
`--timeout 180` is the default. The custom backend still requires `z3` on PATH.
Setup pins Nagini 1.3.1 and its Python dependencies in `requirements-nagini.txt`;
the Java download selects the latest Java 17 update. Each proof report records
the actual Python, Java, Nagini and Z3 versions, command, source hashes, and the
generated Viper hash. The repository's `.venv` is unchanged.

The two paths are:

```text
custom: policy.py -> our narrow AST-to-SMT translator -> native Z3
nagini: annotated typed counterpart -> Nagini -> Viper/Silicon -> Z3
```

Nagini replaces the **source translation and verification-condition generation**
part. It still uses Z3 underneath. The supplied specification, state mapping and
invariant remain our responsibility in this demo; neither path discovers them.
The LLM could propose those candidates later, but verification must check the
result independently.

### Why Nagini gets a counterpart

The installed Nagini release does not accept the original nested helper,
`list.pop`, or this literal tuple-iteration pattern directly. This demo uses a
small, explicit adapter, not a general Python compiler:

* Cell `(x,y)` becomes the exact integer `2*x+y`; root parent `None` becomes `-1`.
* The routine has type annotations and uses indexing plus slicing for removal.
* The four literal neighbors are expanded; the outer loop remains a loop.
* `_model_*` variables express the reference queue, discovered set, parents and
  costs using Nagini's logical sequences and sets.

The adapter supplies the annotations and reference operations. **Nagini reads
the actual generated `annotated.py` and translates it automatically.** Its
symbolic proof covers all inputs satisfying the precondition by loop induction;
it does not enumerate the 16 input pairs.

Two separate checks connect this proof subject to `policy.py`:

1. Removing the reserved proof annotations/model code must yield an AST equal
   to the independently written plain counterpart template.
2. Running the original and erased counterpart on **all 16 permitted input
   pairs** must yield matching loop-head states, exit states and returned maps
   after the representation mapping. `bridge.json` contains every trace.

The second check is intentionally exhaustive execution in this small domain.
It is not a general proof of the adapter, and does not scale to arbitrary grids
or inputs. Nagini's proof subject remains the counterpart. The manual reference,
annotations and eraser are trusted and reviewable; we do not claim Nagini has
proved that our adapter or reference specification is correct.

### What to read in the Nagini walkthrough

Under `artifacts/comparison/nagini/bfs/`:

| File / section | Who supplies it? | What it means |
| --- | --- | --- |
| `original.py` | Original demo source | Exact source whose behavior is connected through the finite bridge |
| `annotated.py` / `Requires` | Adapter template, written by us | Input constraints and termination obligation |
| `Invariant(...)` | Adapter template, written by us | Queue/map correspondence and facts needed at every loop head |
| `_model_*` updates | Adapter template, written by us | Fixed FIFO reference transitions, independent of source mutation |
| `Assert(...)` | Adapter template, written by us | Obligations for selected-node, queue, map and final-return agreement |
| `MustTerminate(...)` | Adapter template, written by us | A decreasing budget; Nagini checks that it can be discharged |
| `translated.vpr` | Nagini | Automatic translation to Viper, including checks for Python operations |
| `nagini.log` | Nagini / Silicon | Actual verification output using Z3 underneath |
| `bridge.json` | Concrete Python executions | Representation agreement on the entire permitted input domain |
| `report.json` | Runner | Scope, versions, hashes, command, bridge status and proof result |

The rank is `2 * (4 - len(pred)) + len(todo) + 1`; the `+1` supports Nagini's
positive termination obligation. The loop proof checks selection and map/queue
agreement after every neighbor update, and final map agreement before return.
The final correspondence claim is checked with a relational `Assert` inside
this instrumented routine; the public `Ensures` clauses only return permissions
to the output maps. This is an illustrative relational verification harness,
not a reusable BFS functional-contract library.

In the custom walkthrough, each Z3 `sat`/`unsat` result is printed explicitly.
Nagini's log reports `Verification successful` or specific failed obligations;
it does **not** print every underlying solver query. Its natural-language scope
and invariant descriptions come from our reporting code, not from Z3.

`verified_counterpart` means the Nagini run succeeded **and** the erasure and
finite bridge checks passed. `verification_failed` means an obligation was not
established, not necessarily that a reachable counterexample was found. A
timeout, translation failure, missing dependency, error, or adapter mismatch
never counts as acceptance or as a successful mutation rejection.

Different representations, invariants and solver versions mean this comparison
is about behavior and responsibilities, not a controlled speed benchmark.
The generated `artifacts/comparison/comparison.md` lists the observed results.

Run the fast adapter/reporting checks with:

```sh
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B -m unittest discover \
  -s examples/planningness/tiny_bfs_formal -p test_compare.py -v
```

Primary project documentation: [Nagini](https://github.com/marcoeilers/nagini)
and [Viper](https://www.pm.inf.ethz.ch/research/viper.html).
