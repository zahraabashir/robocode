"""Folder-based Pareto reports for the reward_vs_runtime.py command.

Only stored JSON/YAML is read; analysis never imports policies or environments.
Each generated policy is one observation. Groups average policies equally, and
frontiers are empirical, within one environment and evaluation subset.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
from collections import Counter, defaultdict
from operator import itemgetter
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402  pylint: disable=wrong-import-position
import numpy as np  # noqa: E402  pylint: disable=wrong-import-position
import yaml  # noqa: E402  pylint: disable=wrong-import-position
from scipy import stats  # noqa: E402  pylint: disable=wrong-import-position

DEFAULT_CAPS = (0.01, 0.03, 0.1, 0.3, 1, 3, 10, 30, 60, 600)
PRUNE = {"sandbox", "evaluation", "_failed", ".git", ".venv", "__pycache__"}
METRICS = (
    "solve_rate",
    "solve_all",
    "solve_design",
    "solve_held_out",
    "mean_policy_s",
    "policy_s_per_step",
    "cost_usd",
    "dev_time_s",
)
TIME_METRICS = ("mean_policy_s", "policy_s_per_step")


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Add general folder inputs without changing the legacy no-input command."""
    parser.add_argument("dirs", nargs="*", type=Path, help="run or campaign folders")
    parser.add_argument(
        "--group",
        nargs="+",
        action="append",
        metavar="NAME_OR_DIR",
        help="NAME DIR [DIR ...]; repeat for arbitrary named groups",
    )
    parser.add_argument(
        "--group-by",
        choices=("prompt", "model", "model-prompt", "folder"),
        default="model-prompt",
        help="automatic grouping (default: model-prompt)",
    )
    parser.add_argument(
        "--subset",
        choices=("auto", "all", "held-out"),
        default="auto",
        help="auto: held-out counts if available, otherwise all episodes",
    )
    parser.add_argument(
        "--caps",
        nargs="+",
        type=float,
        default=list(DEFAULT_CAPS),
        help="post-hoc per-episode policy-time budgets in seconds",
    )
    parser.add_argument(
        "--include-incomplete",
        action="store_true",
        help="include partial/crashed runs; denominators remain recorded episodes",
    )


def _mapping(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    value = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"expected a mapping in {path}")
    return value


def discover(root: Path) -> list[Path]:
    """Find authoritative results, pruning sandbox copies and evaluation attempts."""
    if root.is_file():
        if root.name != "results.json":
            raise ValueError(f"expected a run folder or results.json: {root}")
        return [root.resolve()]
    if not root.is_dir():
        raise ValueError(f"input does not exist: {root}")
    paths = []
    for directory, children, files in os.walk(root):
        children[:] = sorted(c for c in children if c not in PRUNE)
        if "results.json" in files:
            paths.append((Path(directory) / "results.json").resolve())
    return sorted(paths)


def _prompt(config: dict) -> str:
    approach = config.get("approach") or {}
    style = approach.get("prompt_style", "legacy")
    if style != "neutral":
        return str(style)
    limit = approach.get("neutral_time_limit_s")
    speed = approach.get("neutral_speed_prompt", False)
    label = "N" + ("_" if limit is not None or speed else "")
    label += ("L" if limit is not None else "") + ("S" if speed else "")
    # Keep different numerical limit interventions separate.
    if limit is not None and float(limit) != 60:
        label += f" ({float(limit):g}s)"
    return label


def _environment(path: Path, config: dict, result: dict, checkpoint: dict) -> str:
    overrides = path.parent / ".hydra/overrides.yaml"
    if overrides.exists():
        for override in yaml.safe_load(overrides.read_text()) or []:
            key, _, value = str(override).partition("=")
            if key.lstrip("+") == "environment":
                return value
    if checkpoint.get("env_name"):
        return str(checkpoint["env_name"])
    experiment = (
        result.get("experiment_id")
        or config.get("experiment_id")
        or _logged_experiment_id(path.parent / "run_experiment.log")
    )
    if experiment:
        return str(experiment).split("__", 1)[0]
    environment = config.get("environment", result.get("environment"))
    if isinstance(environment, str):
        return environment
    if isinstance(environment, dict):
        named = _environment_config_name(environment)
        if named:
            return named
        target = environment.get("constant_object_env_path") or environment.get(
            "_target_"
        )
        if target:
            return str(target).rsplit(".", 1)[-1]
    raise ValueError(
        "cannot identify environment; retain .hydra/config.yaml and overrides.yaml"
    )


