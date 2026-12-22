"""Paired Check 1 / Check 2 controls, including the six-position line world."""

import json
import random
import unittest
from dataclasses import dataclass, replace

import numpy as np

from robocode.planning_explanations.search.grid_engine import GridSearch, GridSpec
from robocode.planning_explanations.search.policy_discovery import (
    discover_policy,
    validate_policy,
)
from robocode.planning_explanations.search.policy_domains import DiscWorld
from robocode.planning_explanations.search.policy_grounding import (
    ActionModel,
    PhysicalState,
    Trajectory,
    check_environment,
    grounding_summary,
)
from robocode.planning_explanations.search.policy_grounding_adapters import (
    AffineGrid,
    EpisodeGrounding,
)
from robocode.planning_explanations.search.policy_runner import (
    CallRecord,
    PolicyProgram,
    SearchEdit,
    Session,
    run_episode,
)
from robocode.planning_explanations.search.policy_task_execution import (
    ControllerOutput,
    PostSearchOutput,
    controller_output,
    independent_grid,
    paired_rollout,
)
from robocode.planning_explanations.search.policy_verify import (
    GridExplanation,
    GridMapping,
    check_edit,
    compare_run,
    execute_edit,
)

# The 73e997f FIFO fixture expressed as a one-row grid so the current Check 1
# recorder can run it. Its three singleton frontiers and returned action are
# identical to the integer-node example. The extra cost table records unit edges.
FIFO = """
class GeneratedApproach:
    def get_action(self, state):
        root = (state["position"] // 2, 0)
        goal = (2, 0)
        def in_world(c):
            return c[1] == 0 and 0 <= c[0] < 6
        def in_pairs(c):
            return in_world(c) and c[0] < 3
        todo, parent, costs = [root], {root: None}, {root: 0.0}
        found = None
        while todo:
            x = todo.pop(0)
            if x[0] >= goal[0]:
                found = x
                break
            for dx in (-1, 1):
                y = (x[0] + dx, 0)
                if in_pairs(y) and y not in parent:
                    parent[y] = x
                    costs[y] = costs[x] + 1
                    todo.append(y)
        if found is None:
            return (0, 0)
        while parent[found] is not None and parent[found] != root:
            found = parent[found]
        return (found[0] - root[0], 0)
"""

# Asymmetric costs expose both moves to the existing proposer on development.
CLOSED_LOOP_FIFO = (
    FIFO.replace(
        "    def get_action",
        "    def __init__(self, *args): pass\n"
        "    def reset(self, state, info): self.unchanged = [(4.0, 0.0)]\n    def get_action",
    )
    .replace("for dx in (-1, 1)", "for dx in (1, -1)")
    .replace("costs[x] + 1", "costs[x] + (1 if dx > 0 else 2)")
)

MOVES = ((-1, 0), (1, 0))

# This policy flips a coin between reachable docks. The environment's goal is
# position 4, so changing the chosen dock is observable in the native verdict.
DOCKS = """
import random

class GeneratedApproach:
    def __init__(self, *args):
        self.itinerary = []

    def reset(self, state, info):
        origin = (state["position"], 0)
        def legal(c): return c[1] == 0 and 0 <= c[0] <= 4
        box = {"work": [origin], "previous": {origin: None}, "length": {origin: 0.0}}
        previous, length = box["previous"], box["length"]
        while box["work"]:
            x = box["work"].pop(0)
            for dx in (1, -1):
                y = (x[0] + dx, 0)
                if legal(y) and y not in previous:
                    previous[y] = x
                    length[y] = length[x] + 1
                    box["work"].append(y)
        options = [c for c in ((2, 0), (4, 0)) if c in length]
        if not options:
            return
        dock = random.choice(options)
        leg = []
        cursor = dock
        while cursor is not None:
            leg.append(cursor)
            cursor = previous[cursor]
        self.itinerary = list(reversed(leg))
        self.itinerary.append((dock[0] + 0.1, 0.0))

    def get_action(self, state):
        return (int(bool(self.itinerary) and state["position"] < int(self.itinerary[-1][0])), 0)
"""


