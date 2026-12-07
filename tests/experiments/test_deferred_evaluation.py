"""Development artifacts survive transfer and score through the ordinary runner."""

# pylint: disable=redefined-outer-name

import importlib.util
import json
import os
import random
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from gymnasium.spaces import Box
from omegaconf import OmegaConf

from robocode.approaches.agentic_approach import AgenticApproach
from robocode.environments.variable_count import VariableCountEnv
from robocode.utils.development_checkpoint import AGENTIC_TARGET, load_checkpoint
from robocode.utils.sandbox_types import GenerationMetrics, SandboxResult

_SPEC = importlib.util.spec_from_file_location(
    "deferred_runner",
    Path(__file__).resolve().parents[2] / "experiments/run_experiment.py",
)
assert _SPEC is not None and _SPEC.loader is not None
runner = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(runner)

POLICY = """
from pathlib import Path
import numpy as np
from helper import offset

if Path("loaded.txt").exists():
    raise RuntimeError("evaluation reused mutable policy files")
Path("loaded.txt").write_text("loaded")

class GeneratedApproach:
    def __init__(self, action_space, observation_space, primitives):
        self.action = np.random.choice([0.2, 0.5]) + offset()
    def reset(self, state, info):
        pass
    def get_action(self, state):
        Path("action.txt").write_text("acted")
        return np.array([self.action])
"""


class CountEnv(VariableCountEnv):
    """A deterministic episode whose target and horizon vary with count."""

    def __init__(self):
        self.action_space = Box(0.0, 1.0, shape=(1,))
        self.observation_space = Box(0.0, 10.0, shape=(1,))
        self.resets = []
        self.closed = False
        self.position = 0.0
        self.count = 1

    @property
    def design_counts(self):
        return [1]

    @property
    def eval_counts(self):
        return [1, 2]

    @property
    def current_count(self):
        return self.count

    def max_steps_for_count(self, count):
        return count * 10

    def reset(self, *, seed=None, options=None):
        super().reset(seed=seed)
        self.position = 0.0
        self.count = options["object_count"]
        self.resets.append((seed, self.count))
        return self.get_state(), {"object_count": self.count}

    def step(self, action):
        self.position += float(action[0])
        return self.get_state(), -1.0, self.position >= self.count, False, {}

    def get_state(self):
        return np.array([self.position])

    def set_state(self, state):
        self.position = float(state[0])

    def close(self):
        self.closed = True


def config(directory, mode="all"):
    """Minimal configuration with explicit development and evaluation settings."""
    return OmegaConf.create(
        {
            "mode": mode,
            "environment": {"_target_": "test.CountEnv"},
            "approach": {
                "_target_": AGENTIC_TARGET,
                "backend": {"backend": "codex", "model": "gpt-6-astra"},
                "output_dir": str(directory),
                "load_dir": None,
                "container_backend": "docker",
                "blackbox": False,
            },
            "primitives": [],
            "mcp_tools": [],
            "max_steps": 10,
            "eval_timeout": 600,
            "num_eval_tasks": 4,
            "eval_seed": 792075,
            "replicate_seed": 42,
            "render_videos": False,
            "record_approach_history": False,
            "determinism_check_num_episodes": 2,
            "experiment_id": "test__12345678",
        }
    )


@pytest.fixture
def lifecycle(monkeypatch):
    """Replace paid synthesis and observe the real runner's lifecycle."""
    envs, developments = [], []
    instantiate = runner.hydra.utils.instantiate

    def create(cfg, **kwargs):
        if cfg.get("_target_") == "test.CountEnv":
            env = CountEnv()
            envs.append(env)
            return env
        return instantiate(cfg, **kwargs)

    def develop(_self, **kwargs):
        sandbox = kwargs["sandbox_dir"]
        developments.append(sandbox)
        (sandbox / "approach.py").write_text(POLICY)
        (sandbox / "helper.py").write_text(
            "from pathlib import Path\ndef offset():\n"
            '    return float(Path("value.txt").read_text())\n'
        )
        (sandbox / "value.txt").write_text("0.01")
        (sandbox.parent / "env_server_usage.json").write_text(
            json.dumps({"ok": {"step": 9, "reset": 2}, "failed": {}, "connections": 1})
        )
        # Agent-side work must not affect policy initialization on the eval host.
        random.seed(100)
        np.random.seed(100)
        return SandboxResult(
            success=True,
            output_file=sandbox / "approach.py",
            error=None,
            total_cost_usd=2.5,
            generation_metrics=GenerationMetrics(num_turns=3),
        )

    monkeypatch.setattr(runner.hydra.utils, "instantiate", create)
    monkeypatch.setattr(AgenticApproach, "_run_sandbox", develop)
    monkeypatch.setattr("robocode.utils.episode._EPISODE_FORK_SAFE", False)
    monkeypatch.setattr(
        "robocode.utils.development_checkpoint.provenance", lambda: {"test": True}
    )
    monkeypatch.setattr(runner, "provenance", lambda: {"test": True})
    return envs, developments