ENVIRONMENT_CONFIGS = Path(__file__).resolve().parent / "conf/environment"
_ENVIRONMENT_CONFIG_CACHE: dict[Path, list[tuple[str, Any]]] = {}


def _environment_config_name(
    environment: dict, directory: Path = ENVIRONMENT_CONFIGS
) -> str | None:
    """The environment config file whose settings equal the run's, when exactly
    one does. Re-scored runs keep the settings but not the config's name.

    Whether held-out counts were blocked is a run condition, not part of the
    environment's identity (and runs from before the setting existed lack it), so it
    is left out of the comparison."""
    if directory not in _ENVIRONMENT_CONFIG_CACHE:
        _ENVIRONMENT_CONFIG_CACHE[directory] = [
            (
                f.stem,
                _without_development_settings(
                    yaml.safe_load(f.read_text(encoding="utf-8"))
                ),
            )
            for f in sorted(directory.glob("*.yaml"))
        ]
    wanted = _without_development_settings(environment)
    names = [n for n, c in _ENVIRONMENT_CONFIG_CACHE[directory] if c == wanted]
    return names[0] if len(names) == 1 else None


# Settings that change only what the agent may reach while it develops, never the
# evaluation episodes: they are not part of an environment's identity or its suite.
_DEVELOPMENT_ONLY = (
    "hold_out_from_synthesis",
    "development_scene_seed",
    "development_scene_count",
)


def _without_development_settings(config: Any) -> Any:
    if isinstance(config, dict):
        return {k: v for k, v in config.items() if k not in _DEVELOPMENT_ONLY}
    return config


def _logged_experiment_id(log: Path) -> str | None:
    """The experiment ID run_experiment.py logs at start-up. Results written by
    re-scoring an existing policy do not store it, but the older log does."""
    if not log.exists():
        return None
    with log.open(encoding="utf-8", errors="replace") as stream:
        for _, line in zip(range(50), stream):
            _, marker, rest = line.partition("Experiment ID:")
            if marker and rest.strip():
                return rest.strip()
    return None


def _counts(episodes: list[dict], config: dict, checkpoint: dict) -> list | None:
    if all("object_count" in e for e in episodes):
        return [e["object_count"] for e in episodes]
    schedule = checkpoint.get("eval_counts")
    if schedule is not None and len(schedule) == len(episodes):
        return list(schedule)
    environment = config.get("environment") or {}
    if not isinstance(environment, dict):
        return None
    pool = environment.get("eval_counts")
    # Older VTG results omit per-episode count, but use this recorded level order.
    if str(environment.get("_target_", "")).endswith(".VirtualToolsEnv"):
        pool = list(range(len(environment.get("levels", []))))
    if pool:
        return [pool[i % len(pool)] for i in range(len(episodes))]
    return None


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and math.isfinite(value)


def _host(path: Path) -> str:
    """The latest saved evaluation host preceding this result, when available."""
    candidates = [
        p
        for p in path.parent.glob("evaluation/attempt-*/host.json")
        if p.stat().st_mtime <= path.stat().st_mtime
    ]
    if not candidates:
        return "unknown"
    latest = max(candidates, key=lambda p: p.stat().st_mtime)
    return str(_mapping(latest).get("hostname", "unknown"))


def _rate(episodes: list[dict]) -> float | None:
    return (
        sum(bool(e["solved"]) for e in episodes) / len(episodes) if episodes else None
    )


