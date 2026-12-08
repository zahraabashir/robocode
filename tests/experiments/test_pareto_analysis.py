"""Scientific-data and CLI regression checks for arbitrary run-folder reports."""

# pylint: disable=protected-access

import argparse
import csv
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from experiments import pareto_analysis as analysis


def write_run(
    path: Path,
    *,
    env: str = "example",
    episodes: list | None = None,
    config: dict | None = None,
    **results,
) -> Path:
    """Make a minimal completed Hydra run with independently chosen observations."""
    hydra = path / ".hydra"
    hydra.mkdir(parents=True)
    cfg = {
        "replicate_seed": 42,
        "eval_seed": 100,
        "eval_timeout": 60,
        "environment": {"_target_": "example.FixedEnv"},
        "approach": {"backend": {"model": "example-model"}, "prompt_style": "neutral"},
    }
    cfg.update(config or {})
    (hydra / "config.yaml").write_text(yaml.safe_dump(cfg))
    (hydra / "overrides.yaml").write_text(yaml.safe_dump([f"environment={env}"]))
    episodes = (
        episodes
        if episodes is not None
        else [{"solved": True, "num_steps": 2, "policy_time_s": 0.2}]
    )
    result = {
        "per_episode": episodes,
        "num_eval_tasks": len(episodes),
        "eval_complete": True,
        **results,
    }
    target = path / "results.json"
    target.write_text(json.dumps(result))
    return target


def arguments(*roots: Path, **kwargs) -> argparse.Namespace:
    """Use the actual command defaults."""
    parser = argparse.ArgumentParser()
    analysis.add_arguments(parser)
    args = parser.parse_args([str(p) for p in roots])
    for key, value in kwargs.items():
        setattr(args, key, value)
    return args


def test_same_subset_on_both_axes_and_fixed_count_fallback(tmp_path: Path) -> None:
    """An easy development-size episode must not dilute held-out runtime."""
    path = write_run(
        tmp_path / "variable",
        episodes=[
            {"solved": True, "num_steps": 10, "policy_time_s": 1, "object_count": 1},
            {"solved": False, "num_steps": 2, "policy_time_s": 8, "object_count": 3},
        ],
        count_regimes={"design": {"counts": [1]}, "held_out": {"counts": [3]}},
    )
    held = analysis.measure(path, "auto", [1, 10], False)
    assert (held["solve_rate"], held["mean_policy_s"], held["policy_s_per_step"]) == (
        0,
        8,
        4,
    )
    assert held["solve_all"] == 0.5
    all_eps = analysis.measure(path, "all", [1, 10], False)
    assert all_eps["mean_policy_s"] == 4.5
    fixed = analysis.measure(write_run(tmp_path / "fixed"), "auto", [1], False)
    assert fixed["subset"] == "all episodes"
    with pytest.raises(ValueError, match="no held-out"):
        analysis.measure(tmp_path / "fixed/results.json", "held-out", [1], False)


def test_vtg_uses_recorded_levels_not_hardcoded_level_numbers(tmp_path: Path) -> None:
    """Older VTG outputs have count regimes but omit per-episode object_count."""
    path = write_run(
        tmp_path,
        config={
            "environment": {
                "_target_": "robocode.environments.virtual_tools_env.VirtualToolsEnv",
                "levels": ["a", "b", "c"],
            }
        },
        episodes=[
            {"solved": True, "num_steps": 1, "policy_time_s": 0.1},
            {"solved": True, "num_steps": 1, "policy_time_s": 0.2},
            {"solved": False, "num_steps": 1, "policy_time_s": 0.3},
        ],
        count_regimes={"design": {"counts": [0]}, "held_out": {"counts": [1, 2]}},
    )
    row = analysis.measure(path, "auto", [1], False)
    assert row["n_selected"] == 2
    assert row["solve_rate"] == 0.5
    assert row["mean_policy_s"] == 0.25