def physical(position):
    """The actual task labels positions 4 and 5 as goals."""
    return PhysicalState((position, 0), position >= 4)


def line_step(position, action):
    """Execute a primitive action in the physical six-position world."""
    end = position + action
    if action not in (-1, 0, 1) or not 0 <= end < 6:
        raise ValueError("Invalid line-world move")
    return end


def line_trials():
    """Enumerate and execute every legal unit translation."""
    return [
        Trajectory([physical(s), physical(line_step(s, a))], [(a,)])
        for s in range(6)
        for a in (-1, 1)
        if 0 <= s + a < 6
    ]


def line_execution(first_action=1):
    """Run the same four-step episode twice, substituting only the first output."""
    policy_class = PolicyProgram(FIFO).policy_class(False)
    outcomes = {}
    for arm in ("ordinary", "candidate"):
        policy, position = policy_class(), 0
        for step in range(1, 5):
            act, _ = policy.get_action({"position": position})
            if arm == "candidate" and step == 1:
                act = first_action
            position = line_step(position, act)
            if physical(position).goal:
                break
        outcomes[arm] = {"solved": physical(position).goal, "steps": step}
    return outcomes


def line_grounding(block, paths, root=(0, 0), goal=(2, 0), free=None, first_action=1):
    """Interpret one line-search candidate against shared physical trajectories."""
    free = free or (lambda cell: cell[1] == 0 and 0 <= cell[0] < 6 // block)
    model = ActionModel(
        root,
        lambda point: (point[0] // block, 0),
        lambda node: node[0] >= goal[0],
        MOVES,
        lambda action, src, dst: free(src)
        and free(dst)
        and (src[0] + action[0], src[1]) == dst,
    )
    return check_environment(model, physical(0), paths, line_execution(first_action))


def summarized(results, previous=None):
    """Report one candidate across one or more invocations and phases."""
    runs = [
        {
            "site": "loop",
            "explanations": {"h": {"status": "supported", "environment": result}},
        }
        for result in results
    ]
    return grounding_summary([{"runs": runs}], "loop", ["h"], previous)["candidates"]


class SixPositions(DiscWorld):
    """A closed-loop domain with a task predicate and a named Check 2 adapter."""

    name = "six_positions"

    def reset(self, case):
        return self.reset_witness(case, 0)

    def reset_witness(self, _case, start):
        """Allow only the six physical positions as probe starts."""
        if start not in range(6):
            raise ValueError("Invalid line-world start")
        self.state = {"position": start}
        return self.state.copy(), {}

    def step(self, action):
        self.state["position"] = line_step(self.state["position"], action[0])
        return self.state.copy(), self.task_goal(self.state), False

    @staticmethod
    def robot_xy(state):
        return state["position"], 0

    @staticmethod
    def grounding_observation(state):
        """Expose the full symbolic observation."""
        return dict(state)

    @staticmethod
    def task_goal(state):
        return state["position"] >= 4

    @staticmethod
    def propose_grounding(_explanations, _runs):
        """Freeze the domain interpretation on development."""
        return {"kind": "domain", "name": "pairs-v1"}

    @staticmethod
    def grounding_model(rule, _explanation, engine):
        """Bind both recovered actions and the actual candidate goal."""
        assert rule["name"] == "pairs-v1"
        labels = {(1, 0): "right", (-1, 0): "left"}
        moves = {labels[offset]: offset for offset in engine.spec.offsets}

        def permits(action, src, dst):
            di, dj = moves[action]
            return dst == (src[0] + di, src[1] + dj) and engine.allows_move(src, di, dj)

        return ActionModel(
            engine.root,
            lambda state: (state["position"] // 2, 0),
            (lambda node: node == engine.goal) if engine.spec.needs_goal else None,
            tuple(moves),
            permits,
        )

    @staticmethod
    def grounding_output(_rule, explanation, run, _state):
        path = independent_grid(explanation, run).path()
        return (
            ControllerOutput(None, (path[1][0] - path[0][0], 0))
            if path and len(path) > 1
            else None
        )

    @staticmethod
    def max_steps(_case):
        return 4

    @staticmethod
    def witness_proposals(_case, interpretations):
        if not any(rule["name"] == "pairs-v1" for rule, _ in interpretations.values()):
            return
        yield 99, [(-1, 0)]  # The environment rejects this start.
        yield 3, [(-1, 0)] * 3


class GroundingTest(unittest.TestCase):
    """The same recorded computations under two environment interpretations."""

    def test_named_selector_can_consume_an_ordered_list_instead_of_a_grid(self):
        """One replay interface also accepts ranked alternatives from a named model."""
        source = """
import numpy as np
class GeneratedApproach:
    def __init__(self, *args): pass
    def reset(self, state, info): self.route = []
    def pick(self):
        offers = []
        for dock in (2, 4):
            offers.append(dock)
        x = offers[np.random.randint(len(offers))]
        self.route = [(0, 0), (1, 0), (x, 0)]
    def get_action(self, state):
        if not self.route:
            self.pick()
            del self.route[:2]
        return (int(state["position"] < self.route[-1][0]), 0)
"""

        @dataclass(frozen=True)
        class Offers:
            """The ordered options a named model predicts."""

            docks: tuple

            def install(self, values):
                """Replace the policy's live list of available docks."""
                same = tuple(values["offers"]) == self.docks
                values["offers"][:] = self.docks
                return same

            def endpoint(self, route):
                """Verify the full route emitted before tracking consumes its prefix."""
                if len(route) == 3 and route[-1][0] in self.docks:
                    return route[-1]
                return None

        class DockDomain(SixPositions):
            """Use an ordered list as the output representation."""

            @staticmethod
            def grounding_output(_rule, explanation, _run, _state):
                return PostSearchOutput("route", Offers(explanation))

        program, domain = PolicyProgram(source), DockDomain()
        site = next(
            s for s, v in program.sites.items() if v["source"] == "for dock in (2, 4):"
        )
        state = {"position": 0}
        part = {"grounding": {"rule": {"kind": "domain", "name": "offered-docks"}}}
        saved = np.random.get_state()
        for seed, original in ((0, 2), (1, 4)):
            case = (0, seed)
            call = run_episode(program, domain, case).calls[1]
            run = next(r for r in call.runs if r.site == site)
            self.assertEqual(call.plans_after["route"], ((float(original), 0.0),))
            for docks, expected in (((2, 4), original), ((2,), 2)):
                output = controller_output(
                    domain, part, call, run, state, None, (docks, None), False, None
                )
                replay = paired_rollout(
                    program,
                    domain,
                    case,
                    (1, site, 0),
                    output,
                    call.plans_after["route"],
                    state,
                    [],
                    lambda end: physical(end["position"]),
                )
                self.assertEqual(
                    replay["selection"]["candidate_endpoint"], (expected, 0)
                )
                self.assertEqual(replay["candidate"]["solved"], expected == 4)
                self.assertEqual(len(replay["replacement"]), 3)
        np.testing.assert_equal(np.random.get_state(), saved)

    def test_policy_reselects_a_dock_from_the_regenerated_tree(self):
        """The same seed yields a different chosen spot when a dock is unreachable."""
        domain, program = SixPositions(), PolicyProgram(DOCKS)
        site = next(
            s
            for s, info in program.sites.items()
            if info["source"] == 'while box["work"]:'
        )
        mapping = GridMapping(
            site,
            "origin",
            'box["work"]',
            'box["previous"]',
            'box["length"]',
            model="legal",
        )
        spec = GridSpec(
            goal_timing="none", selection="fifo", layout="states", relaxation="first"
        )
        explanation = GridExplanation(spec, mapping)
        chart = AffineGrid((0, 0), ((1, 0), (0, 1)))
        part = {"grounding": {"rule": {"kind": "affine-grid"}}}
        streams = random.getstate(), np.random.get_state()
        state = {"position": 0}

        def replay(case, candidate, original):
            return paired_rollout(
                program,
                domain,
                case,
                (0, site, 0),
                candidate,
                original,
                state,
                [],
                lambda end: physical(end["position"]),
            )

        for seed, dock in ((0, 4), (1, 2)):
            case = (0, seed)
            trace = run_episode(program, domain, case)
            call = trace.calls[0]
            run = next(r for r in call.runs if r.site == site)
            grid = independent_grid(explanation, run)
            output = controller_output(
                domain,
                part,
                call,
                run,
                state,
                None,
                (explanation, grid),
                seed == 0,
                chart,
            )
            self.assertIsNotNone(output)
            observed = call.plans_after["itinerary"]
            self.assertEqual(observed[-1], (dock + 0.1, 0))

            same = replay(case, output, observed)
            self.assertEqual(same["selection"]["candidate_endpoint"], (dock, 0))
            self.assertTrue(same["selection"]["same_ordered_search_result"])
            self.assertTrue(same["selection"]["same_waypoint"])
            self.assertEqual(same["candidate"]["solved"], dock == 4)
            self.assertEqual(same["substitutions"], 1)
            if seed == 0:
                # Independently search a shorter line. The seed, policy, and physical
                # task stay fixed. Its selector can now choose only the nearer dock.
                smaller = GridSearch(
                    spec, grid.root, None, lambda c: c[1] == 0 and 0 <= c[0] <= 2
                )
                while smaller.phase != "done":
                    smaller.step()
                changed = replace(
                    output.result,
                    parents=tuple(smaller.observed_parents().items()),
                    costs=tuple(smaller.costs.items()),
                )
                other = replay(case, replace(output, result=changed), observed)
                self.assertFalse(other["selection"]["same_ordered_search_result"])
                self.assertFalse(other["selection"]["same_waypoint"])
                self.assertEqual(other["selection"]["ordinary_waypoint"], (4.1, 0))
                self.assertEqual(other["selection"]["candidate_waypoint"], (2.1, 0))
                self.assertEqual(other["candidate"]["observation"], (2, 0))
                self.assertFalse(other["candidate"]["solved"])
                with self.assertRaisesRegex(ValueError, "did not reproduce"):
                    replay(case, output, ((2.1, 0),))
                empty = replace(
                    changed, costs=(((0, 0), 0.0),), parents=(((0, 0), None),)
                )
                with self.assertRaisesRegex(ValueError, "did not produce a route"):
                    replay(case, replace(output, result=empty), observed)

        self.assertEqual(part["grounding"]["post_search_outputs"], ["itinerary"])
        self.assertEqual(random.getstate(), streams[0])
        np.testing.assert_equal(np.random.get_state(), streams[1])

    def test_fifo_equal_executed_outputs_keep_both_candidates(self):
        """One execution, the same three clear edits, two physical interpretations."""
        program = PolicyProgram(FIFO)
        policy = program.policy_class(True)()
        state = {"position": 0}
        session = Session(capture=True)
        action = program.call(policy, "get_action", (state,), session)
        self.assertEqual(action, (1, 0))
        self.assertEqual(program.policy_class(False)().get_action(state), action)
        call = CallRecord(1, "get_action", session.runs, {}, {}, action)
        run = next(
            r for r in call.runs if program.sites[r.site]["source"] == "while todo:"
        )
        self.assertEqual(run.visits, 3)
        # Both candidates receive exactly the same edited Python executions.
        edits = []
        for visit in range(run.visits):
            edit = SearchEdit(run.site, run.ordinal, visit, "clear", "todo")
            execution = execute_edit(
                program, call, (policy, state, ()), edit, DiscWorld()
            )
            output = program.call(
                policy, "get_action", (state,), Session(capture=True, edit=edit)
            )
            self.assertEqual(output, (0, 0))
            edits.append((edit, execution))
        paths = line_trials()
        records = {}
        for block, model in ((2, "in_pairs"), (1, "in_world")):
            h = GridExplanation(
                GridSpec(
                    selection="fifo",
                    layout="states",
                    relaxation="first",
                    neighborhood=0,
                    moves=((-1, 0, 1.0), (1, 0, 1.0)),
                ),
                GridMapping(run.site, "root", "todo", "parent", "costs", "goal", model),
            )
            result, tree = compare_run(h, run)
            self.assertEqual(result["status"], "supported")
            self.assertEqual(result["features"]["M"], 1)
            for edit, execution in edits:
                evidence = check_edit(h, execution, edit, tree.result())
                self.assertTrue(evidence["passed"], evidence)
                self.assertTrue(evidence["observed_action_changed"])
                self.assertTrue(evidence["predicted_result_changed"])
            result["environment"] = line_grounding(
                block,
                paths,
                tree.root,
                tree.goal,
                tree.free,
                first_action=independent_grid(h, run).path()[1][0] - tree.root[0],
            )
            records[block] = result
        summary = grounding_summary(
            [{"runs": [{"site": run.site, "explanations": records}]}], run.site, records
        )
        self.assertEqual(
            (summary["check1_supported"], summary["combined_supported"]), (2, 2)
        )
        self.assertEqual(summary["candidates"][1]["combined"], "supported")
        grouped = records[2]["environment"]
        self.assertEqual(grouped["status"], "supported")
        self.assertEqual(grouped["attributed_policy_work"], 0)
        self.assertTrue(grouped["task_execution"]["candidate"]["solved"])
        for w in grouped["witnesses"]:
            pos = w["states"][0]["observation"][0]
            for (action,), end in zip(w["controls"], w["states"][1:], strict=True):
                pos = line_step(pos, action)
                self.assertEqual(pos, end["observation"][0])
        self.assertEqual(
            {
                w["action"]: [s["observation"][0] for s in w["states"]]
                for w in grouped["witnesses"]
            },
            {(-1, 0): [2, 1], (1, 0): [1, 2]},
        )
        # The identity interpretation calls position 2 a goal; the simulator first
        # succeeds at 4. Both executions still solve with the returned first move.
        self.assertFalse(physical(2).goal)
        self.assertEqual(
            records[1]["environment"]["task_execution"]["candidate"]["steps"], 4
        )

    def test_missing_evidence_and_root_counterexample(self):
        """A wrong root refutes a candidate. Incomplete probes leave it open."""
        paths = line_trials()
        self.assertEqual(line_grounding(2, paths, (1, 0))["reason"], "root_mismatch")
        right_only = [p for p in paths if p.controls == [(1,)]]
        missing = line_grounding(2, right_only)
        self.assertEqual(
            (missing["status"], missing["reason"], missing["missing_actions"]),
            ("unresolved", "witness_budget", [(-1, 0)]),
        )
        blocked = line_grounding(2, paths, free=lambda cell: cell[0] == 0)
        self.assertEqual(blocked["missing_actions"], list(MOVES))
        self.assertFalse(blocked["witnesses"])

    def test_witnesses_pool_across_runs_and_frozen_phases(self):
        """Separate witnesses may jointly establish the frozen candidate."""
        # Only non-goal states occur. Each direction is witnessed in a different run.
        left = line_grounding(2, [Trajectory([physical(2), physical(1)], [(-1,)])])
        right = line_grounding(2, [Trajectory([physical(1), physical(2)], [(1,)])])
        self.assertTrue(left["task_execution"]["candidate"]["solved"])
        self.assertEqual(left["status"], right["status"])
        self.assertEqual(left["status"], "unresolved")
        self.assertEqual(summarized([left, right])["h"]["combined"], "supported")
        frozen = json.loads(json.dumps(summarized([left])))
        combined = summarized([right], frozen)["h"]
        self.assertEqual(
            (combined["check2"], combined["combined"]), ("unresolved", "supported")
        )
        self.assertFalse(combined["coverage"]["missing_actions"])
        self.assertEqual(len(combined["coverage"]["certificates"]), 2)
        self.assertEqual(frozen["h"]["coverage"]["missing_actions"], [[1, 0]])
        # A phase with no invocation supplies no local verdict or new evidence.
        absent = summarized([], summarized([left, right]))["h"]
        self.assertEqual(
            (absent["check2"], absent["combined"]), ("not_executed", "supported")
        )

    def test_development_counterexample_survives_held_out_agreement(self):
        """A later agreement cannot erase a recorded disagreement."""
        right = line_grounding(2, line_trials())
        for wrong in (
            line_grounding(2, line_trials(), first_action=0),
            line_grounding(2, [], root=(1, 0)),
        ):
            result = summarized([right], summarized([wrong]))["h"]
            self.assertEqual(
                (result["check1"], result["check2"], result["combined"]),
                ("supported", "supported", "rejected"),
            )

    def test_named_action_with_only_a_multistep_detour_from_another_start(self):
        """A symbolic action can require a detour from a state away from the root."""

        # These are symbolic states. No adjacent pair realizes "deliver".
        def state(label):
            return PhysicalState({"place": label}, False)

        model = ActionModel(
            "home",
            lambda obs: obs["place"],
            lambda node: node == "goal",
            ["deliver"],
            lambda a, src, dst: (a, src, dst) == ("deliver", "store", "customer"),
        )
        transitions = {
            ("store", "turn"): "junction",
            ("junction", "advance"): "customer",
        }
        controls = ["turn", "advance"]
        states = [state("store")]
        for control in controls:
            states.append(state(transitions[states[-1].observation["place"], control]))
        path = Trajectory(states, controls, "route")
        result = check_environment(model, state("home"), [path])
        self.assertEqual(result["reason"], "missing_plan_execution")
        self.assertEqual(len(result["witnesses"]), 1)
        witness = result["witnesses"][0]
        self.assertEqual(witness["abstract_endpoints"], ["store", "customer"])
        self.assertEqual(witness["controls"], ["turn", "advance"])
        # Endpoints from different rollouts cannot be spliced into a witness.
        split = [Trajectory(path.states[:2], ["turn"]), Trajectory(path.states[2:], [])]
        self.assertEqual(
            check_environment(model, state("home"), split)["status"], "unresolved"
        )

    def test_grid_move_table_and_corner_rule_define_actions(self):
        """A blocked corner and a two-cell action both keep their Check 1 meanings."""
        domain = DiscWorld()
        state = {"robot": (0, 0), "goal": (3, 3), "obstacles": []}
        collected = EpisodeGrounding(domain)
        # Three successive primitive moves in a miniature lattice simulator.
        controls = [(1, 0), (1, 0), (-1, 1)]
        nodes = [(0, 0)]
        for dx, dy in controls:
            x, y = nodes[-1]
            nodes.append((x + dx, y + dy))
        collected.paths = [
            Trajectory([PhysicalState(n, False) for n in nodes], controls)
        ]
        moves = ((1, 1, 1.0), (2, 0, 2.0))
        engines = {
            rule: (
                None,
                GridSearch(
                    GridSpec(model="own", neighborhood=0, moves=moves, corners=rule),
                    (0, 0),
                    (3, 3),
                    lambda c: c != (0, 1),
                ),
            )
            for rule in ("cut", "no_cut")
        }
        chart = {"kind": "affine-grid", "origin": (0, 0), "axes": ((1, 0), (0, 1))}
        collected.capture_input(state)
        # A later policy or simulator mutation cannot change the measured input.
        state["robot"] = (3, 3)
        results = collected.check(chart, engines)
        self.assertEqual(results["cut"]["missing_actions"], [])
        self.assertEqual(results["cut"]["reason"], "missing_plan_execution")
        self.assertEqual(results["no_cut"]["missing_actions"], [(1, 1)])
        (jump,) = [w for w in results["no_cut"]["witnesses"] if w["action"] == (2, 0)]
        self.assertEqual(jump["controls"], controls[:2])

    def test_an_empty_path_cannot_witness_a_self_loop(self):
        """One real control can witness a self-loop, zero controls cannot."""
        state = physical(0)
        model = ActionModel(
            "home",
            lambda _: "home",
            lambda _: False,
            ["wait"],
            lambda _, src, dst: src == dst,
        )
        for controls, verdict in (([], "unresolved"), (["idle"], "supported")):
            path = Trajectory([state] * (len(controls) + 1), controls)
            self.assertEqual(
                check_environment(model, state, [path], line_execution())["status"],
                verdict,
            )

    def test_closed_loop_custom_domain_and_nonroot_witness_with_zero_effort(self):
        """Run discovery, replay, and held-out accounting with a domain adapter."""
        program, domain = PolicyProgram(CLOSED_LOOP_FIFO), SixPositions()
        cases = (((0, 0),), ((0, 100),))
        bank = discover_policy(program, domain, *cases)
        plain = discover_policy(program, domain, *cases, groundings={})
        self.assertEqual(
            bank.audit["development"][0]["accounting"],
            plain.audit["development"][0]["accounting"],
        )
        validation = validate_policy(program, domain, bank)
        ordinary = validate_policy(program, domain, plain)
        self.assertEqual(
            validation["episodes"][0]["accounting"],
            ordinary["episodes"][0]["accounting"],
        )
        site = next(s for s, p in bank.parts.items() if p["status"] == "search")
        self.assertGreater(
            validation["grounding_validation"][site]["combined_supported"], 0
        )
        run = next(r for r in validation["episodes"][0]["runs"] if r["site"] == site)
        evidence = next(iter(run["explanations"].values()))["environment"]
        self.assertEqual(evidence["root"]["physical"]["observation"], {"position": 0})
        left = next(w for w in evidence["witnesses"] if w["action"] == "left")
        self.assertEqual(left["trajectory"], "probe 1")
        self.assertGreater(left["states"][0]["observation"]["position"], 0)
        trials = validation["episodes"][0]["environment_trials"]
        self.assertIn("Invalid line-world start", trials["probe_errors"][0])
        self.assertEqual(trials["attributed_policy_work"], 0)

    def test_goal_requires_actual_delivery_and_new_protocol_evidence(self):
        class UndeliveredPlan(SixPositions):
            @staticmethod
            def grounding_output(_rule, _explanation, _run, _state):
                # This cache exists, but the planning call never writes it.
                return ControllerOutput("unchanged", ((4.0, 0.0),))

        program, domain = PolicyProgram(CLOSED_LOOP_FIFO), UndeliveredPlan()
        bank = discover_policy(program, domain, ((0, 0),), ((0, 100),))
        validation = validate_policy(program, domain, bank)
        self.assertTrue(validation["episodes"][0]["solved"])
        site = next(s for s, p in bank.parts.items() if p["status"] == "search")
        result = validation["grounding_validation"][site]["example"]
        self.assertEqual(
            (result["status"], result["reason"]),
            ("unresolved", "plan_execution_unavailable"),
        )
        self.assertIn("observed 0", result["task_execution"]["error"])
        bank.parts[site]["grounding"]["protocol"] = "weak-action-witnesses-v2"
        with self.assertRaisesRegex(ValueError, "earlier Check 2 goal criterion"):
            validate_policy(program, domain, bank)

    def test_regenerated_waypoints_can_fail_a_successful_policy(self):
        """The candidate's chart supplies the actual waypoints used in the replay."""

        class WaypointWorld(SixPositions):
            grounding_observation = staticmethod(SixPositions.robot_xy)

            @staticmethod
            def witness_proposals(_case, _interpretations):
                yield 3, [(-1, 0)] * 3

        source = (
            FIFO[: FIFO.index("        while parent[found]")]
            .replace(
                "    def get_action(self, state):",
                "    def __init__(self, *args): pass\n"
                "    def reset(self, state, info): self.route = []; self.planned = False\n"
                "    def search(self, state):\n"
                "        def point(cell): return 2.0 * cell[0], float(cell[1])",
            )
            .replace("for dx in (-1, 1)", "for dx in (1, -1)")
            .replace("costs[x] + 1", "costs[x] + (1 if dx > 0 else 2)")
            + """
        route = []
        while parent[found] is not None:
            route.append(point(found))
            found = parent[found]
        return route[::-1]

    def get_action(self, state):
        if not self.planned:
            self.route = self.search(state)
            self.planned = True
        while self.route and self.route[0][0] == state["position"]:
            self.route.pop(0)
        return (int(bool(self.route)), 0)
"""
        )
        program, domain = PolicyProgram(source), WaypointWorld()
        site = next(k for k, v in program.sites.items() if v["source"] == "while todo:")
        # The built-in 4/8-direction candidates have unwitnessed vertical moves
        # in this one-dimensional world, even when both goal runs succeed.
        for scale, verdict, end in ((2, "unresolved", 4), (1, "rejected", 2)):
            rule = {
                "kind": "affine-grid",
                "origin": [0, 0],
                "axes": [[scale, 0], [0, 1]],
            }
            bank = discover_policy(
                program, domain, ((0, 0),), ((0, 100),), groundings={site: rule}
            )
            validation = validate_policy(program, domain, bank)
            summary = validation["grounding_validation"][site]
            self.assertTrue(summary["candidates"])
            self.assertEqual(
                {e["combined"] for e in summary["candidates"].values()}, {verdict}
            )
            record = summary["example"]
            outcome = record["task_execution"]
            self.assertTrue(outcome["ordinary"]["solved"])
            self.assertEqual(outcome["candidate"]["solved"], scale == 2)
            self.assertEqual(outcome["candidate"]["observation"][0], end)
            self.assertEqual(outcome["replacement"][-1][0], end)
            self.assertEqual(outcome["substitutions"], 1)
            self.assertEqual(
                record["reason"], "witness_budget" if scale == 2 else "task_not_solved"
            )

    def test_paired_goal_requires_two_positive_native_outcomes(self):
        model = ActionModel((0, 0), lambda s: s, None, [], lambda *args: False)
        for ordinary in (False, True):
            for candidate in (False, True):
                pair = {
                    "ordinary": {"solved": ordinary},
                    "candidate": {"solved": candidate},
                }
                expected = "supported" if ordinary and candidate else "rejected"
                self.assertEqual(
                    check_environment(model, physical(0), [], pair)["status"], expected
                )
        one_arm = {"ordinary": {"solved": True}}
        self.assertEqual(
            check_environment(model, physical(0), [], one_arm)["reason"],
            "missing_plan_execution",
        )

    def test_missing_native_goal_never_receives_support(self):
        """An absent environment predicate withholds physical support."""
        domain = DiscWorld()
        state, _ = domain.reset((0, 0))
        collected = EpisodeGrounding(domain)

        def missing_goal(_state):
            raise NotImplementedError("native goal unavailable")

        domain.task_goal = missing_goal
        collected.observe(state, None)
        tree = GridSearch(GridSpec(model="open"), (0, 0), (1, 0))
        rule = {"kind": "affine-grid", "origin": (0, 0), "axes": ((1, 0), (0, 1))}
        result = collected.check(rule, {"h": (None, tree)})["h"]
        self.assertEqual(result["reason"], "missing_environment_observation")
        self.assertEqual(summarized([result])["h"]["combined"], "unresolved")
