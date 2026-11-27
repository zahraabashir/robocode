# Planningness scorer status

Reviewed 27 November 2026 against the current working tree, including uncommitted RRT changes. “The abstract tree plan” here means the method described in [abstract-tree-analyzer.md](abstract-tree-analyzer.md), especially its formal model and method-comparison table.

**Verdict: substantially aligned with the program-consistency workflow, but not an exact or complete implementation of the method.** It establishes that supported pieces of a policy behave like search, measures their effort, and separately tests whether search results affect actions. It does not yet establish that the abstract search represents valid trajectories in the actual environment.

Cross-call attribution and RRT support extend the original best-first-search formulation. Explanation proposals come from enumeration and numerical fitting; the method's agent proposer is not implemented.

**How it currently works**

1. **Record policy execution.** Run `GeneratedApproach.reset()` and `get_action()`, recording every `while`, outermost `for`, self-recursive function, and recognized library search call. Imported sibling Python modules are included. A simulated clock makes deadline-driven code reproducible; plain, counting, and analyzed executions must produce identical actions. [Recorder](../src/robocode/planning_explanations/search/policy_runner.py)
2. **Fit explanations on development episodes.** Infer variable bindings and search ingredients from recorded values. Supported families are 2-D grid searches (A*, Dijkstra, FIFO/LIFO variants) and RRT/RRT-Connect over 2–16-dimensional points. Replay the abstract engine against each recorded checkpoint. [Discovery](../src/robocode/planning_explanations/search/policy_discovery.py)
3. **Intervene, select, and freeze.** Grid probes drop/clear frontier entries, raise costs, or induce detours. RRT probes move a tree node. Reject explanations that fail the checks; select the survivor with greatest development mean effort per run. Freeze explanations and plan-readout rules before held-out execution. Default limits include 6,000 candidates and eight probed runs per part per episode. [Grid checks](../src/robocode/planning_explanations/search/policy_verify.py), [RRT checks](../src/robocode/planning_explanations/search/policy_rrt_plans.py)
4. **Validate and test use.** Repeat matching and sampled probes on held-out episodes without refitting. For cached plans, compare four policy copies: ordinary, search-edited, changed-plan-only, and search-edited with the original plan restored. A witness requires the plan to carry the action change; replays last at most 32 action calls on the ordinary observations. [Causal checks](../src/robocode/planning_explanations/search/policy_causality.py)

**What the score means**

There is no completed universal scalar named `planningness`: that report field remains `None`. The useful outputs are planning rate, effort per searching decision, depth, causal-use evidence, and task success. [Report definitions](../src/robocode/planning_explanations/search/policy_report.py)

For a grid run, `M = max(distinct expanded cells − 1, 0)`. For RRT, `M = nodes added during the loop`, excluding pre-existing nodes. A searching decision is a policy call containing a supported run with `M > 0`; reset counts as a call. Per episode:

- `planning_rate = searching decisions / all calls`
- `prev_planning_score = sum(M) / all calls`
- `followed_plan_share` reports witnessed plan following, with a separate maximum including unresolved cases.

**Effort is not gated on proven plan use.** A policy that searches and discards its result can have positive `prev_planning_score`. Immediate action sensitivity also receives attributed effort without the full cached-plan mediation test. Detected unknown searches withhold totals and expose explained-only lower bounds. Rates and scores average episodes equally; per-decision statistics pool decisions. Grid cells and RRT nodes are different units, even though accounting can sum them. [Accounting](../src/robocode/planning_explanations/search/policy_discovery.py)

**Where alignment stops**

| Requirement | Current status |
| --- | --- |
| Development proposals, frozen explanations, held-out checks and interventions | Implemented, with bounded candidate and probe budgets. |
| Abstract execution predicts the next state independently | Mostly true for grids; legacy tagged-heap tie handling reads the next snapshot. RRT conditions on observed targets, growth/blocking outcomes, and partial-step endpoints. |
| Predict the policy’s output | Full grid-path readouts predict the edited plan. Smoothed grid and RRT readouts only constrain it to the edited tree path, then use the observed plan in mediation tests. |
| Environment consistency | Missing: root/state correspondence, executable trajectory witnesses for abstract edges, and goal correspondence. Task success and obstacle-shift probes do not supply these checks. |
| Explicit reactive explanation | Missing. “No search” uses bounded worklist heuristics; recursive DFS without backtracking and some hidden deterministic worklists can still receive false zeros. |
| Method’s single planningness score | Adapted into separate effort and use metrics; explanations are selected per part, and RRT uses a different effort unit. |

The implementation evidence is in [grid replay](../src/robocode/planning_explanations/search/policy_verify.py), [RRT replay](../src/robocode/planning_explanations/search/policy_rrt.py), [readouts](../src/robocode/planning_explanations/search/policy_causality.py), and [worklist detection](../src/robocode/planning_explanations/search/policy_worklist.py).

**What remains, in priority order**

1. **Complete the validity contract:** implement environment consistency and remove tie peeking. Explicitly distinguish fully predictive explanations from RRT’s conditional replay and partial plan readouts.
2. **Broaden causal coverage:** support plans with four or more coordinates, choices between candidate plans, and effects beyond cached planar movement. The current plan reader accepts only 2-D points and 3-D poses; unsupported plans can therefore show zero followed-plan share despite real planning.
3. **Broaden search coverage:** handle opaque tree objects, hidden deterministic worklists, recursive search, library internals, changing RRT parameters, and connect phases with different step rules. Add domain adapters beyond the existing planar environment assumptions.
4. **Strengthen evaluation:** replace the three default held-out episodes with the proposed independent, stratified suite; the existing design document records author exposure to one current seed. Increase probe coverage and report uncertainty. Keep grid and RRT effort separate when comparing policies.
5. **Synchronize documentation:** `policy_report.RULES` and the `sampling()` docstring still claim RRT edits/readouts are absent. They are implemented. The main design document also retains outdated scope statements and assumptions.

Validation: `.venv/bin/python -m pytest tests/planning_explanations -q` — **162 passed**.