def test_caps_zero_missing_time_and_original_cutoff(tmp_path: Path) -> None:
    """Zero is a real time; an untimed failure remains in the score denominator."""
    path = write_run(
        tmp_path,
        episodes=[
            {"solved": True, "num_steps": 1, "policy_time_s": 0.0},
            {"solved": False, "num_steps": None, "crashed": True},
        ],
        eval_complete=False,
    )
    with pytest.raises(ValueError, match="incomplete"):
        analysis.measure(path, "auto", [1], False)
    row = analysis.measure(path, "all", [0.01, 60, 600], True)
    assert row["cap_0.01"] == 0.5
    assert row["cap_60"] == 0.5
    assert row["cap_600"] is None
    assert row["mean_policy_s"] is None
    assert row["timing_coverage"] == 0.5
    row["group"] = "incomplete"
    assert analysis.summarize([row], [0.01, 60, 600])[0]["pareto_mean_policy_s"] is None


def test_missing_success_time_is_not_a_failed_cap_observation(tmp_path: Path) -> None:
    """A successful but untimed episode has an unknown budget outcome."""
    path = write_run(tmp_path, episodes=[{"solved": True, "num_steps": 1}])
    row = analysis.measure(path, "all", [1], False)
    assert row["solve_rate"] == 1
    assert row["cap_1"] is None


def test_timed_out_episode_without_time_is_charged_the_cutoff(tmp_path: Path) -> None:
    """A forked episode stopped at the cutoff loses its clock but not its time."""
    path = write_run(
        tmp_path,
        episodes=[
            {"solved": True, "num_steps": 2, "policy_time_s": 1.0},
            {"solved": False, "num_steps": 0, "timed_out": True, "wall_capped": True},
        ],
    )
    row = analysis.measure(path, "all", [1, 60], False)
    assert row["mean_policy_s"] == pytest.approx((1.0 + 60) / 2)
    assert row["filled_timeouts"] == 1
    assert row["timing_coverage"] == 0.5
    assert (row["cap_1"], row["cap_60"]) == (0.5, 0.5)
    recorded = write_run(
        tmp_path / "recorded",
        episodes=[
            {"solved": False, "num_steps": 0, "timed_out": True, "policy_time_s": 59}
        ],
    )
    row = analysis.measure(recorded, "all", [1], False)
    assert (row["mean_policy_s"], row["filled_timeouts"]) == (59, 0)


def test_environment_falls_back_to_logged_experiment_id(tmp_path: Path) -> None:
    """Re-scored runs keep no environment override or stored experiment ID."""
    path = write_run(tmp_path / "rescored")
    (path.parent / ".hydra/overrides.yaml").write_text(
        yaml.safe_dump(["++mode=all", "approach.load_dir=/elsewhere"])
    )
    assert analysis.measure(path, "all", [1], False)["env"] == "FixedEnv"
    (path.parent / "run_experiment.log").write_text(
        "[2026-11-29 06:58:18][__main__][INFO] - Experiment ID: "
        "example_generalized__agentic__none__abc123\n"
    )
    assert analysis.measure(path, "all", [1], False)["env"] == "example_generalized"


def test_environment_named_by_matching_config_file(tmp_path: Path) -> None:
    """Without an override or ID, the run's settings identify the config file."""
    configs = tmp_path / "conf"
    configs.mkdir()
    settings = {"_target_": "example.VariableEnv", "eval_counts": [1, 2, 3]}
    (configs / "example_generalized.yaml").write_text(yaml.safe_dump(settings))
    (configs / "other.yaml").write_text(yaml.safe_dump({"_target_": "x.Other"}))
    assert analysis._environment_config_name(settings, configs) == "example_generalized"
    assert analysis._environment_config_name({"_target_": "y.New"}, configs) is None
    (configs / "copy.yaml").write_text(yaml.safe_dump(settings))
    analysis._ENVIRONMENT_CONFIG_CACHE.pop(configs)
    assert analysis._environment_config_name(settings, configs) is None
    real = yaml.safe_load(
        Path(
            "experiments/conf/environment/clutteredretrieval2d_generalized.yaml"
        ).read_text(encoding="utf-8")
    )
    assert analysis._environment_config_name(real) == "clutteredretrieval2d_generalized"
    # Runs saved before the development-only settings existed still match the file,
    # and runs that set them match it too: they never change the evaluation.
    older = {
        k: v
        for k, v in real.items()
        if k not in ("development_scene_seed", "development_scene_count")
    }
    one_scene = {**real, "development_scene_seed": 575, "development_scene_count": 10}
    for settings in (older, one_scene):
        assert (
            analysis._environment_config_name(settings)
            == "clutteredretrieval2d_generalized"
        )