def measure(
    path: Path, subset: str, caps: list[float], include_incomplete: bool
) -> dict:
    """Read one final policy, using the same episode subset for both Pareto axes."""
    result = json.loads(path.read_text(encoding="utf-8"))
    episodes = result.get("per_episode") or []
    if not episodes or any("solved" not in e for e in episodes):
        raise ValueError("no per-episode solve outcomes")
    checkpoint = _mapping(path.parent / "development.json")
    config = _mapping(path.parent / ".hydra/config.yaml") or checkpoint.get(
        "config", {}
    )
    expected = result.get("num_eval_tasks", config.get("num_eval_tasks"))
    incomplete = result.get("eval_complete") is False or (
        expected and expected != len(episodes)
    )
    if incomplete and not include_incomplete:
        raise ValueError("incomplete evaluation (use --include-incomplete to include)")
    counts = _counts(episodes, config, checkpoint)
    regimes = result.get("count_regimes") or {}
    held = (regimes.get("held_out") or {}).get("counts", [])
    design = (regimes.get("design") or {}).get("counts", [])
    if held and counts is None and subset != "all":
        raise ValueError(
            "held-out counts recorded but episode membership is unavailable; "
            "use --subset all"
        )
    held_eps = [e for e, c in zip(episodes, counts or []) if c in held]
    design_eps = [e for e, c in zip(episodes, counts or []) if c in design]
    if subset == "held-out" and not held_eps:
        raise ValueError("no held-out-count episodes")
    selected = held_eps if subset != "all" and held_eps else episodes
    selected_kind = "held-out counts/levels" if selected is held_eps else "all episodes"
    approach = config.get("approach") or {}
    backend = approach.get("backend") or approach.get("completion") or {}
    model = backend.get("model") if isinstance(backend, dict) else backend
    model = model or approach.get("_target_", "unknown").rsplit(".", 1)[-1]
    effort = backend.get("reasoning_effort") if isinstance(backend, dict) else None
    timeout = config.get("eval_timeout")
    suite = {
        # Development-only settings (_DEVELOPMENT_ONLY) are not part of the suite.
        "environment": _without_development_settings(config.get("environment")),
        "eval_seed": result.get("eval_seed", config.get("eval_seed")),
        "num_eval_tasks": expected,
        "max_steps": config.get("max_steps"),
        "counts": counts,
        "held_out": held if selected is held_eps else None,
    }
    row = {
        "path": str(path.parent),
        "host": _host(path),
        "env": _environment(path, config, result, checkpoint),
        "model": str(model),
        "effort": effort,
        "prompt": _prompt(config),
        "seed": result.get(
            "replicate_seed", config.get("replicate_seed", config.get("seed"))
        ),
        "subset": selected_kind,
        "suite_id": hashlib.sha256(
            json.dumps(suite, sort_keys=True).encode()
        ).hexdigest()[:12],
        "eval_seed": suite["eval_seed"],
        "eval_timeout_s": timeout,
        "n_episodes": len(episodes),
        "n_selected": len(selected),
        "incomplete": bool(incomplete),
        "solve_rate": _rate(selected),
        "solve_all": _rate(episodes),
        "solve_design": _rate(design_eps),
        "solve_held_out": _rate(held_eps),
        "cost_usd": result.get("agent_cost_usd"),
        "dev_time_s": result.get("gen_wall_time_s"),
    }
    raw = [e.get("policy_time_s") for e in selected]
    recorded = [_finite(t) and t >= 0 for t in raw]
    # An episode evaluated in a forked process loses its policy clock when it is
    # stopped at the cutoff (Linux; on macOS episodes run in-process and keep it).
    # It ran until the cutoff, so it is charged the cutoff instead of making the
    # whole policy untimed. Crashed episodes without a time stay missing.
    times = [
        float(timeout) if not ok and e.get("timed_out") and timeout is not None else t
        for e, t, ok in zip(selected, raw, recorded)
    ]
    valid = [_finite(t) and t >= 0 for t in times]
    row["timing_coverage"] = sum(recorded) / len(raw)
    row["filled_timeouts"] = sum(v and not ok for v, ok in zip(valid, recorded))
    # Missing/crashed timing must not make a policy look artificially fast.
    total = sum(times) if all(valid) else None
    row["mean_policy_s"] = total / len(selected) if total is not None else None
    steps = [e.get("num_steps") for e in selected]
    denominator = sum(steps) if all(_finite(s) and s >= 0 for s in steps) else 0
    row["policy_s_per_step"] = (
        total / denominator if total is not None and denominator > 0 else None
    )
    for cap in caps:
        # A longer budget cannot recover outcomes censored by the original cutoff.
        unknown = timeout is not None and cap > float(timeout)
        unknown |= timeout is None and any(e.get("timed_out") for e in selected)
        unknown |= any(e["solved"] and not ok for e, ok in zip(selected, valid))
        row[f"cap_{cap:g}"] = (
            None
            if unknown
            else sum(
                bool(e["solved"]) and ok and t <= cap
                for e, t, ok in zip(selected, times, valid)
            )
            / len(selected)
        )
    return row