def without_timings(value):
    """Compare outcomes while allowing actual measured wall times to differ."""
    if isinstance(value, dict):
        return {k: without_timings(v) for k, v in value.items() if "time" not in k}
    if isinstance(value, list):
        return [without_timings(v) for v in value]
    return value


@pytest.mark.parametrize("strict", [False, True])
def test_default_all_matches_transferred_development(
    tmp_path, lifecycle, monkeypatch, strict
):
    """Both routes score the same artifact, suite and metrics after relocation."""
    envs, developments = lifecycle
    immediate, local, transferred = (tmp_path / n for n in ("all", "mac", "cluster"))
    default = config(immediate)
    deferred = config(local, "develop")
    for cfg in (default, deferred):
        cfg.approach.blackbox = strict
        cfg.approach.blackbox_strict = strict
    del default.mode  # Older commands/configs retain the full lifecycle.
    runner.run_experiment(default, immediate, "count")
    runner.run_experiment(deferred, local, "count")
    assert len(developments) == 2
    assert envs[-1].resets == []  # No scored or determinism episodes on Mac.
    assert not (local / "results.json").exists()
    assert not (local / "sandbox/loaded.txt").exists()  # No policy import either.
    assert (
        json.loads((local / "run_status.json").read_text())["status"]
        == "development_complete"
    )
    checkpoint = load_checkpoint(local)
    assert checkpoint["eval_counts"] == [1, 2, 1, 2]
    assert checkpoint["episode_max_steps"] == [10, 20, 10, 20]
    assert checkpoint["generation_results"]["agent_cost_usd"] == 2.5

    (local / ".hydra").mkdir()
    original_config = "original development config\n"
    (local / ".hydra/config.yaml").write_text(original_config)
    shutil.copytree(local, transferred)

    def forbidden(*_args, **_kwargs):
        pytest.fail("Evaluation tried to develop a policy")

    monkeypatch.setattr(AgenticApproach, "develop", forbidden)
    monkeypatch.setattr(AgenticApproach, "_run_sandbox", forbidden)
    runner.evaluate_saved_run(transferred)
    actual = json.loads((transferred / "results.json").read_text())
    expected = json.loads((immediate / "results.json").read_text())
    assert without_timings(actual) == without_timings(expected)
    assert actual["gen_env_steps"] == 9
    assert actual["gen_num_turns"] == 3
    assert actual["agent_cost_usd"] == 2.5
    assert envs[0].resets == envs[-1].resets
    assert all(e.closed for e in envs)
    assert (transferred / ".hydra/config.yaml").read_text() == original_config
    assert load_checkpoint(transferred) == checkpoint
    assert list((transferred / "evaluation").glob("attempt-*/sandbox/action.txt"))
    runner.evaluate_saved_run(transferred)  # Existing result: no more env/agent calls.
    assert len(envs) == 3
    runner.evaluate_saved_run(transferred, overwrite=True)  # Fresh mutable files.
    assert len(envs) == 4
    assert load_checkpoint(transferred) == checkpoint


