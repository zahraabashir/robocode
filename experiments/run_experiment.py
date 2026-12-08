"""Run an experiment with a given approach and environment.

See README.md for the paper's strict-black-box commands, five-replicate sweeps, planner
settings, and reevaluation. The runner rejects the legacy local transport for generated-
code experiments. Docker supports agentic and LLMGenPlan runs; isolated Apptainer
supports Claude/Codex agentic runs.
"""

import json
import logging
import random
from pathlib import Path
from typing import Any

import hydra
import numpy as np
from hydra.core.hydra_config import HydraConfig
from omegaconf import DictConfig, OmegaConf

from robocode.environments.variable_count import VariableCountEnv
from robocode.experiment_protocol import EXPERIMENT_ID_PATTERN, validate_eval_seed
from robocode.primitives import build_primitives
from robocode.utils.approach_history import get_snapshots, record_episodes
from robocode.utils.development_checkpoint import (
    AGENTIC_TARGET,
    CHECKPOINT,
    generation_results,
    load_checkpoint,
    prepare_evaluation,
    provenance,
    save_checkpoint,
    write_json,
)
from robocode.utils.episode import (
    run_episode_with_timeout,
    run_per_instance_eval,
    save_video,
    summarize_by_count,
    summarize_count_regimes,
    summarize_determinism_replays,
    summarize_eval_episodes,
)
from robocode.utils.telemetry import require_registered

logger = logging.getLogger(__name__)


def resolve_experiment_id(cfg: DictConfig) -> str | None:
    """Return a tracker-generated condition ID and reject unsafe identifiers."""
    value = cfg.get("experiment_id")
    if value is None:
        return None
    if not isinstance(value, str) or EXPERIMENT_ID_PATTERN.fullmatch(value) is None:
        raise ValueError(
            "experiment_id must be null or a tracker-generated identifier, "
            f"got {value!r}"
        )
    return value


def resolve_eval_seed(cfg: DictConfig) -> int:
    """Return the required, experimenter-only evaluation-suite seed."""
    return validate_eval_seed(cfg.get("eval_seed"))


def generate_eval_seeds(eval_seed: int, num_eval_tasks: int) -> list[int]:
    """Derive the fixed episode suite from the protocol seed."""
    if num_eval_tasks <= 0:
        raise ValueError("num_eval_tasks must be positive")
    task_rng = np.random.default_rng(eval_seed)
    return [int(task_rng.integers(0, 2**63)) for _ in range(num_eval_tasks)]


def validate_eval_seed_isolation(cfg: DictConfig) -> None:
    """Reject a synthesis backend that can read experimenter-side files.

    Hydra writes ``eval_seed`` into the run directory before ``_main`` starts.
    The local coding-agent sandbox permits host filesystem reads, whereas Docker
    and Apptainer mount only the child synthesis directory and filtered source.
    """
    if cfg.approach.get("container_backend") == "local":
        raise ValueError(
            "container_backend=local cannot isolate eval_seed from generated-code "
            "methods; use docker or apptainer"
        )


