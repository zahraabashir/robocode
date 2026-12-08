"""The agent sees exactly one ClutteredRetrieval2D scene while it develops.

With ``development_scene_seed`` set and the env server's ``restrict_to_synthesis``
call, every development reset rebuilds the same scene, any other seed or object
count is refused, and only states reached from that scene can be loaded. The
evaluation env (never restricted) still builds many scenes and can replay the
development scene for its separate score. The checks use the experiment's own
ClutteredRetrieval2D config, then the real env server and client.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import yaml
from gymnasium.spaces import Box
from relational_structs import ObjectCentricState

from robocode.approaches.agentic_approach import AgenticApproach
from robocode.approaches.base_approach import BaseApproach
from robocode.environments.variable_object_count_env import VariableObjectCountEnv
from robocode.utils.backends import DEFAULT_BACKEND_CFG
from robocode.utils.env_client import BlackboxEnv
from robocode.utils.env_server import env_server_running, serialize_space
from robocode.utils.scene_fingerprint import scene_fingerprint

_REPO = Path(__file__).resolve().parents[2]
_CONFIG = _REPO / "experiments/conf/environment/clutteredretrieval2d_generalized.yaml"
CR2D: dict[str, Any] = yaml.safe_load(_CONFIG.read_text(encoding="utf-8"))

ONE_SCENE = "only one development instance is available"
NOT_REACHED = "only states reached from the development instance"
SEED = 0  # its own unpinned count is 10
OWN_COUNT = 10


def _env(**overrides: Any) -> VariableObjectCountEnv:
    kwargs = {k: v for k, v in {**CR2D, **overrides}.items() if k != "_target_"}
    return VariableObjectCountEnv(**kwargs)


def _restricted(**overrides: Any) -> VariableObjectCountEnv:
    env = _env(development_scene_seed=SEED, **overrides)
    env.restrict_to_synthesis()
    return env


def _zero_action(space: Any) -> np.ndarray:
    shape = space.shape
    assert shape is not None
    return np.zeros(shape, dtype=np.float32)


def _edited(state: ObjectCentricState) -> ObjectCentricState:
    """The same scene with one obstruction moved: a scene the env never produced."""
    edited = state.copy()
    obstruction = next(o for o in edited.data if o.name.startswith("obstruction"))
    values = np.array(edited.data[obstruction], copy=True)
    values[0] += 0.05
    edited.data[obstruction] = values
    return edited


# ---------------------------------------------------------------------------
# The environment
# ---------------------------------------------------------------------------


def test_every_development_reset_rebuilds_the_one_scene() -> None:
    """No seed, the scene's seed, or its seed and count: always the same scene."""
    env = _restricted()
    try:
        fingerprints = set()
        for _ in range(3):
            for seed, options in (
                (None, None),
                (SEED, None),
                (SEED, {"object_count": OWN_COUNT}),
            ):
                state, info = env.reset(seed=seed, options=options)
                assert info["object_count"] == OWN_COUNT
                fingerprints.add(scene_fingerprint(state))
        assert len(fingerprints) == 1
        assert env.development_scene == (SEED, OWN_COUNT)
    finally:
        env.close()


def test_other_seeds_counts_and_edited_states_are_refused() -> None:
    """Every other way to a second scene is refused, with one fixed message."""
    env = _restricted()
    try:
        start, _ = env.reset()
        messages = set()
        for seed, options in (
            (1, None),
            (None, {"object_count": 3}),
            (SEED, {"object_count": 5}),
            (12345, {"object_count": OWN_COUNT}),
        ):
            with pytest.raises(ValueError, match=ONE_SCENE) as info:
                env.reset(seed=seed, options=options)
            messages.add(str(info.value))
        assert len(messages) == 1
        edited = _edited(start)
        with pytest.raises(ValueError, match=NOT_REACHED):
            env.set_state(edited)
        with pytest.raises(ValueError, match=NOT_REACHED):
            env.reset(options={"init_state": edited})
        # States reached from the scene stay usable: the agent may retry from them.
        env.reset()
        for _ in range(3):
            stepped, *_ = env.step(_zero_action(env.action_space))
        env.reset()
        env.set_state(stepped)
        state, _ = env.reset(options={"init_state": start})
        assert scene_fingerprint(state) == scene_fingerprint(start)
        # Only scenes built by seed are logged as scenes; all were the one scene.
        assert set(env.take_scene_fingerprints()) == {scene_fingerprint(start)}
    finally:
        env.close()