def load(args: argparse.Namespace) -> tuple[list[dict], list[str]]:
    """Deduplicate overlapping paths and report skipped records explicitly."""
    inputs = [(None, p) for p in args.dirs]
    for group in args.group or []:
        if len(group) < 2:
            raise ValueError("each --group needs NAME DIR [DIR ...]")
        inputs.extend((group[0], Path(p)) for p in group[1:])
    assigned: dict[Path, str | None] = {}
    notes = []
    for label, root in inputs:
        paths = discover(root)
        if not paths:
            raise ValueError(f"no results.json found under {root}")
        for path in paths:
            if path in assigned and assigned[path] != label:
                raise ValueError(f"same run assigned to multiple groups: {path}")
            assigned[path] = label
    rows = []
    for path, label in assigned.items():
        try:
            row = measure(path, args.subset, args.caps, args.include_incomplete)
        except (ValueError, TypeError, KeyError, yaml.YAMLError) as error:
            notes.append(f"Skipped {path}: {error}")
            continue
        model = row["model"] + (f" ({row['effort']})" if row["effort"] else "")
        labels = {
            "prompt": row["prompt"],
            "model": model,
            "model-prompt": f"{model} / {row['prompt']}",
            "folder": path.parent.parent.name,
        }
        row["group"] = label if label is not None else labels[args.group_by]
        rows.append(row)
    if not rows:
        raise ValueError("no usable runs\n" + "\n".join(notes))
    for env in sorted({r["env"] for r in rows}):
        members = [r for r in rows if r["env"] == env]
        if len({r["subset"] for r in members}) > 1:
            raise ValueError(
                f"{env}: mixed held-out/all subsets; use --subset all or separate inputs"
            )
        if len({r["suite_id"] for r in members}) > 1:
            notes.append(
                f"{env}: evaluation settings differ between runs; check suite_id "
                "and input configs before interpreting comparisons."
            )
        duplicates = Counter((r["group"], r["seed"]) for r in members)
        if any(n > 1 for n in duplicates.values()):
            notes.append(
                f"{env}: repeated seeds within groups; all distinct run folders "
                "are retained. Check runs.csv for reruns or pooled conditions."
            )
        hosts = {r["host"] for r in members}
        if len(hosts - {"unknown"}) > 1:
            notes.append(
                f"{env}: multiple evaluation hosts {sorted(hosts)}; "
                "raw timings may not be comparable."
            )
    return rows, notes


def frontier(rows: list[dict], time_key: str) -> list[bool | None]:
    """Minimize time and maximize solve rate; retain exact ties on the frontier."""
    flags: list[bool | None] = []
    for row in rows:
        x, y = row.get(time_key), row.get("solve_rate")
        if not _finite(x) or not _finite(y):
            flags.append(None)
            continue
        dominated = any(
            _finite(other.get(time_key))
            and _finite(other.get("solve_rate"))
            and other[time_key] <= x
            and other["solve_rate"] >= y
            and (other[time_key] < x or other["solve_rate"] > y)
            for other in rows
        )
        flags.append(not dominated)
    return flags


def summarize(rows: list[dict], caps: list[float]) -> list[dict]:
    """Equal-weight policy means and between-policy standard deviations."""
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for row in rows:
        groups[row["env"], row["group"]].append(row)
    summary = []
    for (env, group), members in groups.items():
        row = {
            "env": env,
            "group": group,
            "subset": members[0]["subset"],
            "n_runs": len(members),
            "n_selected": sum(r["n_selected"] for r in members),
        }
        for metric in (*METRICS, *(f"cap_{c:g}" for c in caps)):
            values = [r[metric] for r in members if _finite(r.get(metric))]
            row[f"n_{metric}"] = len(values)
            # A group with missing runtime/cap observations cannot gain a frontier
            # position by averaging just its conveniently measured policies.
            complete = len(values) == len(members)
            usable = bool(values) and (
                complete or metric not in TIME_METRICS and not metric.startswith("cap_")
            )
            row[metric] = float(np.mean(values)) if usable else None
            row[f"{metric}_std"] = (
                float(np.std(values, ddof=1)) if usable and len(values) > 1 else None
            )
        summary.append(row)
    for records in (rows, summary):
        for env in {r["env"] for r in records}:
            members = [r for r in records if r["env"] == env]
            for metric in TIME_METRICS:
                for row, flag in zip(members, frontier(members, metric)):
                    row[f"pareto_{metric}"] = flag
    return summary