def test_discovery_deduplication_and_conflicting_groups(tmp_path: Path) -> None:
    """Overlapping inputs cannot double count runs or include sandbox copies."""
    write_run(tmp_path / "campaign/N/replicate_42")
    write_run(tmp_path / "campaign/N/replicate_42/sandbox/copy")
    write_run(tmp_path / "campaign/_failed/N_42")
    write_run(tmp_path / "campaign/N/replicate_42/evaluation/attempt/copy")
    args = arguments(tmp_path, tmp_path / "campaign/N", group_by="prompt")
    rows, notes = analysis.load(args)
    assert len(rows) == 1 and not notes
    assert rows[0]["group"] == "N"
    args = arguments(group=[["a", str(tmp_path)], ["b", str(tmp_path / "campaign/N")]])
    with pytest.raises(ValueError, match="multiple groups"):
        analysis.load(args)


def test_frontier_ties_dominated_points_and_missing_data() -> None:
    """Strict dominance preserves equivalent policies and rejects missing costs."""
    rows = [
        {"mean_policy_s": time, "solve_rate": score}
        for time, score in [(1, 0.5), (1, 0.5), (2, 0.5), (3, 1), (4, 0.8), (None, 1)]
    ]
    assert analysis.frontier(rows, "mean_policy_s") == [
        True,
        True,
        False,
        True,
        False,
        None,
    ]


def test_equal_policy_weight_and_group_missing_timings(tmp_path: Path) -> None:
    """Policies with larger evaluation suites do not acquire more group weight."""
    a = analysis.measure(write_run(tmp_path / "a"), "all", [1], False)
    b = analysis.measure(
        write_run(
            tmp_path / "b",
            episodes=[{"solved": False, "num_steps": 1, "policy_time_s": 0.8}] * 3,
        ),
        "all",
        [1],
        False,
    )
    a["group"] = b["group"] = "same"
    summary = analysis.summarize([a, b], [1])[0]
    assert summary["solve_rate"] == 0.5
    assert summary["mean_policy_s"] == pytest.approx(0.5)
    b["mean_policy_s"] = None
    assert analysis.summarize([a, b], [1])[0]["mean_policy_s"] is None


def test_cli_named_groups_mixed_environments_and_outputs(tmp_path: Path) -> None:
    """Exercise the public command, including a one-point/constant-score panel."""
    write_run(tmp_path / "inputs/one/run", env="one")
    write_run(tmp_path / "inputs/two/run", env="two")
    out = tmp_path / "report"
    command = [
        sys.executable,
        "experiments/reward_vs_runtime.py",
        "--group",
        "custom",
        str(tmp_path / "inputs"),
        "--out",
        str(out),
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert "2 runs, 2 environment/group combinations" in result.stdout
    with (out / "runs.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    assert {r["group"] for r in rows} == {"custom"}
    assert {r["env"] for r in rows} == {"one", "two"}
    for filename in (
        "pareto_episode.png",
        "pareto_decision.png",
        "cap_curves.png",
        "summary.md",
        "groups.csv",
        "tradeoff_by_env.csv",
        "analysis.json",
    ):
        assert (out / filename).stat().st_size > 0


def test_folder_flags_cannot_silently_launch_legacy_cache_analysis() -> None:
    """Missing inputs should not accidentally analyze the unrelated legacy cache."""
    result = subprocess.run(
        [sys.executable, "experiments/reward_vs_runtime.py", "--group-by", "prompt"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "require input directories" in result.stderr