def test_a_fixed_count_overrides_the_seeds_own_count() -> None:
    """Setting (b): the seed's own count is 3, the pinned scene has 10 obstructions."""
    env = _env(development_scene_seed=1, development_scene_count=10)
    try:
        assert env._count_for_seed(1) == 3  # pylint: disable=protected-access
        env.restrict_to_synthesis()
        state, info = env.reset()
        assert info["object_count"] == 10
        assert sum(o.name.startswith("obstruction") for o in state.data) == 10
        with pytest.raises(ValueError, match=ONE_SCENE):
            env.reset(options={"object_count": 3})
    finally:
        env.close()


def test_settings_are_checked() -> None:
    """A count needs a seed and must be a design count."""
    with pytest.raises(ValueError, match="needs development_scene_seed"):
        _env(development_scene_count=10)
    with pytest.raises(ValueError, match="design counts"):
        _env(development_scene_seed=SEED, development_scene_count=15)


def test_without_the_server_call_nothing_is_pinned() -> None:
    """The evaluation env is never restricted: other seeds give other scenes."""
    env = _env(development_scene_seed=SEED)
    try:
        fingerprints = {
            scene_fingerprint(env.reset(seed=seed, options={"object_count": count})[0])
            for seed, count in ((11, 1), (12, 5), (13, 10), (14, 3))
        }
        assert len(fingerprints) == 4
        # The development-scene score replays exactly the scene the agent saw.
        pinned = _restricted()
        try:
            seen, _ = pinned.reset()
        finally:
            pinned.close()
        replay, _ = env.reset(seed=SEED, options={"object_count": OWN_COUNT})
        assert scene_fingerprint(replay) == scene_fingerprint(seen)
    finally:
        env.close()


# ---------------------------------------------------------------------------
# The real env server and client, as the agent reaches them
# ---------------------------------------------------------------------------


def test_server_and_client_show_only_one_scene(tmp_path: Path) -> None:
    """Resets, renders and render_policy rollouts all stay in the one scene."""
    config = {**CR2D, "development_scene_seed": SEED}
    twin = _env()
    sandbox_dir = tmp_path / "sandbox"
    sandbox_dir.mkdir()
    (sandbox_dir / "approach.py").write_text(
        "import numpy as np\n"
        "class GeneratedApproach:\n"
        "    def __init__(self, action_space, observation_space, primitives):\n"
        "        self._zero = np.zeros(action_space.shape, dtype=action_space.dtype)\n"
        "    def reset(self, state, info):\n"
        "        pass\n"
        "    def get_action(self, state):\n"
        "        return self._zero\n"
    )
    try:
        with env_server_running(json.dumps(config), sandbox_dir, strict=True) as (
            port,
            token,
        ):
            meta = {
                "host": "127.0.0.1",
                "port": port,
                "token": token,
                "observation_space": serialize_space(twin.observation_space),
                "action_space": serialize_space(twin.action_space),
                "max_steps": 5,
                "strict": True,
            }
            zero = _zero_action(twin.action_space)
            with BlackboxEnv(meta, sandbox_root=sandbox_dir) as client:
                starts = {scene_fingerprint(client.reset()[0]) for _ in range(3)}
                starts.add(scene_fingerprint(client.reset(seed=SEED)[0]))
                assert len(starts) == 1
                stepped: Any = client.step(zero)[0]
                for seed, count in ((1, None), (SEED, 3), (None, 5)):
                    options = None if count is None else {"object_count": count}
                    with pytest.raises(RuntimeError, match=ONE_SCENE):
                        client.reset(seed=seed, options=options)
                with pytest.raises(RuntimeError, match=ONE_SCENE):
                    client.render_state(seed=1)
                with pytest.raises(RuntimeError, match=ONE_SCENE):
                    client.render_state()  # the tool's default seed, 42
                with pytest.raises(RuntimeError, match=ONE_SCENE):
                    client.render_policy(seed=1, max_steps=2)
                with pytest.raises(RuntimeError, match=NOT_REACHED):
                    client.render_state(state=_edited(stepped))
                assert (sandbox_dir / client.render_state(seed=SEED)).exists()
                assert (sandbox_dir / client.render_state(state=stepped)).exists()
                frames = client.render_policy(seed=SEED, max_steps=2)
                assert len(frames) == 3  # the reset and two steps
            # A second test script (connection) may load a state the first reached.
            with BlackboxEnv(meta, sandbox_root=sandbox_dir) as other:
                assert (sandbox_dir / other.render_state(state=stepped)).exists()
        usage = json.loads((tmp_path / "env_server_usage.json").read_text())
        assert usage["development_scene"] == {"seed": SEED, "object_count": OWN_COUNT}
        assert len(usage["sizes"]["scenes"]) == 1
        assert usage["sizes"]["built"] == [OWN_COUNT]
        assert usage["failed"]["reset"] == 4  # three resets plus one rollout
        assert usage["failed"]["render_state"] == 3
    finally:
        twin.close()