def correlations(rows: list[dict]) -> list[dict]:
    """Exploratory per-environment associations; constant data has no estimate."""
    output = []
    for env in sorted({r["env"] for r in rows}):
        for metric in TIME_METRICS:
            members = [r for r in rows if r["env"] == env and _finite(r.get(metric))]
            xs = [r[metric] for r in members]
            ys = [r["solve_rate"] for r in members]
            variable = len(members) >= 3 and len(set(xs)) > 1 and len(set(ys)) > 1
            rho, pvalue = stats.spearmanr(xs, ys) if variable else (None, None)
            output.append(
                {
                    "env": env,
                    "time_metric": metric,
                    "n_runs": len(members),
                    "spearman_rho": rho,
                    "p_value": pvalue,
                    "note": (
                        "exploratory; unadjusted p-value"
                        if variable
                        else "insufficient runs or constant values"
                    ),
                }
            )
    return output


def _write_csv(path: Path, rows: list[dict]) -> None:
    keys = list(dict.fromkeys(k for row in rows for k in row))
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=keys)
        writer.writeheader()
        writer.writerows(rows)


def plots(rows: list[dict], summary: list[dict], caps: list[float], out: Path) -> None:
    """Draw per-run points, group means/frontiers, and post-hoc budget curves."""
    envs = sorted({r["env"] for r in rows})
    groups = list(dict.fromkeys(r["group"] for r in rows))
    if set(groups).issubset({"N", "N_L", "N_S", "N_LS"}):
        groups = [g for g in ("N", "N_L", "N_S", "N_LS") if g in groups]
    palette = plt.get_cmap("tab10" if len(groups) <= 10 else "tab20")
    colors = {g: palette(i % palette.N) for i, g in enumerate(groups)}
    views = [
        (
            "mean_policy_s",
            "Mean policy seconds per selected episode",
            "pareto_episode.png",
        ),
        (
            "policy_s_per_step",
            "Policy seconds per action step (total time / total steps)",
            "pareto_decision.png",
        ),
        ("caps", "Post-hoc per-episode policy-time budget (s)", "cap_curves.png"),
    ]
    for metric, xlabel, filename in views:
        columns = min(3, math.ceil(math.sqrt(len(envs))))
        fig, axes = plt.subplots(
            math.ceil(len(envs) / columns),
            columns,
            squeeze=False,
            figsize=(5.2 * columns, 4.2 * math.ceil(len(envs) / columns)),
        )
        for ax, env in zip(axes.flat, envs):
            for group in groups:
                members = [r for r in rows if r["env"] == env and r["group"] == group]
                aggregates = [
                    r for r in summary if r["env"] == env and r["group"] == group
                ]
                if not aggregates:
                    continue
                aggregate = aggregates[0]
                if metric == "caps":
                    values = [aggregate[f"cap_{c:g}"] for c in caps]
                    ax.plot(
                        caps,
                        [np.nan if v is None else v for v in values],
                        marker="o",
                        ms=3,
                        color=colors[group],
                        label=group,
                    )
                else:
                    timed = [r for r in members if _finite(r.get(metric))]
                    ax.scatter(
                        [r[metric] for r in timed],
                        [r["solve_rate"] for r in timed],
                        s=24,
                        alpha=0.45,
                        color=colors[group],
                        label=group,
                    )
                    if aggregate[metric] is not None:
                        ax.scatter(
                            aggregate[metric],
                            aggregate["solve_rate"],
                            s=100,
                            marker="D",
                            color=colors[group],
                            edgecolors="black",
                            linewidths=0.7,
                        )
            if metric != "caps":
                best = sorted(
                    [r for r in summary if r["env"] == env and r[f"pareto_{metric}"]],
                    key=itemgetter(metric),
                )
                ax.plot(
                    [r[metric] for r in best],
                    [r["solve_rate"] for r in best],
                    color="black",
                    lw=1,
                    ls="--",
                    label="group-mean frontier",
                )
            ax.set_xscale(
                "log" if metric == "caps" else "symlog",
                **({} if metric == "caps" else {"linthresh": 1e-6}),
            )
            subset = next(r["subset"] for r in rows if r["env"] == env)
            ax.set_title(f"{env}\n{subset}", fontsize=10)
            ax.set_ylim(-0.03, 1.03)
            ax.set_xlabel(xlabel, fontsize=8)
            ax.set_ylabel("Evaluation solve rate")
            ax.grid(alpha=0.2)
            ax.legend(fontsize=7, loc="best")
        for ax in list(axes.flat)[len(envs) :]:
            ax.set_visible(False)
        fig.suptitle(
            (
                "Time-budget curves"
                if metric == "caps"
                else "Performance–runtime trade-off · "
                "dots: policies; diamonds: group means"
            ),
            fontsize=12,
        )
        fig.tight_layout()
        fig.savefig(out / filename, dpi=160)
        plt.close(fig)