def test_failed_evaluation_retries_without_development(
    tmp_path, lifecycle, monkeypatch
):
    """An evaluation failure preserves development for the next attempt."""
    runner.run_experiment(config(tmp_path, "develop"), tmp_path)
    load = AgenticApproach.load_policy

    def crash(*_args):
        raise RuntimeError("interrupted policy loading")

    monkeypatch.setattr(AgenticApproach, "load_policy", crash)
    with pytest.raises(RuntimeError, match="interrupted"):
        runner.evaluate_saved_run(tmp_path)
    assert not (tmp_path / "results.json").exists()
    assert (
        json.loads((tmp_path / "run_status.json").read_text())["status"]
        == "evaluation_failed"
    )
    monkeypatch.setattr(AgenticApproach, "load_policy", load)
    runner.evaluate_saved_run(tmp_path)
    assert len(lifecycle[1]) == 1
    assert (
        json.loads((tmp_path / "run_status.json").read_text())["status"]
        == "evaluation_complete"
    )


def test_changed_helper_is_rejected_before_loading(tmp_path, lifecycle):
    """The saved artifact covers sibling modules as well as approach.py."""
    runner.run_experiment(config(tmp_path, "develop"), tmp_path)
    (tmp_path / "sandbox/helper.py").write_text("raise RuntimeError('modified')")
    with pytest.raises(ValueError, match="differs"):
        runner.evaluate_saved_run(tmp_path)
    assert len(lifecycle[0]) == 1


def test_changed_environment_protocol_is_rejected(tmp_path, lifecycle, monkeypatch):
    """Changed environment horizons cannot silently change a saved experiment."""
    runner.run_experiment(config(tmp_path, "develop"), tmp_path)
    monkeypatch.setattr(CountEnv, "max_steps_for_count", lambda self, count: 999)
    with pytest.raises(ValueError, match="protocol differs"):
        runner.evaluate_saved_run(tmp_path)
    assert len(lifecycle[1]) == 1


@pytest.mark.parametrize("change", ["unsupported", "zero", "mode", "load"])
def test_invalid_development_request_fails_before_agent(tmp_path, lifecycle, change):
    """Invalid stage/protocol combinations fail before spending an agent budget."""
    cfg = config(tmp_path, "develop")
    if change == "unsupported":
        cfg.approach["_target_"] = (
            "robocode.approaches.agentic_per_instance_approach."
            "AgenticPerInstanceApproach"
        )
    elif change == "zero":
        cfg.num_eval_tasks = 0
    elif change == "mode":
        cfg.mode = "typo"
    else:
        cfg.approach.load_dir = "/old/run"
    with pytest.raises(ValueError):
        runner.run_experiment(cfg, tmp_path)
    assert not lifecycle[0] and not lifecycle[1]


def test_development_cannot_overwrite_a_checkpoint(tmp_path, lifecycle):
    """A fresh run cannot overwrite an existing developed policy."""
    runner.run_experiment(config(tmp_path, "develop"), tmp_path)
    with pytest.raises(ValueError, match="already completed"):
        runner.run_experiment(config(tmp_path), tmp_path)
    assert len(lifecycle[1]) == 1


def test_evaluator_cli_works_without_docker_or_agent_executables(
    tmp_path, lifecycle, monkeypatch
):
    """A fresh Python process completes a saved run with no executables on PATH."""
    monkeypatch.setitem(
        globals(),
        "POLICY",
        POLICY.replace("return np.array([self.action])", "return 0"),
    )
    directory = tmp_path / "run"
    cfg = config(directory, "develop")
    cfg.environment = {
        "_target_": "robocode.environments.maze_env.MazeEnv",
        "min_height": 3,
        "max_height": 3,
        "min_width": 3,
        "max_width": 3,
    }
    cfg.max_steps = 2
    cfg.num_eval_tasks = 2
    cfg.determinism_check_num_episodes = 1
    runner.run_experiment(cfg, directory, "small_maze")
    command = Path(__file__).resolve().parents[2] / "experiments/evaluate_runs.py"
    empty = tmp_path / "empty-path"
    empty.mkdir()
    completed = subprocess.run(
        [sys.executable, str(command), str(directory)],
        env={**os.environ, "PATH": str(empty), "MPLCONFIGDIR": str(tmp_path / "mpl")},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    results = json.loads((directory / "results.json").read_text())
    assert results["num_evaluated_episodes"] == 2
    assert results["agent_cost_usd"] == 2.5
    assert results["determinism_check_num_episodes"] == 1
    assert (directory / "evaluation.log").is_file()
    assert len(lifecycle[1]) == 1