def test_baseline_server_logs_every_scene_the_agent_saw(tmp_path: Path) -> None:
    """Without the setting nothing is refused, and the log counts distinct scenes."""
    twin = _env()
    sandbox_dir = tmp_path / "sandbox"
    sandbox_dir.mkdir()
    try:
        with env_server_running(json.dumps(CR2D), sandbox_dir, strict=True) as (
            port,
            token,
        ):
            meta = {
                "host": "127.0.0.1",
                "port": port,
                "token": token,
                "observation_space": serialize_space(twin.observation_space),
                "action_space": serialize_space(twin.action_space),
                "max_steps": 5,
                "strict": True,
            }
            with BlackboxEnv(meta, sandbox_root=sandbox_dir) as client:
                for seed in (1, 2, 2):
                    client.reset(seed=seed)
        usage = json.loads((tmp_path / "env_server_usage.json").read_text())
        # Seeds 1 and 2; not the server's own seed-0 reset at connect time.
        assert len(usage["sizes"]["scenes"]) == 2
        assert "development_scene" not in usage
        assert not usage["failed"]
    finally:
        twin.close()


# ---------------------------------------------------------------------------
# Evaluation: the held-out suite, and the development scene scored apart
# ---------------------------------------------------------------------------


class _NoopApproach(BaseApproach[Any, Any]):
    """Always returns the zero action."""

    def _get_action(self) -> Any:
        return _zero_action(self._action_space)


def _runner() -> Any:
    path = _REPO / "experiments" / "run_experiment.py"
    spec = importlib.util.spec_from_file_location("run_experiment", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_frozen_policy_is_scored_on_many_scenes_and_on_its_own() -> None:
    """The suite's scenes differ from each other and from the development scene."""
    runner = _runner()
    env = _env(development_scene_seed=SEED)
    approach = _NoopApproach(env.action_space, env.observation_space, 0, {})
    try:
        eval_seeds = runner.generate_eval_seeds(792075, 5)
        counts = env.eval_counts
        suite = {
            scene_fingerprint(env.reset(seed=s, options={"object_count": c})[0])
            for s, c in zip(eval_seeds, counts)
        }
        assert len(suite) == 5
        own = scene_fingerprint(
            env.reset(seed=SEED, options={"object_count": OWN_COUNT})[0]
        )
        assert own not in suite
        result = runner.run_development_scene_check(
            env, approach, eval_seeds, num_episodes=1, timeout=120.0
        )["development_scene"]
        assert (result["seed"], result["object_count"]) == (SEED, OWN_COUNT)
        assert result["num_episodes"] == 1
        assert result["solve_rate"] == 0.0  # standing still never solves it
        with pytest.raises(ValueError, match="also an evaluation seed"):
            runner.run_development_scene_check(
                env, approach, [SEED], num_episodes=1, timeout=120.0
            )
    finally:
        env.close()


# ---------------------------------------------------------------------------
# The setting is only accepted where it is enforced: strict black box
# ---------------------------------------------------------------------------


def _approach_args(**overrides: Any) -> dict[str, Any]:
    space = Box(-1.0, 1.0, (2,), dtype=np.float32)
    args: dict[str, Any] = {
        "action_space": space,
        "observation_space": space,
        "seed": 0,
        "primitives": {},
        "backend": DEFAULT_BACKEND_CFG,
        "container_backend": "docker",
        "blackbox": True,
        "blackbox_strict": True,
        "env_cfg": json.dumps({**CR2D, "development_scene_seed": SEED}),
        "mcp_tools": (),
        "max_steps": 1000,
        "eval_timeout": 600.0,
        "prompt_style": "neutral",
    }
    args.update(overrides)
    return args


def test_one_scene_is_accepted_in_strict_black_box() -> None:
    """Strict black box is the one mode where the server sees every instance."""
    AgenticApproach(**_approach_args())


def test_one_scene_outside_strict_black_box_is_rejected() -> None:
    """Elsewhere the agent could build the env itself, so the run must not start."""
    with pytest.raises(ValueError, match="development_scene_seed is enforced only"):
        AgenticApproach(**_approach_args(prompt_style="legacy", blackbox_strict=False))