def analyze(args: argparse.Namespace) -> None:
    """Create a reproducible report without evaluating or modifying any input run."""
    if any(not math.isfinite(c) or c <= 0 for c in args.caps):
        raise ValueError("--caps must contain positive finite seconds")
    args.caps = sorted(set(args.caps))
    rows, notes = load(args)
    summary = summarize(rows, args.caps)
    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    _write_csv(out / "runs.csv", rows)
    _write_csv(out / "groups.csv", summary)
    _write_csv(out / "tradeoff_by_env.csv", correlations(rows))
    cap_rows = [
        {
            "env": r["env"],
            "group": r["group"],
            "cap_s": c,
            "solve_rate": r[f"cap_{c:g}"],
            "n_available": r[f"n_cap_{c:g}"],
            "n_runs": r["n_runs"],
        }
        for r in summary
        for c in args.caps
    ]
    _write_csv(out / "cap_curves.csv", cap_rows)
    plots(rows, summary, args.caps, out)
    lines = [
        "# Performance–runtime analysis",
        "",
        f"{len(rows)} policies across {len({r['env'] for r in rows})} environments.",
        "",
        "Raw recorded policy times; no machine-speed correction. "
        "Compare timings collected on equivalent hardware/load.",
        "",
        "Both Pareto axes use the indicated subset. `auto` uses held-out "
        "counts/levels when recorded, otherwise all evaluation episodes. "
        "`solve_all` in the CSV always includes every recorded episode.",
        "",
        "| Environment | Group | Subset | Policies | Solve % | "
        "Seconds/episode | Seconds/step |",
        "|---|---|---|---:|---:|---:|---:|",
    ]
    for row in summary:

        def fmt(key: str, factor: float = 1, row: dict = row) -> str:
            return f"{row[key] * factor:.4g}" if row[key] is not None else "—"

        lines.append(
            f"| {row['env']} | {row['group']} | {row['subset']} | {row['n_runs']} "
            f"| {fmt('solve_rate', 100)} | {fmt('mean_policy_s')} "
            f"| {fmt('policy_s_per_step')} |"
        )
    lines += [
        "",
        "## Interpretation",
        "",
        "- Each policy has equal weight. CSV standard deviations describe "
        "variation across policies, not confidence intervals.",
        "- A frontier point has no alternative with both lower/equal time and "
        "higher/equal success, with at least one strict improvement. Frontiers "
        "are computed separately per environment, for individual policies and "
        "group means; they are empirical, not significance claims.",
        "- Policy time includes reset, action selection, and update; simulator "
        "time is excluded. Seconds/step divides total policy time by total "
        "action steps in the selected episodes.",
        "- Missing timing excludes a policy from runtime frontiers. A group "
        "with incomplete timing has no mean-runtime frontier point. "
        "Zero recorded times remain valid.",
        "- A timed-out episode without a recorded policy time (forked evaluation "
        "loses the clock when it stops an episode at the cutoff) is charged the "
        "evaluation cutoff. `filled_timeouts` in runs.csv counts them "
        f"({sum(r.get('filled_timeouts', 0) for r in rows)} episodes in this "
        "report).",
        "- Cap curves count an episode as solved only if it originally "
        "succeeded within the stated policy-time budget. Budgets above the "
        "original evaluation cutoff are unavailable, not extrapolated. "
        "A group curve requires every policy to have an available value.",
        "- Correlations and their unadjusted p-values are exploratory "
        "associations, not causal prompt effects.",
        "- runs.csv records every source path, saved host (when available), "
        "seed, suite identifier, subset, cost, and timing coverage. "
        "groups.csv contains equal-weight means, standard deviations, "
        "sample counts, and Pareto flags.",
        "",
        "## Plots",
        "",
        "![Episode-time frontier](pareto_episode.png)",
        "![Decision-time frontier](pareto_decision.png)",
        "![Time-budget curves](cap_curves.png)",
    ]
    if notes:
        lines += ["", "## Input notes", ""] + [f"- {note}" for note in notes]
    (out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out / "analysis.json").write_text(
        json.dumps(
            {
                "subset": args.subset,
                "group_by": args.group_by,
                "caps": args.caps,
                "sources": [r["path"] for r in rows],
                "notes": notes,
            },
            indent=2,
        )
        + "\n"
    )
    for note in notes:
        print(note)
    print(
        f"{len(rows)} runs, {len(summary)} environment/group combinations "
        f"-> {out / 'summary.md'}"
    )
