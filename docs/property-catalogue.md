# Property catalogue for search in agent-written policies (draft)

Status: **draft, 17 Dec 2026.** Validated on recorded runs (step 2; see "How the catalogue is validated"). Decided on 15 Dec: which strength to report, the must-have criterion, and how AS0 checks the heuristic. Decided on 16 Dec: one-step look-ahead counts as search (family O); the catalogue has two layers, and which variant a search is and whether its plan is the cheapest are optional checks (Appendix A); the default run is defined below. Decided on 17 Dec: a sampling tree whose every tried step was blocked is not applicable for L0.2; how a property's verdicts on single runs combine into the code's verdict; a decision without a plan counts as not planned. The open questions at the end are still unresolved.

## Purpose

The catalogue lists the properties a search inside an agent-written policy should satisfy. It states them about an abstract search, using the words below, never about a particular program's variables. Checking a real policy then takes three steps: locate its search, map its variables to these words, and check each property. The result reports two numbers per policy:

- **coverage**: how much of the policy's searching we could map to a family below;
- **satisfaction**: how many of that family's properties hold, reported separately for must-have and nice-to-have properties.

The optional checks in Appendix A (which variant; plan quality) are not part of the default run and count toward neither number.

## Scope

W and T cover every search found in the 20 CR2D policies of Pareto round 1, including the five loops the analyzer could not read: four A\* loops and one bidirectional RRT-Connect. O covers one-step look-ahead, which counts as search (decided 16 Dec 2026). Other environments may need more families. Anything outside them gets Layer 0 only and is reported as uncovered.

- **O: one-step choice**: scores the predicted states of the current options and takes the best (look-ahead depth 1);
- **W: worklist search** over discrete nodes (BFS, DFS, Dijkstra/uniform cost, A\*, greedy best-first);
- **T: sampling trees** over continuous points (RRT, RRT-Connect).

Out of scope for now: RRT\* (rewiring), PRM (roadmaps), trajectory optimisation, MCTS, and search inside library calls (networkx, scipy, skimage).

## Assumptions