def run_determinism_check(
    env: Any,
    approach: Any,
    eval_seeds: list[int],
    *,
    num_episodes: int,
    max_steps: int,
    timeout: float,
    eval_counts: list[int] | None = None,
) -> dict[str, Any]:
    """Replay the first eval episodes twice and report their agreement rate.

    A generated policy that budgets its own search on wall clock is a function of
    (state, seed, machine speed, current load) rather than of (state, seed): two
    replays of the same episode on the same host can disagree in step count without
    flipping solved. Replaying the first ``num_episodes`` eval seeds twice and
    comparing each pair's outcome surfaces that nondeterminism in the run's
    artifacts instead of leaving it to be discovered during analysis.

    The replays go through the exact eval path (``run_episode_with_timeout`` with
    the same timeout and per-count max steps), so a wall-clock-budgeted policy is
    measured the way it runs for real. The agreement rate is over replay-vs-replay:
    comparing to the recorded run would conflate host differences with policy
    nondeterminism, and two fresh local passes agreeing is the signal that rules
    the replay path out.

    Returns a results dict ready to merge into ``results.json``, with the headline
    as flat numeric fields (so analyze_results aggregates them across replicates)
    and the per-episode detail nested under ``determinism_check``.
    """
    replayed = min(num_episodes, len(eval_seeds))
    if replayed <= 0:
        return {
            "determinism_check_num_episodes": 0,
            "determinism_check_agreement_rate": float("nan"),
            "determinism_check": {
                "num_episodes": 0,
                "agreement_rate": float("nan"),
                "episodes": [],
            },
        }
    pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for i in range(replayed):
        seed = eval_seeds[i]
        count = eval_counts[i] if eval_counts is not None else None
        episode_max_steps = (
            env.max_steps_for_count(count)
            if count is not None and isinstance(env, VariableCountEnv)
            else max_steps
        )
        first: dict[str, Any]
        second: dict[str, Any]
        for attempt in range(2):
            try:
                metrics, _, _ = run_episode_with_timeout(
                    env, approach, seed, episode_max_steps, timeout=timeout, count=count
                )
            except Exception as exc:  # pylint: disable=broad-exception-caught
                # A loaded policy can raise on a replayed seed. Record the crash as
                # that replay's outcome so the check never aborts the completed
                # evaluation before results.json is written.
                logger.exception(
                    "Determinism replay %d for seed %d crashed; recorded as failed",
                    attempt + 1,
                    seed,
                )
                metrics = {
                    "total_reward": None,
                    "num_steps": None,
                    "solved": False,
                    "crashed": True,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            if attempt == 0:
                first = metrics
            else:
                second = metrics
        pairs.append((first, second))
    summary = summarize_determinism_replays(pairs)
    return {
        "determinism_check_num_episodes": summary["num_episodes"],
        "determinism_check_agreement_rate": summary["agreement_rate"],
        "determinism_check": summary,
    }


def run_development_scene_check(
    env: Any,
    approach: Any,
    eval_seeds: list[int],
    *,
    num_episodes: int,
    timeout: float,
) -> dict[str, Any]:
    """Play the one development scene with the frozen policy, scored apart.

    A run with ``development_scene_seed`` is scored on the held-out suite like any
    run; this adds how its policy does on the scene the agent developed on, so a
    policy that solves only that scene is visible. The episodes take the eval path
    (same timeout, the step limit of the scene's count) on the evaluation env, which
    is never restricted. They do not enter ``solve_rate``.
    """
    seed, count = env.development_scene
    if seed in eval_seeds:
        raise ValueError(f"development scene seed {seed} is also an evaluation seed")
    episodes: list[dict[str, Any]] = []
    for i in range(num_episodes):
        try:
            metrics, _, _ = run_episode_with_timeout(
                env,
                approach,
                seed,
                env.max_steps_for_count(count),
                timeout=timeout,
                count=count,
            )
        except Exception as exc:  # pylint: disable=broad-exception-caught
            # As in the determinism check: a crash is that episode's outcome.
            logger.exception("Development-scene episode %d crashed", i + 1)
            metrics = {
                "total_reward": None,
                "num_steps": None,
                "solved": False,
                "crashed": True,
                "error": f"{type(exc).__name__}: {exc}",
            }
        episodes.append(metrics)
    solved = sum(bool(m.get("solved")) for m in episodes)
    return {
        "development_scene": {
            "seed": seed,
            "object_count": count,
            "num_episodes": len(episodes),
            "solve_rate": solved / len(episodes) if episodes else float("nan"),
            "episodes": episodes,
        }
    }


@hydra.main(version_base=None, config_path="conf", config_name="config")
def _main(cfg: DictConfig) -> float | None:
    """Run all stages by default, or save development for later evaluation."""
    return run_experiment(
        cfg,
        Path(HydraConfig.get().runtime.output_dir),
        HydraConfig.get().runtime.choices.get("environment"),
    )


def evaluate_saved_run(directory: Path, *, overwrite: bool = False) -> float:
    """Complete a transferred run without Hydra rewriting its original config.

    The checkpoint supplies every experiment setting. Only host paths are rebound;
    synthesis is never called. An interrupted attempt restarts evaluation from
    its first episode with a fresh copy of the saved artifact.
    """
    directory = directory.resolve()
    checkpoint = load_checkpoint(directory)
    results_path = directory / "results.json"
    if results_path.exists() and not overwrite:
        logger.info("Skipping completed evaluation: %s", directory)
        return float(json.loads(results_path.read_text())["mean_eval_reward"])
    cfg = OmegaConf.create(checkpoint["config"])
    cfg.approach.output_dir = str(directory)
    # This also prevents an accidental train() call from starting synthesis.
    cfg.approach.load_dir = str(directory)
    result = run_experiment(cfg, directory, checkpoint["env_name"], checkpoint)
    assert result is not None
    return result


def run_experiment(
    cfg: DictConfig,
    output_dir: Path,
    env_name: str | None = None,
    checkpoint: dict | None = None,
) -> float | None:
    """Shared development/evaluation lifecycle, independent of the CLI."""
    mode = cfg.get("mode", "all")
    if mode not in ("all", "develop"):
        raise ValueError(
            "mode must be all or develop; use evaluate_runs.py for evaluation"
        )
    if mode == "develop" and checkpoint is None:
        if cfg.approach.get("_target_") != AGENTIC_TARGET or cfg.approach.get(
            "load_dir"
        ):
            raise ValueError(
                "mode=develop requires a new generalized approach=agentic run"
            )
    if checkpoint is None and (output_dir / CHECKPOINT).exists():
        raise ValueError(
            "Development already completed; use evaluate_runs.py on this folder"
        )
    validate_eval_seed_isolation(cfg)
    resolve_eval_seed(cfg)
    resolve_experiment_id(cfg)
    if (
        not isinstance(cfg.num_eval_tasks, int)
        or isinstance(cfg.num_eval_tasks, bool)
        or cfg.num_eval_tasks <= 0
    ):
        raise ValueError("num_eval_tasks must be positive (also in develop mode)")
    output_dir.mkdir(parents=True, exist_ok=True)

    if cfg.eval_timeout is None:
        raise ValueError(
            "eval_timeout must be set to a number of seconds; it bounds every "
            "evaluation rollout. Use a large value for an effectively unlimited budget."
        )

    # Both immediate and deferred execution initialize the environment identically.
    if cfg.approach.get("_target_") == AGENTIC_TARGET:
        random.seed(cfg.replicate_seed)
        np.random.seed(cfg.replicate_seed)
    env = None
    try:
        env = hydra.utils.instantiate(cfg.environment)
        return _run_with_environment(cfg, output_dir, env_name, env, checkpoint)
    except BaseException as exc:
        if (output_dir / CHECKPOINT).exists():
            write_json(
                output_dir / "run_status.json",
                {
                    "status": "evaluation_failed",
                    "error": f"{type(exc).__name__}: {exc}",
                },
            )
        raise
    finally:
        if env is not None:
            env.close()


def _run_with_environment(
    cfg: DictConfig,
    output_dir: Path,
    env_name: str | None,
    env: Any,
    checkpoint: dict | None,
) -> float | None:
    replicate_seed = cfg.replicate_seed
    eval_seed = resolve_eval_seed(cfg)
    condition_id = resolve_experiment_id(cfg)
    if condition_id is not None:
        logger.info("Experiment ID: %s", condition_id)

    # Whitebox telemetry instruments specific registered env classes, so an
    # unregistered env would silently log nothing -- fail loud instead. Blackbox
    # instruments generically at the env server, so it needs no registration.
    if cfg.approach.get("telemetry", False) and not cfg.approach.get("blackbox", False):
        require_registered(cfg.environment["_target_"])

    # If the environment provides a description (e.g. kinder envs), write it
    # to a file so the agentic approach can read it in its sandbox. In blackbox
    # mode, use the variant that omits source-code pointers and direct-import
    # examples, since the agent has access to neither.
    blackbox = bool(cfg.approach.get("blackbox", False))
    description = env.env_description_blackbox if blackbox else env.env_description
    env_description_path: str | None = None
    if description is not None:
        desc_path = output_dir / "env_description.md"
        if checkpoint is None:
            desc_path.write_text(description)
        env_description_path = str(desc_path)

    primitives = build_primitives(env, cfg.primitives, blackbox=blackbox)

    # Write env config for MCP server (if mcp_tools are configured).
    mcp_tools = tuple(cfg.get("mcp_tools", []))
    if mcp_tools and checkpoint is None:
        env_config_path = output_dir / "env_config.json"
        env_config_path.write_text(
            json.dumps(OmegaConf.to_container(cfg.environment, resolve=True))
        )

    # primitives can hold live runtime objects (e.g. the bilevel_models
    # SesameModels dataclass) that OmegaConf tries to structure, and rejects, when
    # merging kwargs into the approach config. Build the approach as a partial from
    # the config-safe arguments and pass primitives straight to the constructor.
    approach_ctor = hydra.utils.instantiate(
        cfg.approach,
        action_space=env.action_space,
        observation_space=env.observation_space,
        seed=replicate_seed,
        env_description_path=env_description_path,
        mcp_tools=mcp_tools,
        env_name=env_name,
        env=env,
        # JSON (not the DictConfig) so hydra.utils.instantiate doesn't recursively
        # instantiate it; the llm_genplan docker driver rebuilds the env from it.
        env_cfg=json.dumps(OmegaConf.to_container(cfg.environment, resolve=True)),
        max_steps=cfg.max_steps,
        eval_timeout=cfg.eval_timeout,
        _partial_=True,
    )
    approach = approach_ctor(primitives=primitives)

    num_eval = cfg.num_eval_tasks

    # A variable-count env sweeps its configured object counts evenly across the eval
    # set, so program and planner face the same (seed, count) instances and a
    # solve-rate-vs-count curve can be reported. Unpinned resets sample
    # design_counts; explicit reset options can request other counts during
    # synthesis too, so the configured split is not evidence of non-exposure.
    eval_counts: list[int] | None = None
    if isinstance(env, VariableCountEnv):
        count_pool = list(env.eval_counts)
        eval_counts = [count_pool[i % len(count_pool)] for i in range(num_eval)]
    episode_steps = (
        [cfg.max_steps] * num_eval
        if eval_counts is None
        else [env.max_steps_for_count(count) for count in eval_counts]
    )

    # Two eval lifecycles, chosen explicitly. Per-instance approaches spend a
    # global agent budget seed by seed (no single train() step); generalized
    # approaches train once and are then rolled out for free over every seed.
    if approach.per_instance:
        eval_seeds = generate_eval_seeds(eval_seed, num_eval)
        if cfg.record_approach_history:
            raise ValueError(
                "record_approach_history is not supported for per-instance "
                "approaches (it replays a single sandbox's git history; "
                "per-instance approaches use a separate sandbox per seed)"
            )
        results: dict[str, Any] = run_per_instance_eval(
            env,
            approach,
            eval_seeds,
            max_budget_usd=cfg.approach.max_budget_usd,
            output_dir=output_dir,
            max_budget_per_instance_usd=cfg.approach.get(
                "max_budget_per_instance_usd", None
            ),
            render=cfg.render_videos,
            eval_counts=eval_counts,
        )
        # Surface the accumulated cross-seed cost via the shared reporting hook.
        approach.total_cost_usd = results.pop("total_cost_usd")
        mean_reward = results["mean_eval_reward"]
        mean_steps = results["mean_eval_steps"]
        solve_rate = results["solve_rate"]
    else:
        fresh_agentic = cfg.approach.get(
            "_target_"
        ) == AGENTIC_TARGET and not cfg.approach.get("load_dir")
        if fresh_agentic and checkpoint is None:
            approach.develop()
            checkpoint = save_checkpoint(
                output_dir,
                cfg,
                env_name,
                approach,
                generate_eval_seeds(eval_seed, num_eval),
                eval_counts,
                episode_steps,
            )
            if cfg.get("mode", "all") == "develop":
                logger.info(
                    "Development complete; evaluate later with evaluate_runs.py %s",
                    output_dir,
                )
                return None
        if checkpoint is not None:
            if (
                checkpoint["eval_seeds"] != generate_eval_seeds(eval_seed, num_eval)
                or checkpoint["eval_counts"] != eval_counts
                or checkpoint["episode_max_steps"] != episode_steps
            ):
                raise ValueError(
                    "Evaluation protocol differs from the development checkpoint"
                )
            attempt = prepare_evaluation(output_dir)
            write_json(
                output_dir / "run_status.json",
                {"status": "evaluating", "attempt": attempt.name},
            )
            write_json(attempt / "host.json", provenance())
            # Constructor/module random draws must not inherit synthesis-side state.
            random.seed(replicate_seed)
            np.random.seed(replicate_seed)
            approach.load_policy(attempt / "sandbox" / "approach.py")
        else:
            approach.train()

        # Derive the held-out episode suite only after synthesis has finished.
        # The fixed master seed remains in the experimenter process and is never
        # placed in the agent's prompt, environment, command line, or sandbox.
        eval_seeds = generate_eval_seeds(eval_seed, num_eval)

        # Record approach history: replay every sandbox snapshot.
        if cfg.record_approach_history:
            load_dir = cfg.approach.get("load_dir", None)
            sandbox_dir = (
                output_dir / "sandbox"
                if checkpoint is not None
                else (
                    Path(load_dir) / "sandbox" if load_dir else output_dir / "sandbox"
                )
            )
            snapshots = get_snapshots(sandbox_dir)
            record_episodes(
                snapshots,
                sandbox_dir,
                env,
                primitives,
                replicate_seed,
                max_steps=cfg.max_steps,
                output_dir=output_dir,
            )

        # Evaluate on held-out episodes.
        logger.info(
            "Training complete; starting %d held-out evaluation episodes", num_eval
        )
        render = cfg.render_videos
        per_episode: list[dict[str, Any]] = []
        for i, s in enumerate(eval_seeds):
            logger.info("Evaluating episode %d/%d", i + 1, num_eval)
            count = eval_counts[i] if eval_counts is not None else None
            episode_max_steps = episode_steps[i]
            try:
                episode_result, frames, _ = run_episode_with_timeout(
                    env,
                    approach,
                    s,
                    episode_max_steps,
                    timeout=cfg.eval_timeout,
                    render=render,
                    count=count,
                )
            except Exception as exc:  # pylint: disable=broad-exception-caught
                # A loaded policy can raise on an unseen eval seed. It counts as
                # unsolved, but there is no per-env worst-case return to charge it
                # with, so it carries no reward or step count and is left out of
                # those means rather than given an invented score.
                logger.exception(
                    "Eval episode (seed %d) crashed; scored unsolved, and left out "
                    "of the reward and step means",
                    s,
                )
                per_episode.append(
                    {
                        "total_reward": None,
                        "num_steps": None,
                        "solved": False,
                        "crashed": True,
                        "error": f"{type(exc).__name__}: {exc}",
                        **({"object_count": count} if count is not None else {}),
                    }
                )
                continue
            per_episode.append(episode_result)
            logger.info(
                "Episode %d/%d: solved=%s, steps=%s",
                i + 1,
                num_eval,
                episode_result["solved"],
                episode_result["num_steps"],
            )
            if frames:
                video_dir = output_dir / "videos"
                video_dir.mkdir(exist_ok=True)
                save_video(frames, video_dir / f"episode_{i}.gif")

        # Crashed episodes count as unsolved but carry no reward or step count, so
        # the summary reports the two on different denominators and flags the run
        # incomplete. See summarize_eval_episodes.
        results = {**summarize_eval_episodes(per_episode), "per_episode": per_episode}
        num_crashed = results["num_crashed_episodes"]
        if num_crashed:
            logger.warning(
                "%d/%d eval episodes crashed; they count as unsolved in solve_rate "
                "but are excluded from the reward and step means, and the run is "
                "marked eval_complete=false. See per_episode errors in results.json.",
                num_crashed,
                len(per_episode),
            )
        mean_reward = results["mean_eval_reward"]
        mean_steps = results["mean_eval_steps"]
        solve_rate = results["solve_rate"]
        if eval_counts is not None:
            by_count, largest_all, largest_any = summarize_by_count(
                eval_counts, per_episode
            )
            results["by_count"] = by_count
            results["largest_count_all_solved"] = largest_all
            results["largest_count_any_solved"] = largest_any

    # A determinism check replays a few eval episodes twice and records the
    # agreement rate. Defaulted on because it is cheap (no LLM cost; only the
    # frozen policy is rolled out) and it is the only way a wall-clock-budgeted
    # policy becomes visible in the run rather than during analysis. Set
    # determinism_check_num_episodes=0 to disable. Per-instance approaches are
    # skipped: re-running them spends eval-time agent budget per seed, which is
    # a different (paid) measurement rather than a free replay.
    determinism_num = cfg.get("determinism_check_num_episodes", 10)
    if not approach.per_instance and determinism_num > 0:
        logger.info(
            "Running determinism check: replaying %d eval episodes twice",
            min(determinism_num, num_eval),
        )
        results.update(
            run_determinism_check(
                env,
                approach,
                eval_seeds,
                num_episodes=determinism_num,
                max_steps=cfg.max_steps,
                timeout=cfg.eval_timeout,
                eval_counts=eval_counts,
            )
        )
        logger.info(
            "Determinism check: %.3f agreement over %d replayed episodes",
            results["determinism_check_agreement_rate"],
            results["determinism_check_num_episodes"],
        )
    # A one-development-scene run also plays its development scene, scored apart.
    development_scene = getattr(env, "development_scene", None)
    scene_episodes = cfg.get("development_scene_episodes", 5)
    if development_scene is not None and not approach.per_instance and scene_episodes:
        logger.info(
            "Playing the development scene (seed %d, count %d) %d times",
            *development_scene,
            scene_episodes,
        )
        results.update(
            run_development_scene_check(
                env,
                approach,
                eval_seeds,
                num_episodes=scene_episodes,
                timeout=cfg.eval_timeout,
            )
        )
    if isinstance(env, VariableCountEnv):
        count_regimes = summarize_count_regimes(results["by_count"], env.design_counts)
        results["count_regimes"] = count_regimes
        results["design_count_solve_rate"] = count_regimes["design"]["solve_rate"]
        results["held_out_count_solve_rate"] = count_regimes["held_out"]["solve_rate"]
    results.update(
        checkpoint["generation_results"]
        if checkpoint is not None
        else generation_results(approach, output_dir)
    )
    # Native binaries the host could not load (e.g. a Linux .so on macOS), moved out
    # of the sandbox before scoring so the policy could rebuild them.
    set_aside = getattr(approach, "set_aside_native_binaries", None)
    if set_aside is not None:
        results["eval_set_aside_native_binaries"] = set_aside
    results["eval_seed"] = eval_seed
    results["replicate_seed"] = replicate_seed
    if condition_id is not None:
        results["experiment_id"] = condition_id
    results_path = output_dir / "results.json"
    write_json(results_path, results)
    if checkpoint is not None:
        write_json(output_dir / "run_status.json", {"status": "evaluation_complete"})

    logger.info(
        "Mean reward: %.1f, Mean steps: %.1f, Solve rate: %.2f",
        mean_reward,
        mean_steps,
        solve_rate,
    )
    return mean_reward


if __name__ == "__main__":
    _main()  # pylint: disable=no-value-for-parameter