- **A1. Plan use is tested, not proved.** Whether a search's result causes the policy's action is a property of pairs of runs. We do not prove it. We test it empirically: we edit the search result, replay the policy on recorded episodes, and observe whether the action changes (the analyzer's intervention replay). The formal checks cover only single-run properties.
- **A2. The mapping is given.** Each property is checked under a mapping from the policy's variables to the vocabulary. The mapping can come from a human, an LLM or the analyzer, and is not itself proved correct. A wrong mapping can make properties pass or fail spuriously. Ivan's "semantic alignment" and our "environment checks" refer to this gap.
- **A3. The policy's own world model is taken as given.** Successors, step costs, the obstacle test and the collision checks are the policy's own functions. Properties say the search respects *them*, not that they match the real environment.
- **A4. Numbers.** Real policies use floats. When checking on recorded runs, equalities hold within a tolerance ε (default 10⁻⁹, relative or absolute, as in the analyzer). When checking for all inputs, costs and points are abstracted to integers or rationals, following Ivan's advice. Properties that depend on exact float behaviour are flagged.
- **A5. Budgets.** Real loops stop on iteration caps and deadlines. Every liveness property is therefore conditional on the budget not running out, and the budget is part of the state.
- **A6. Raw versus smoothed plans.** W and T properties concern the raw search result. Shortcutting and smoothing after the search have their own properties (S).

## Three strengths of checking

Each property can be checked at one of three strengths. The catalogue says what is checked; the strength says how strongly.

1. **On recorded runs**: evaluate the property at every checkpoint of observed executions. This is testing-level evidence.
2. **For all inputs within bounds** (e.g. grids up to 6×6, at most k iterations): model checking.
3. **For all inputs**: a deductive proof with loop invariants (as in the tiny BFS Nagini example).

**Decision:** for each property and policy, report the strongest strength reached.

## Kinds of property

- **I (invariant):** holds at every loop checkpoint, before each loop test.
- **St (step):** relates two consecutive checkpoints, such as what was popped and what was pushed.
- **E (exit):** holds when the search returns.

## Must-have versus nice-to-have

**Decision (criterion):**

- **must-have**: the property is needed to justify the claim "this code is a search that builds a valid plan from the start in the policy's own model" (for one-step choice, the plan is the chosen next state);
- **nice-to-have**: the property adds a guarantee or detail beyond a valid plan (completeness, consistent cost bookkeeping, progress, how a tree steps and picks parents).

A policy that fails a must-have property is reported as "search-like, with violations", never as "not a search". The one exception is L0.2: a decision that compares no predicted states does not look ahead, so it is not a search.

**Decision (16 Dec 2026): variant and plan quality are optional.** Which variant a search is (its ordering rule: BFS, DFS, Dijkstra, A\*, greedy) and whether its plan is the cheapest (optimality, with the steps of that argument) are in Appendix A. They run only on request and count toward neither number. Reasons:

- the variant describes the planner but changes neither whether it plans nor how much;
- planning does not require an optimal plan: a search that returns a legal but costlier path plans just as much;
- plan quality is already measured by held-out reward, in the real environment, whereas optimality holds only in the policy's own model (A3);
- optimality is the hardest kind of property to verify, since it is a claim about every possible path.

## Default run

When the tool checks a policy, it does the following by default:

1. **Locate** each search in the policy.
2. **Map** it to a family's vocabulary. The family is the search's *type*: O (one-step choice), W (worklist search) or T (sampling tree). Code that fits no family is reported as uncovered. The mapping comes first because L0.2 is checked in the family's words.
3. **Layer 0: is it planning?** Check L0.1 and L0.2 on every recorded run, and test L0.3 empirically (A1). The code passes L0.2 when it passes on at least one recorded run and fails on none; runs where L0.2 is not applicable are left out. If it passes on none, there is no evidence of planning; if it fails on any, the code is not a search. Either way the check stops here.
4. **Layer 1: is it a valid search of its type?** Check all of the family's properties, must-have and nice-to-have, and the post-processing properties (S) if the policy shortcuts or smooths its path. A failed must-have gives "planning, with violations": an invalid plan, or a wrong mapping (A2). A failed nice-to-have is only reported.
5. **Measure** depth and effort for scoring. A decision where L0.2 is not applicable, or where no plan was produced, counts as not planned (depth 0) when measuring how much the policy plans: no plan shaped that action. Being left out of step 3 only means the code is not blamed for a run with no choice.

**Optional, on request:** Appendix A (A1 which variant, A2 plan quality). Validating the catalogue itself (step 2) always runs every property, optional ones included.

---

## Vocabulary

### Worklist search (W)

| Word | Meaning | Notes for real code |
| --- | --- | --- |
| `S` | set of start nodes, each with an initial cost `g0(s)` | Real A\* loops start from several "connector" cells with non-zero costs |
| `Goal(v)` | goal test, a predicate | Often a set of goal cells (`goals`, `endmap`) or a geometric test |
| `Succ(v)` | legal moves from `v` with step costs `c(v,w) > 0` | The policy's own move list, bounds check, obstacle test and corner rule (A3) |
| `F` | frontier: a multiset of entries `(priority, …, v)` | May hold several entries for the same node |
| `R` | reached nodes, the domain of the parent map | Usually the keys of `parent`, `came_from` or `costs` |
| `π(v)` | parent of `v`; `π(s) = ⊥` for `s ∈ S` | |
| `g(v)` | best known cost of `v` | May be stored in the entry and not in a table |
| `X` | expanded nodes: popped, not skipped as stale | Often not stored; a *ghost* variable added for checking |
| `live(e)` | entry `e = (p, …, v)` is not stale: its stored cost equals `g(v)` | Real loops skip stale entries (`if cost > dist[p]: continue`) |
| `B` | budget: iteration cap and/or deadline | |
| `result` | a path `[v0 … vk]`, or `None`, with a reason | |

### Sampling tree (T)

| Word | Meaning |
| --- | --- |
| `Tᵢ = (Nᵢ, πᵢ)` | tree `i` (one, or two for Connect): its nodes in insertion order and parent indices |
| `rootᵢ` | the root of tree `i`; for Connect, a start tree and a goal tree |
| `x_rand` | the target drawn in a pass (random, or a goal bias) |
| `d_W` | the distance used to pick the nearest node, with per-dimension weights and wrapped angles |
| `η` | the step limit (a box, a radius, or grouped) |
| `Free(q)`, `EdgeFree(a, b)` | the policy's own point and edge collision checks (A3) |
| `Bounds` | the sampling region |
| `B`, `result` | as for W |

---

## Layer 0: any search (universal)

| ID | Kind | Property | Must? | Source |
| --- | --- | --- | --- | --- |
| L0.1 | E | **Termination.** The loop exits after finitely many iterations: on budget, on an empty frontier, or on reaching the goal. | must | standard (total correctness) |
| L0.2 | E | **Look-ahead.** The decision depends on *comparing* at least two predicted future states by a measure of progress or cost: a heuristic, a cost, a reward, or whether the state is a goal. Checking whether one predicted state is free or collision-free does not count, and neither does trying moves in a fixed order until one is free. | must | our definition of planning (16 Dec 2026) |
| L0.3 | 2-run | **Plan use.** Editing the search result changes the action. *Tested empirically (A1); not part of the formal checks.* | must | analyzer interventions |

**How L0.2 is checked in each family.**

- **O:** O1 and O3 below: at least two predicted next states were scored, and the best one was chosen.
- **W:** a node besides the roots was selected from the frontier (compared by the frontier's order and goal-tested), or a path to a non-root goal was returned. A search that only generated the roots' neighbours and stopped (a stuck search) compared nothing and fails.
- **T:** a node besides the roots was added (each new node is goal-tested against the goal region). If none was added, every step the loop tried must have been blocked (third exception below); a clear step that was thrown away fails L0.2.

L0.2 is not applicable when there is nothing to decide:

- the current state has fewer than two legal moves, so there is no choice to make;
- the start is already a goal, so the search can stop without looking ahead (e.g. BFS takes the start from the queue, sees it is a goal and returns it). A search that looks further anyway still passes. Added on 16 Dec after exhaustive checking of all grids up to 3×3 found it: the correct BFS failed L0.2 on all 4,500 such grids, a case the random grids of step 2 never produced.
- (T only) every step the loop tried from the roots was blocked, so the tree never grew: the start is boxed in, or every sample so far led into an obstacle. This is the sampling-tree form of "fewer than two legal moves". A step counts as tried when the loop ran an iteration; it is judged as the step from the nearest root towards that iteration's target, by the policy's own checks (A3). A loop that ran no iteration at all still fails. Added on 17 Dec after a bounded check of the integer RRT with 2 samples found it: on a fixed map, the correct RRT added no node for 625 of the 28,561 sample pairs because both steps hit the obstacle. With 1,500 iterations in step 2 it never happened.

**Depth and effort are scored, not checked.** L0.2 says whether a decision looks ahead. How far it looks (depth: 1 for one-step choice, the parent-chain length for W and T) and how much it compares (predicted states compared) are measurements for the scoring step. One-step look-ahead therefore counts as search with a low score. This differs from the old analyzer, whose effort M = expanded nodes − 1 gives one-step look-ahead zero.

| Example | Predicts future states? | Compares them by progress or cost? | Search? |
| --- | --- | --- | --- |
| Move in the direction of the goal | no | — | no |
| Move towards the goal; turn while the next cell is blocked | yes, one at a time | no, a feasibility check only | no |
| Try moves in a fixed order; take the first free one | yes, several | no, a fixed order plus feasibility | no |
| Score every legal next cell by distance to the goal; take the best | yes | yes | yes, depth 1 |
| BFS, A\*, RRT | yes | yes | yes, depth > 1 |

## Layer 1, family O: one-step choice

The policy predicts the next state of each candidate action with its own model (A3), scores the predicted states with a measure of progress or cost, and takes the best. It usually has no loop (e.g. `min(neighbors(here), key=score)`), so the mapping names the scoring function instead of a frontier.

| Word | Meaning |
| --- | --- |
| `x` | the current state |
| `Succ(x)` | the legal next states, in the policy's own model |
| `score` | the policy's measure of progress or cost; lower is better unless the mapping says otherwise |
| `chosen` | the next state the decision leads to |

| ID | Kind | Property | Must? |
| --- | --- | --- | --- |
| O1 | E | **Compares.** At least two predicted next states in `Succ(x)` were scored. | must |
| O2 | E | **Legal candidates.** Every scored state other than `x` is in `Succ(x)`. | must |
| O3 | E | **Best chosen.** `chosen` is a scored candidate with the best score (ties allowed). | must |

## Layer 1, family W: worklist search

Adapted from the six invariants shared by DFS, BFS, Dijkstra and A\* in the Lean 4 development (Behnke et al. 2026), the Why3 BFS `closure` invariant, and the Why3/Isabelle Dijkstra invariants. They are changed to allow several start nodes, goal sets, duplicate entries and budgets.

| ID | Kind | Property | Must? | Source |
| --- | --- | --- | --- | --- |
| W1 | I | **Roots.** Every `s ∈ S` is reached with `g(s) ≤ g0(s)`. A start has no parent (`π(s) = ⊥`) unless its cost improved (`g(s) < g0(s)`): with several starts, a cheaper path from one start correctly re-parents another. | must | Lean inv. 1, adapted |
| W2 | I | **Frontier ⊆ reached.** The node of every entry in `F` is in `R`. | must | Lean inv. 2 |
| W3 | I | **Parents reached.** For `v ∈ R \ S`: `π(v) ∈ R`. | must | Lean inv. 3 |
| W4 | I | **Legal edges.** For `v ∈ R \ S`: `v` is a legal move from `π(v)`, i.e. `v ∈ Succ(π(v))`. | must | Lean inv. 4 |
| W5 | I | **Tree.** Following `π` from any `v ∈ R` reaches some `s ∈ S` within `|R|` steps (no cycles). | must | Lean inv. 5 |
| W6 | I | **Costs consistent.** For `v ∈ R \ S`: `g(v) ≥ g(π(v)) + c(π(v), v)`, with equality when the parent is set. The π-path to `v` therefore costs at most `g(v)`. | nice | Why3/Isabelle Dijkstra |
| W7 | I | **Closure.** Every expanded node has all its legal successors reached (`v ∈ X ⇒ Succ(v) ⊆ R`), and every reached node not yet expanded has a live entry in `F`. | must | Lean inv. 6, Why3 BFS `closure` |
| W8 | St | **Expand from frontier.** The node expanded in a step was the node of a live entry removed from `F` in that step. | must | — |
| W9 | E | **Sound result.** If `result` is a path, it starts in `S`, ends in a node with `Goal`, every consecutive pair is a legal move, and it equals the π-chain of its last node, reversed. | must | all sources (soundness) |
| W10 | E | **Honest failure.** If `result = None`, either `F` holds no live entry or the budget `B` ran out, and the reason is distinguishable. | must | — |
| W11 | E | **Completeness.** If `result = None` because `F` emptied, then no goal is reachable from `S` under `Succ`. Follows from W7 + W10. | nice | Why3 BFS, Isabelle BFS, Lean |
| W12 | St | **Progress.** Each step expands a node, discards a stale entry, or exits. No node is expanded twice unless its cost improved. Costs equal within ε count as equal (A4), so a second expansion caused by float noise is not a violation. | nice | Dijkstra variant (`|V \ X|`) |

## Layer 1, family T: sampling trees

**No formal precedent was found**, so these properties are our own. They are derived from the standard algorithm and from what the analyzer's RRT reader predicts.

| ID | Kind | Property | Must? |
| --- | --- | --- | --- |
| T1 | I | **Roots.** Tree 0 is rooted at the start. For Connect, tree 1 is rooted at a goal. | must |
| T2 | I | **Tree.** Every non-root node has exactly one parent, inserted earlier (a lower index). Hence no cycles. | must |
| T3 | I | **Valid nodes.** Every node is in `Bounds` and `Free`. | must |
| T4 | I | **Valid edges.** Every edge `(π(n), n)` passed `EdgeFree`. | must |
| T5 | I | **Grow only.** Nodes are never removed or moved. *Fails for RRT\*, which is out of scope.* | must |
| T6 | St | **Step bound.** `d(π(n), n) ≤ η` for every node added in the loop. | nice |
| T7 | St | **Steering.** A new node lies on the segment from its parent towards `x_rand` (whole step, or cut short by collision). | nice |
| T8 | St | **Nearest parent.** The parent is a node nearest to `x_rand` under `d_W` at that moment. | nice |
| T9 | E | **Sound result.** A returned path is the π-chain from a root to a final node within the goal tolerance. For Connect: the two chains joined at nodes within the meeting tolerance, with the joining edge checked. | must |
| T10 | E | **Honest failure.** `result = None` only when the budget ran out. | must |

RRT-Connect adds:

| ID | Kind | Property | Must? |
| --- | --- | --- | --- |
| C1 | St | **Connect phase.** After the active tree grows, the other tree extends towards the new node until it is blocked or reaches it, or until the inner cap. | nice |
| C2 | E | **Meeting.** The search stops successfully exactly when the trees meet. | nice |

**What is deliberately missing.** Completeness for RRT is only *probabilistic*: the chance of finding a path tends to 1 as samples grow. It is out of scope for formal checking. The only liveness property for T is L0.1 under budget.

## Post-processing (S): shortcutting and smoothing

| ID | Kind | Property | Must? |
| --- | --- | --- | --- |
| S1 | E | The output path starts at the start (or the current pose) and ends at the raw path's end. | must |
| S2 | E | Every consecutive pair of the output passed `EdgeFree` (or the grid line test). | must |
| S3 | E | The output's waypoints are a subsequence of the raw path's (plain shortcutting). | nice |

---

## How the catalogue is validated (step 2)

Each property must hold on correct reference programs and fail on at least one deliberately broken one. The table lists which mutant should break which property:

| Reference program | Mutant | Should fail |
| --- | --- | --- |
| BFS (tiny BFS, extended to larger grids) | LIFO instead of FIFO | BFS1, BFS2, BFS3 (all App. A); passes DFS1 |
| | wrong goal | W9 |
| | wrong return | W9 |
| | no visited check | W12, L0.1 on cyclic grids |
| | parent set to the wrong node | W4 or W5 |
| A\* (multi-start, goal set, stale skip) | no stale skip | W12; AS1 (App. A) may still hold |
| | inflated `h` (ω = 2) | AS0 admissibility, AS4 (App. A) |
| | city-block `h` with diagonal moves | AS0 admissibility (App. A) |
| | priority `h` only | AS1 (App. A); passes GBF1 |
| | diagonal through a blocked corner | W4 |
| | returns `None` when the frontier still has entries | W10 |
| Dijkstra | goal tested when generated | UCS3 (App. A) |
| RRT / RRT-Connect | no collision check on the edge | T4 |
| | step longer than η | T6 |
| | path assembled from the wrong tree | T9 |
| | grows from a random node, not the nearest | T8 |
| One-step choice (scores every legal next cell, takes the best) | takes the worst-scored candidate | O3 |
| | scores cells through walls | O2 |
| Non-search controls: move towards the goal; turn while blocked; fixed-order fallback | — (correct, but not search) | L0.2, on every input with a choice |

A catalogue is accepted when every reference passes, every mutant fails its listed properties, and no property fails on a correct reference.

Since the 16 Dec decisions, the five mutants caught only by Appendix A properties count as valid searches, not as bugs: two of a different variant (LIFO is a DFS, priority `h` only is a greedy search) and three with lower plan quality (inflated `h`, city-block `h`, goal tested when generated). They are kept because they show that the optional checks work.

**Status (16 Dec 2026).** Implemented in `src/robocode/property_verification/` and run with `python -m robocode.property_verification.validate` (60 random grids, 25 random 2-D maps; strength 1). Every mutant fails the properties listed above, and each reference satisfies its own variant's properties. The first run found three wordings that were wrong, all now corrected: W1 (several starts), AS4 (was conditional on admissibility, so it could not fail for weighted A\*) and W12 (float noise). Some mutants are caught on only a few inputs (goal tested at generation: 3 of 58 grids; missing edge check: 5 of 25 maps), which is the limit of checking on recorded runs and an argument for bounded checking (strength 2). Redrawing the inputs with 20 other seeds, the goal-at-generation mutant went undetected in 6 of 20 suites of 60 grids, and the A\* without a stale skip (W12) in 8 of 20; with suites of 6 maps instead of 25, the missing edge check went undetected in 1 of 10. Family O and the new L0.2 were added and validated the same day: the one-step look-ahead passes every O property, both O mutants are caught, and the three non-search controls fail L0.2 on all 56 grids where the start has a choice.

## Open questions

Resolved on 15 Dec: the must-have criterion, AS0 (consistency first, admissibility only as a fallback), and reporting the strongest strength. Resolved on 16 Dec: one-step look-ahead counts as search; variant and plan quality are optional (Appendix A); the default run.

1. **Ghost state.** `X` and `live` often have no variable in the policy. Checking at strength 2 or 3 needs ghost variables added to a copy of the code. Is that acceptable for the tools chosen in Route B?
2. **Goal tests by geometry** (e.g. `norm(q - goal) < .085 and edge(q, end)`) make `Goal` a predicate over floats. This needs A4's abstraction before bounded checking.
3. **Several searches per policy** (e.g. one per sub-task, or a grid search with an RRT fallback): properties attach per located search, under the condition that it runs. Coverage counts them separately.
4. **Weighting the progress bar.** Report the must-have and nice-to-have counts separately (suggested), or as one weighted score?
5. **L0.2 for uncovered code.** L0.2 is checked in a family's words. For code that fits no family, someone (a human or an LLM) must point at the predicted states and at the comparison directly, and no family check backs that mapping up.
6. **Limited-horizon search.** A policy that looks d > 1 steps ahead and takes the first move towards the best state found (real-time or receding-horizon search, beam search) fits neither family. It has a frontier like W but returns a partial plan that reaches no goal, so W9 fails; O covers depth 1 only. If such code appears, either generalise O to depth d (today's O is d = 1), or give W a second exit: "horizon reached: return the first move towards the best frontier node". None of the CR2D searches needs this. The VTG policies that build their own simulator may be O-like (simulate each candidate action, keep the best); not yet checked.

## References

Collected by a literature search on 15 Dec 2026. Items marked † were seen only in search results or recalled, not read; verify them before citing.

- Behnke, Kilian, Gattinger. *A\* with hmax Definitely Finds Optimal Plans.* ICAPS 2026 HSDIP workshop. https://icaps26.icaps-conference.org/files/workshops/hsdip/ICAPS_HSDIP_2026_paper_11.pdf; code https://github.com/galvusdamor/lean4-search-algorithms
- Why3 examples: `vstte12_bfs.mlw`, `dfs.mlw`, `dijkstra.mlw` (read via https://sources.debian.org/src/why3/1.8.2-3/examples/).
- Isabelle AFP: Refine_Monadic `Breadth_First_Search` (https://isa-afp.org/browser_info/current/AFP/Refine_Monadic/Breadth_First_Search.html); Nordhoff & Lammich, *Dijkstra's Shortest Path Algorithm* (https://isa-afp.org/entries/Dijkstra_Shortest_Path.html); `Prim_Dijkstra_Simple/Dijkstra_Abstract`†(authors).
- Mohan, Wang, Hobor. Verified C Dijkstra in Coq/VST. CAV 2021 (finding on integer overflow).
- Why3 A\*: TU Delft BSc thesis, 2025. https://repository.tudelft.nl/record/uuid:bf6a52ff-d2d6-48fd-b34a-1a1b5c466614
- LeanPlan, arXiv 2610.08246 (2026)†.
- Kleinbort et al. *Probabilistic completeness of RRT for geometric and kinodynamic planning.* https://arxiv.org/abs/1809.07051

---

## Appendix A: optional checks (variant and plan quality)

These checks are not part of the default run. They run on request and count toward neither coverage nor satisfaction (decided 16 Dec 2026; reasons under "Must-have versus nice-to-have"). They describe a search further: which ordering rule it follows, and whether its plan is the cheapest. Examples: "worklist search, behaves as A\*"; "A\* with an inflated heuristic, trading optimality for speed". They can also help explain reward differences in the speed–reward study. All of them concern family W; families O and T have no optional checks yet.

### A1. Which variant (ordering rule)

A search is tested against every variant, and the variants it satisfies identify it. Failing all of them still leaves a valid Layer 1 search ("worklist search, unknown ordering").

| ID | Variant | Kind | Property | Source |
| --- | --- | --- | --- | --- |
| BFS1 | BFS | St | The expanded node is the oldest live entry (FIFO). | — |
| BFS2 | BFS | I | The depths of the frontier's nodes are non-decreasing in queue order and take at most two consecutive values `d, d+1`. | Why3/Isabelle BFS layering |
| DFS1 | DFS | St | The expanded node is the newest live entry (LIFO). | — |
| UCS1 | Dijkstra | St | The expanded entry has the minimum `g` among live entries. | Why3 Dijkstra (extract-min) |
| AS1 | A\* | St | The expanded entry has the minimum `f = g + h` among live entries. | Lean A\* (fringe sorted by f) |
| GBF1 | Greedy | St | The expanded entry has the minimum `h` among live entries. | — |

### A2. Plan quality

These properties say that the returned plan is the cheapest one, together with the steps of that argument (exact costs at expansion, a well-behaved heuristic). Each belongs to a variant from A1.

| ID | Variant | Kind | Property | Source |
| --- | --- | --- | --- | --- |
| BFS3 | BFS | E | With unit costs, the returned path has the fewest moves. | Why3/Isabelle BFS |
| UCS2 | Dijkstra | I | Every expanded node has exact cost: `g(v) = δ(S, v)` (assumes `c ≥ 0`). | Isabelle `Dijkstra_Invar`, Why3 |
| UCS3 | Dijkstra | E | The returned path has minimum cost among paths to any goal. | Why3, Isabelle, Coq/VST |
| AS0 | A\* | pre | **Heuristic quality, checked in two stages.** (a) **Consistency**: `h(v) ≤ c(v, w) + h(w)` on every legal move, and `h = 0` on goals. It is checked edge by edge, so it is cheap at any strength, and it implies admissibility. (b) Only if (a) fails: **admissibility**, `h(v) ≤` the cheapest cost from `v` to any goal. This needs true distances, so it is checked at strength 1 or 2 only, on small grids. Outcomes: consistent; inconsistent but admissible (optimal, may re-expand); not admissible (may return a costlier path). | Lean A\*, Why3 A\* thesis |
| AS2 | A\* | St | If `h` is consistent, the `f` values of successive expansions never decrease. | standard |
| AS3 | A\* | I | If `h` is consistent, every expanded node has exact cost. | Why3 A\* thesis |
| AS4 | A\* | E | The returned path has minimum cost. Same test as UCS3; when it fails, AS0 tells whether the heuristic (inadmissible) or the loop is to blame. | Lean `astar_is_optimal` |

Notes:

- **AS0 is a property of the policy's heuristic, not its loop.** Real policies use Euclidean distance in world coordinates on 8-connected grids, which is admissible only if the scale matches the step costs. Agents sometimes inflate it on purpose (weighted A\*, ω > 1). A violation then means "A\* without the optimality guarantee", not a bug.
- **Optimality (UCS3, AS4) fails in otherwise working code when the goal is tested at generation** (when it is pushed, not when it is popped), a common speed shortcut. Example: edges S→G cost 10, S→A cost 1, A→G cost 1. Expanding S pushes G, the test fires, and the search returns S→G (cost 10) instead of S→A→G (cost 2). BFS3 is unaffected under unit costs. Policies that return their best path so far when the budget runs out also fail them. Such code still plans; it trades plan quality for speed, which is one more reason these properties are not scored.
