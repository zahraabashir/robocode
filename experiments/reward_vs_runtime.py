"""Where agent-written policies sit on test reward vs policy run time.

Phase 0 of the reward-vs-runtime study. It reads only stored results (no agent
runs, no re-scoring) and asks three things:

1. Trade-off: within one environment, do slower policies get more test reward?
2. Model position: under the same prompt, do models sit at consistently different
   places (slower/stronger vs faster/weaker) across environments?
3. Cap curves: what each policy would score under a tighter per-episode time
   limit, counting an episode as failed when its policy time exceeds the limit.

Sources: the results-viewer cache (four agents, old prompt, KinDER and PDDL envs).
With --include-local, also local Astra runs with other prompts (ClutteredRetrieval2D
and Obstruction2D neutral, Virtual Tools v1/v2/v3/neutral; scored on this Mac).

Machine speed: runs were scored on different machines (the cluster, Bowen's
workstation, this Mac), so raw policy times are not comparable. Every episode also
records the simulator's own time, and the simulator code is identical for all runs
of an env, so it calibrates the machine. Episode i is the same test case in every
run of an env (same eval seed), so each run's speed factor is the median over
episodes of (its simulator time per step / the median simulator time per step of
all runs on that episode). Policy times are divided by that factor: they read as
seconds on a typical scoring machine. Raw times are kept in ``t_step_raw``.

For arbitrary run/campaign folders, use the general Pareto report instead::

    python experiments/reward_vs_runtime.py DIR [DIR ...] --group-by prompt --out DIR
    python experiments/reward_vs_runtime.py --group NAME DIR [DIR ...] --out DIR

Folder mode uses raw recorded times, supports any environment and named groups,
and selects held-out counts when recorded (otherwise all evaluation episodes).
Use --subset all to compare all episodes. No environments or policies are loaded.
Without folder arguments, the original Phase 0 cache analysis is unchanged.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402  pylint: disable=wrong-import-position
import numpy as np  # noqa: E402  pylint: disable=wrong-import-position
from scipy import stats  # noqa: E402  pylint: disable=wrong-import-position

REPO = Path(__file__).resolve().parents[1]
CACHE = (
    Path.home()
    / ".cache/robocode-results-viewer/1sNuRoRxMxh7_VDE93hWn_ZNHBd74Uzt2/runs/Blackbox"
)
AGENTS = {
    "Claude Code Opus 5": "Opus 5",
    "Claude Code Opus 5.5 High": "Opus 5.5",
    "Codex GPT5.6 Sol": "Sol",
    "Codex GPT6 Astra": "Astra",
}
# Folders in the cache that hold superseded or incomplete copies.
EXCLUDED_PARTS = ("outdated", "bad - too", "-partial")
CAPS = (0.01, 0.03, 0.1, 0.3, 1.0, 3.0, 10.0, 30.0, 60.0, 600.0)
VTG_HELD_OUT = range(18, 28)

# Validated categorical slots (dataviz reference palette, all-pairs for 3 hues);
# Opus 5, with timing for only half its runs, is a neutral series.
COLORS = {
    "Opus 5.5": "#2a78d6",
    "Sol": "#eb6834",
    "Astra": "#1baf7a",
    "Opus 5": "#8a8984",
}
MARKERS = {"Opus 5.5": "o", "Sol": "s", "Astra": "^", "Opus 5": "D"}
MODEL_ORDER = ("Opus 5", "Opus 5.5", "Sol", "Astra")
INK, INK_2, GRID = "#0b0b0b", "#52514e", "#e4e3df"


@dataclass
class Run:
    """One generated policy and its stored evaluation."""

    model: str
    env: str
    seed: str
    prompt: str
    machine: str
    path: str
    episodes: list[dict[str, Any]] = field(repr=False)
    test_mask: list[bool] = field(repr=False)
    test_kind: str
    cost_usd: float | None
    restarts: int | None
    stop_reason: str | None
    # Simulator slowness of the scoring machine relative to a typical one (1 = typical).
    speed: float = 1.0

    @property
    def timed(self) -> bool:
        """Whether the run includes per-episode policy timing."""
        return bool(self.episodes) and "policy_time_s" in self.episodes[0]


# -- loading -------------------------------------------------------------------

ENV_PAT = re.compile(r"^([a-z0-9_]+?)__agentic__")
SEED_PAT = re.compile(r"(?:replicate_|__seed)(\d+)")
DATE_PAT = re.compile(r"20\d\d-\d\d-\d\d_\d\d-\d\d-\d\d")


def _test_mask(result: dict[str, Any]) -> tuple[list[bool], str]:
    """Held-out-count episodes when the env has them, else every episode."""
    episodes = result.get("per_episode") or []
    held = ((result.get("count_regimes") or {}).get("held_out") or {}).get("counts")
    if held and all("object_count" in e for e in episodes):
        return [e["object_count"] in held for e in episodes], "held-out counts"
    return [True] * len(episodes), "all episodes (new seeds)"


def load_cache() -> list[Run]:
    """Old-prompt runs of the four agents; the latest copy wins for duplicates."""
    latest: dict[tuple[str, str, str], tuple[str, Path]] = {}
    for folder, model in AGENTS.items():
        for res in (CACHE / folder).rglob("results.json"):
            rel = res.relative_to(CACHE).as_posix()
            if "/sandbox/" in rel or any(x in rel for x in EXCLUDED_PARTS):
                continue
            parts = rel.split("/")
            exp = next((p for p in parts if ENV_PAT.match(p)), None)
            if exp is None or "__strict__" not in exp:
                continue
            env = ENV_PAT.match(exp).group(1)  # type: ignore[union-attr]
            seed = next(
                (m.group(1) for p in reversed(parts) if (m := SEED_PAT.search(p))),
                "?",
            )
            dates = DATE_PAT.findall(rel)
            stamp = max(dates) if dates else ""
            key = (model, env, seed)
            if key not in latest or stamp > latest[key][0]:
                latest[key] = (stamp, res)
    runs = []
    for (model, env, seed), (_, res) in sorted(latest.items()):
        # Bowen launched 30 Astra runs on his own workstation; the rest ran on the
        # cluster (the scoring host of the other models' runs is not recorded).
        host = "bowen" if "bowen" in res.as_posix() else "cluster"
        runs.append(_run(model, env, seed, "old", host, res))
    return runs


def _sim_step_times(run: Run) -> dict[int, float]:
    """Simulator seconds per step for each episode that has them."""
    out = {}
    for i, e in enumerate(run.episodes):
        env_t, steps = e.get("env_time_s"), e.get("num_steps")
        if env_t and steps:
            out[i] = env_t / steps
    return out


def calibrate(runs: list[Run]) -> None:
    """Set each run's machine-speed factor from its simulator times (see module
    docstring). Runs without simulator times keep factor 1."""
    by_env: dict[str, list[Run]] = defaultdict(list)
    for r in runs:
        if r.timed:
            by_env[r.env].append(r)
    for rs in by_env.values():
        per_run = [_sim_step_times(r) for r in rs]
        per_episode: dict[int, list[float]] = defaultdict(list)
        for times in per_run:
            for i, t in times.items():
                per_episode[i].append(t)
        reference = {i: float(np.median(ts)) for i, ts in per_episode.items()}
        for r, times in zip(rs, per_run):
            ratios = [t / reference[i] for i, t in times.items() if reference[i] > 0]
            if ratios:
                r.speed = float(np.median(ratios))


def _run(model: str, env: str, seed: str, prompt: str, machine: str, res: Path) -> Run:
    result = json.loads(res.read_text(encoding="utf-8"))
    mask, kind = _test_mask(result)
    return Run(
        model=model,
        env=env,
        seed=seed,
        prompt=prompt,
        machine=machine,
        path=str(res),
        episodes=result.get("per_episode") or [],
        test_mask=mask,
        test_kind=kind,
        cost_usd=result.get("agent_cost_usd"),
        restarts=result.get("gen_unconfirmed_solution_retries"),
        stop_reason=result.get("gen_stop_reason"),
    )


def load_local() -> list[Run]:
    """Astra runs with other prompts, scored on this Mac."""
    runs = []
    for env in ("clutteredretrieval2d_generalized", "obstruction2d_generalized"):
        for res in sorted(
            (REPO / "multirun/neutral").glob(f"{env}*/replicate_*/results.json")
        ):
            seed = res.parent.name.split("_")[-1]
            runs.append(_run("Astra", env, seed, "neutral", "mac", res))
    # The CR2D neutral runs now live with the Pareto round-1 versions (as N).
    for res in sorted((REPO / "multirun/pareto-r1/N").glob("replicate_*/results.json")):
        seed = res.parent.name.split("_")[-1]
        runs.append(
            _run(
                "Astra", "clutteredretrieval2d_generalized", seed, "neutral", "mac", res
            )
        )
    vtg = {
        "v1": {"42": "vtg-astra-strict-all-r42-full-reeval"}
        | {s: f"vtg-astra-strict-v1-r{s}" for s in ("24", "1", "2", "3")},
        "v2": {
            s: f"vtg-astra-strict-generalize-r{s}" for s in ("42", "24", "1", "2", "3")
        },
        "v3": {s: f"vtg-astra-strict-v3-r{s}" for s in ("42", "24", "3")}
        | {s: f"vtg-astra-strict-v3-r{s}-reeval" for s in ("1", "2")},
    }
    for version, seeds in vtg.items():
        for seed, folder in seeds.items():
            runs.append(
                _vtg(
                    _run(
                        "Astra",
                        "virtual_tools",
                        seed,
                        version,
                        "mac",
                        REPO / "outputs" / folder / "results.json",
                    )
                )
            )
    for res in sorted((REPO / "multirun/vtg-neutral").glob("replicate_*/results.json")):
        seed = res.parent.name.split("_")[-1]
        runs.append(_vtg(_run("Astra", "virtual_tools", seed, "neutral", "mac", res)))
    return runs


def _vtg(run: Run) -> Run:
    """Virtual Tools: episode i is level i; levels 18-27 are held out."""
    run.test_mask = [i in VTG_HELD_OUT for i in range(len(run.episodes))]
    run.test_kind = "held-out levels"
    return run


# -- per-run measures -----------------------------------------------------------


def measures(run: Run) -> dict[str, Any]:
    """Reward, time and cap-curve numbers for one run."""
    eps = run.episodes
    test = [e for e, m in zip(eps, run.test_mask) if m]
    row: dict[str, Any] = {
        "model": run.model,
        "env": run.env,
        "seed": run.seed,
        "prompt": run.prompt,
        "machine": run.machine,
        "n_episodes": len(eps),
        "n_test": len(test),
        "test_kind": run.test_kind,
        "solve_all": _mean(e["solved"] for e in eps),
        "solve_test": _mean(e["solved"] for e in test),
        "cost_usd": run.cost_usd,
        "restarts": run.restarts,
        "stop_reason": run.stop_reason,
        "timed": run.timed,
        "speed_factor": run.speed,
    }
    if not run.timed:
        return row
    # A crashed episode has no time; it counts as a failure but not in time stats.
    timed_eps = [e for e in eps if e.get("policy_time_s") is not None]
    raw = np.array([e["policy_time_s"] for e in timed_eps], dtype=float)
    times = raw / run.speed  # seconds on a typical scoring machine
    steps = np.array([max(e.get("num_steps") or 1, 1) for e in timed_eps], dtype=float)
    solved = np.array([bool(e["solved"]) for e in timed_eps])
    row |= {
        "t_step_raw": float(raw.sum() / steps.sum()),
        "t_step": float(times.sum() / steps.sum()),
        "t_ep_median": float(np.median(times)),
        "t_ep_p95": float(np.percentile(times, 95)),
        "t_ep_max": float(times.max()),
        "t_solved_median": float(np.median(times[solved])) if solved.any() else None,
        "n_timed_out": int(sum(bool(e.get("timed_out")) for e in eps)),
    }
    test_times = (
        np.array([e.get("policy_time_s") or math.inf for e in test], dtype=float)
        / run.speed
    )
    test_solved = np.array([bool(e["solved"]) for e in test])
    for cap in CAPS:
        row[f"cap_{cap:g}"] = (
            float((test_solved & (test_times <= cap)).mean()) if len(test) else None
        )
    return row


def _mean(values: Any) -> float | None:
    values = [float(v) for v in values]
    return sum(values) / len(values) if values else None


# -- analyses -------------------------------------------------------------------


def tradeoff_by_env(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per env (old prompt): Spearman of test reward with log time, across runs."""
    by_env = defaultdict(list)
    for r in rows:
        if r["prompt"] == "old" and r["timed"] and r["solve_test"] is not None:
            by_env[r["env"]].append(r)
    out = []
    for env, rs in sorted(by_env.items()):
        reward = np.array([r["solve_test"] for r in rs])
        entry: dict[str, Any] = {
            "env": env,
            "n_runs": len(rs),
            "test_kind": rs[0]["test_kind"],
            "mean_test": float(reward.mean()),
            "sd_test": float(reward.std()),
        }
        if reward.std() < 0.02 or len(rs) < 6:
            entry["verdict"] = "no spread (ceiling/floor)"
            out.append(entry)
            continue
        for key in ("t_step", "t_ep_median", "t_ep_p95"):
            x = np.log10([max(r[key], 1e-6) for r in rs])
            rho, p = stats.spearmanr(x, reward)
            entry[f"rho_{key}"], entry[f"p_{key}"] = (
                float(cast(Any, rho)),
                float(cast(Any, p)),
            )
        rho_w = _within_model_rho(rs)
        entry["rho_t_step_within_model"] = rho_w
        rho, p = entry["rho_t_step"], entry["p_t_step"]
        if p < 0.05:
            entry["verdict"] = "slower = better" if rho > 0 else "faster = better"
        else:
            entry["verdict"] = "no clear link"
        out.append(entry)
    return out


def _within_model_rho(rs: list[dict[str, Any]]) -> float | None:
    """Spearman after removing each model's own mean (ranks within the env)."""
    reward_rank = stats.rankdata([r["solve_test"] for r in rs])
    time_rank = stats.rankdata([r["t_step"] for r in rs])
    groups = defaultdict(list)
    for i, r in enumerate(rs):
        groups[r["model"]].append(i)
    xs, ys = [], []
    for idx in groups.values():
        if len(idx) < 3:
            continue
        xs += list(time_rank[idx] - time_rank[idx].mean())
        ys += list(reward_rank[idx] - reward_rank[idx].mean())
    if len(xs) < 6 or np.std(xs) == 0 or np.std(ys) == 0:
        return None
    return float(cast(Any, stats.pearsonr(xs, ys)[0]))


def model_positions(rows: list[dict[str, Any]], seed: int = 0) -> list[dict[str, Any]]:
    """Each model's mean within-env z-scores of log time and test reward, with a
    bootstrap over environments."""
    by_env = defaultdict(list)
    for r in rows:
        if r["prompt"] == "old" and r["timed"] and r["solve_test"] is not None:
            by_env[r["env"]].append(r)
    per_env: dict[str, dict[str, tuple[float, float]]] = {}
    for env, rs in by_env.items():
        t = np.log10([max(r["t_step"], 1e-6) for r in rs])
        y = np.array([r["solve_test"] for r in rs])
        tz = (t - t.mean()) / t.std() if t.std() > 0 else np.zeros_like(t)
        yz = (y - y.mean()) / y.std() if y.std() > 0 else np.zeros_like(y)
        acc = defaultdict(list)
        for r, a, b in zip(rs, tz, yz):
            acc[r["model"]].append((a, b))
        per_env[env] = {m: tuple(np.mean(v, axis=0)) for m, v in acc.items()}
    rng = np.random.default_rng(seed)
    envs = sorted(per_env)
    out = []
    for model in MODEL_ORDER:
        have = [e for e in envs if model in per_env[e]]
        if not have:
            continue
        pts = np.array([per_env[e][model] for e in have])
        boots = np.array(
            [pts[rng.integers(0, len(pts), len(pts))].mean(axis=0) for _ in range(2000)]
        )
        lo, hi = np.percentile(boots, [2.5, 97.5], axis=0)
        out.append(
            {
                "model": model,
                "n_envs": len(have),
                "time_z": float(pts[:, 0].mean()),
                "time_z_lo": float(lo[0]),
                "time_z_hi": float(hi[0]),
                "reward_z": float(pts[:, 1].mean()),
                "reward_z_lo": float(lo[1]),
                "reward_z_hi": float(hi[1]),
                "slowest_share": _slowest_share(per_env, model, have),
            }
        )
    return out


def curve_winners(
    rows: list[dict[str, Any]],
    tight: float = 0.1,
    loose: float = 60.0,
    tol: float = 0.02,
) -> list[dict[str, Any]]:
    """Per env (old prompt): which model's mean cap curve is highest under a tight
    and a loose limit. Models within ``tol`` of the best share the win."""
    by_env: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    for r in rows:
        if r["prompt"] == "old" and r["timed"] and r.get("cap_60") is not None:
            by_env[r["env"]][r["model"]].append(r)
    out = []
    for env, models in sorted(by_env.items()):
        means = {
            cap: {
                m: float(np.mean([r[f"cap_{cap:g}"] for r in rs]))
                for m, rs in models.items()
            }
            for cap in (tight, loose)
        }
        winners = {
            cap: sorted(m for m, v in vals.items() if v >= max(vals.values()) - tol)
            for cap, vals in means.items()
        }
        changes = not set(winners[tight]) & set(winners[loose])
        out.append(
            {
                "env": env,
                f"best_at_{tight:g}s": "+".join(winners[tight]),
                f"score_at_{tight:g}s": round(max(means[tight].values()), 2),
                f"best_at_{loose:g}s": "+".join(winners[loose]),
                f"score_at_{loose:g}s": round(max(means[loose].values()), 2),
                "best_model_changes": changes,
            }
        )
    return out


def within_model_pooled(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per model: do its slower seeds score better? Each run is centred on its own
    model's mean in that env (log time and test reward), and envs where all seeds
    score alike are skipped; the centred values are pooled across envs."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        if r["prompt"] == "old" and r["timed"] and r["solve_test"] is not None:
            groups[(r["model"], r["env"])].append(r)
    out = []
    for model in MODEL_ORDER:
        xs: list[float] = []
        ys: list[float] = []
        envs = 0
        for (m, _), rs in groups.items():
            if m != model or len(rs) < 3:
                continue
            y = np.array([r["solve_test"] for r in rs])
            if y.std() < 0.02:
                continue
            x = np.log10([max(r["t_step"], 1e-6) for r in rs])
            envs += 1
            xs += list(x - x.mean())
            ys += list(y - y.mean())
        if len(xs) > 5:
            rho, p = stats.spearmanr(xs, ys)
            out.append(
                {"model": model, "envs": envs, "runs": len(xs), "rho": rho, "p": p}
            )
    return out


def _slowest_share(per_env: dict, model: str, envs: list[str]) -> float:
    """Fraction of envs where this model has the highest mean time z."""
    wins = sum(
        max(per_env[e].items(), key=lambda item: item[1][0])[0] == model for e in envs
    )
    return wins / len(envs)


def kendall_w(rows: list[dict[str, Any]], models: tuple[str, ...]) -> dict[str, Any]:
    """Agreement of envs on the models' time ordering (median log t_step per model)."""
    by_env: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for r in rows:
        if r["prompt"] == "old" and r["timed"]:
            by_env[r["env"]][r["model"]].append(math.log10(max(r["t_step"], 1e-6)))
    blocks = [
        [float(np.median(by_env[e][m])) for m in models]
        for e in sorted(by_env)
        if all(by_env[e][m] for m in models)
    ]
    if len(blocks) < 3:
        return {"models": models, "n_envs": len(blocks), "W": None, "p": None}
    chi2, p = stats.friedmanchisquare(*np.array(blocks).T)
    n, k = len(blocks), len(models)
    ranks = np.array([stats.rankdata(b) for b in blocks])
    return {
        "models": models,
        "n_envs": n,
        "W": float(chi2 / (n * (k - 1))),
        "p": float(p),
        "mean_rank": dict(zip(models, ranks.mean(axis=0).round(2).tolist())),
    }


# -- figures --------------------------------------------------------------------


def _style(ax: plt.Axes) -> None:
    ax.grid(True, color=GRID, linewidth=0.6)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(INK_2)
    ax.tick_params(colors=INK_2, labelsize=7)


def fig_env_scatter(rows: list[dict[str, Any]], trade: list[dict], out: Path) -> None:
    """Small multiples: test reward vs per-decision time, one panel per env."""
    verdict = {t["env"]: t for t in trade}
    envs = sorted({r["env"] for r in rows if r["prompt"] == "old" and r["timed"]})
    cols = 5
    fig, axes = plt.subplots(
        math.ceil(len(envs) / cols),
        cols,
        figsize=(15, 3.0 * math.ceil(len(envs) / cols)),
    )
    for ax, env in zip(axes.flat, envs):
        for model in MODEL_ORDER:
            pts = [
                r
                for r in rows
                if r["env"] == env
                and r["model"] == model
                and r["prompt"] == "old"
                and r["timed"]
            ]
            if pts:
                ax.scatter(
                    [p["t_step"] for p in pts],
                    [p["solve_test"] for p in pts],
                    s=28,
                    c=COLORS[model],
                    marker=MARKERS[model],
                    edgecolors="white",
                    linewidths=0.8,
                    label=model,
                    zorder=3,
                )
        ax.set_xscale("log")
        ax.set_ylim(-0.05, 1.05)
        v = verdict.get(env, {})
        rho = v.get("rho_t_step")
        note = v.get("verdict", "")
        if rho is not None:
            note = f"ρ={rho:+.2f} · {note}"
        ax.set_title(
            f"{env.replace('_generalized', '')}\n{note}", fontsize=8, color=INK
        )
        _style(ax)
    for ax in list(axes.flat)[len(envs) :]:
        ax.axis("off")
    handles, labels = axes.flat[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", ncol=4, frameon=False, fontsize=9)
    fig.supxlabel(
        "Policy time per decision (s, machine-corrected, log scale)", color=INK_2
    )
    fig.supylabel("Test solve rate", color=INK_2)
    fig.tight_layout(rect=(0.01, 0.01, 1, 0.97))
    fig.savefig(out, dpi=150, facecolor="#fcfcfb")
    plt.close(fig)


def fig_model_positions(pos: list[dict[str, Any]], out: Path) -> None:
    """Each model's mean position across envs (within-env z-scores), with 95% CIs."""
    fig, ax = plt.subplots(figsize=(6, 5))
    for p in pos:
        m = p["model"]
        ax.errorbar(
            p["time_z"],
            p["reward_z"],
            xerr=[[p["time_z"] - p["time_z_lo"]], [p["time_z_hi"] - p["time_z"]]],
            yerr=[
                [p["reward_z"] - p["reward_z_lo"]],
                [p["reward_z_hi"] - p["reward_z"]],
            ],
            fmt=MARKERS[m],
            color=COLORS[m],
            ms=9,
            mec="white",
            mew=1.2,
            elinewidth=1.5,
            capsize=0,
            label=f"{m} ({p['n_envs']} envs)",
        )
        ax.annotate(
            m,
            (p["time_z"], p["reward_z"]),
            xytext=(7, 6),
            textcoords="offset points",
            fontsize=9,
            color=INK,
        )
    ax.axhline(0, color=INK_2, lw=0.8)
    ax.axvline(0, color=INK_2, lw=0.8)
    ax.set_xlabel(
        "Slower →   (mean within-env z of log corrected time per decision)", color=INK_2
    )
    ax.set_ylabel("Better →   (mean within-env z of test solve rate)", color=INK_2)
    ax.legend(
        frameon=False,
        fontsize=8,
        loc="upper center",
        bbox_to_anchor=(0.5, -0.13),
        ncol=4,
    )
    _style(ax)
    fig.tight_layout()
    fig.savefig(out, dpi=150, facecolor="#fcfcfb", bbox_inches="tight")
    plt.close(fig)


def fig_cap_curves(rows: list[dict[str, Any]], out: Path) -> None:
    """Mean cap curve per model and env (test episodes, caps up to 60 s)."""
    caps = [c for c in CAPS if c <= 60]
    envs = sorted({r["env"] for r in rows if r["prompt"] == "old" and r["timed"]})
    cols = 5
    fig, axes = plt.subplots(
        math.ceil(len(envs) / cols),
        cols,
        figsize=(15, 3.0 * math.ceil(len(envs) / cols)),
    )
    for ax, env in zip(axes.flat, envs):
        for model in MODEL_ORDER:
            rs = [
                r
                for r in rows
                if r["env"] == env
                and r["model"] == model
                and r["prompt"] == "old"
                and r["timed"]
                and r.get("cap_60") is not None
            ]
            if rs:
                ys = np.mean([[r[f"cap_{c:g}"] for c in caps] for r in rs], axis=0)
                ax.plot(
                    caps,
                    ys,
                    color=COLORS[model],
                    lw=2,
                    marker=MARKERS[model],
                    ms=3.5,
                    label=model,
                )
        ax.set_xscale("log")
        ax.set_ylim(-0.05, 1.05)
        ax.set_title(env.replace("_generalized", ""), fontsize=8, color=INK)
        _style(ax)
    for ax in list(axes.flat)[len(envs) :]:
        ax.axis("off")
    handles, labels = axes.flat[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", ncol=4, frameon=False, fontsize=9)
    fig.supxlabel(
        "Per-episode time limit applied after the fact "
        "(s, machine-corrected, log scale)",
        color=INK_2,
    )
    fig.supylabel("Test solve rate (mean over seeds)", color=INK_2)
    fig.tight_layout(rect=(0.01, 0.01, 1, 0.97))
    fig.savefig(out, dpi=150, facecolor="#fcfcfb")
    plt.close(fig)


PROMPT_COLORS = {
    "old": "#2a78d6",
    "neutral": "#eb6834",
    "v1": "#2a78d6",
    "v2": "#1baf7a",
    "v3": "#6250d6",
}


def fig_astra_prompts(rows: list[dict[str, Any]], out: Path) -> None:
    """Astra under different prompts: positions (top) and cap curves (bottom)."""
    panels = [
        ("clutteredretrieval2d_generalized", ("old", "neutral")),
        ("obstruction2d_generalized", ("old", "neutral")),
        ("virtual_tools", ("v1", "v2", "v3", "neutral")),
    ]
    fig, axes = plt.subplots(2, 3, figsize=(14, 8))
    for col, (env, prompts) in enumerate(panels):
        top, bottom = axes[0, col], axes[1, col]
        for prompt in prompts:
            rs = [
                r
                for r in rows
                if r["env"] == env
                and r["model"] == "Astra"
                and r["prompt"] == prompt
                and r["timed"]
            ]
            if not rs:
                continue
            color = PROMPT_COLORS[prompt]
            top.scatter(
                [r["t_step"] for r in rs],
                [r["solve_test"] for r in rs],
                s=40,
                c=color,
                edgecolors="white",
                linewidths=0.8,
                label=f"{prompt} ({rs[0]['machine']})",
                zorder=3,
            )
            caps = list(CAPS)
            ys = np.mean([[r[f"cap_{c:g}"] for c in caps] for r in rs], axis=0)
            bottom.plot(caps, ys, color=color, lw=2, label=prompt)
            cap = 600 if prompt == "neutral" else 60
            bottom.axvline(cap, color=color, lw=0.8, ls=":")
        title = env.replace("_generalized", "")
        top.set_title(f"{title}: one dot per run", fontsize=9, color=INK)
        top.set_xscale("log")
        top.set_ylim(-0.05, 1.05)
        top.set_xlabel("Policy time per decision (s)", fontsize=8, color=INK_2)
        top.set_ylabel("Test solve rate", fontsize=8, color=INK_2)
        top.legend(frameon=False, fontsize=7)
        bottom.set_title(
            f"{title}: cap curve (dotted = limit the run had)", fontsize=9, color=INK
        )
        bottom.set_xscale("log")
        bottom.set_ylim(-0.05, 1.05)
        bottom.set_xlabel("Per-episode time limit (s)", fontsize=8, color=INK_2)
        bottom.set_ylabel("Test solve rate (mean of 5 seeds)", fontsize=8, color=INK_2)
        bottom.legend(frameon=False, fontsize=7)
        _style(top)
        _style(bottom)
    fig.tight_layout()
    fig.savefig(out, dpi=150, facecolor="#fcfcfb")
    plt.close(fig)


# -- main -----------------------------------------------------------------------


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    keys: list[str] = []
    for r in rows:
        keys += [k for k in r if k not in keys]
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=keys)
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    """Dispatch explicit folders to Pareto reports or run the legacy cache study."""
    # Also support direct execution as ``python experiments/reward_vs_runtime.py``.
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    from experiments import pareto_analysis  # pylint: disable=import-outside-toplevel

    parser = argparse.ArgumentParser(description=__doc__)
    pareto_analysis.add_arguments(parser)
    parser.add_argument(
        "--out",
        type=Path,
        help="report folder (folder mode: outputs/pareto-analysis; "
        "legacy mode: outputs/reward-vs-runtime)",
    )
    parser.add_argument(
        "--include-local",
        action="store_true",
        help="also load the local Astra runs with other prompts (VTG, neutral)",
    )
    args = parser.parse_args()
    if args.dirs or args.group:
        args.out = args.out or REPO / "outputs/pareto-analysis"
        if args.include_local:
            parser.error("folder mode cannot be combined with --include-local")
        try:
            pareto_analysis.analyze(args)
        except ValueError as error:
            parser.error(str(error))
        return
    folder_options = ("--group-by", "--subset", "--caps", "--include-incomplete")
    if any(arg.split("=", 1)[0] in folder_options for arg in sys.argv[1:]):
        parser.error("folder analysis options require input directories or --group")
    args.out = args.out or REPO / "outputs/reward-vs-runtime"
    args.out.mkdir(parents=True, exist_ok=True)

    runs = load_cache() + (load_local() if args.include_local else [])
    calibrate(runs)
    rows = [measures(r) for r in runs]
    trade = tradeoff_by_env(rows)
    pos = model_positions(rows)
    w3 = kendall_w(rows, ("Opus 5.5", "Sol", "Astra"))
    w4 = kendall_w(rows, MODEL_ORDER)
    winners = curve_winners(rows)
    pooled = within_model_pooled(rows)

    _write_csv(args.out / "runs.csv", rows)
    _write_csv(args.out / "cap_curve_winners.csv", winners)
    _write_csv(args.out / "tradeoff_by_env.csv", trade)
    _write_csv(args.out / "model_positions.csv", pos)
    _write_csv(args.out / "within_model.csv", pooled)
    (args.out / "kendall_w.json").write_text(
        json.dumps({"three_models": w3, "four_models": w4}, indent=2), encoding="utf-8"
    )
    fig_env_scatter(rows, trade, args.out / "fig1_tradeoff_by_env.png")
    fig_model_positions(pos, args.out / "fig2_model_positions.png")
    fig_cap_curves(rows, args.out / "fig3_cap_curves.png")
    if args.include_local:
        fig_astra_prompts(rows, args.out / "fig4_astra_prompts.png")

    cache_rows = [r for r in rows if r["prompt"] == "old"]
    print(
        f"runs: {len(rows)} ({len(cache_rows)} cache, "
        f"{len(rows) - len(cache_rows)} local); "
        f"timed: {sum(r['timed'] for r in rows)}"
    )
    print("machine speed factor (simulator time vs typical; <1 = faster machine):")
    hosts: dict[tuple[str, str], list[float]] = defaultdict(list)
    for r in rows:
        if r["timed"]:
            hosts[(r["model"], r["machine"])].append(r["speed_factor"])
    for (model, host), fs in sorted(hosts.items()):
        print(
            f"  {model:9s} {host:8s} n={len(fs):3d} median={np.median(fs):.2f} "
            f"IQR={np.percentile(fs, 25):.2f}–{np.percentile(fs, 75):.2f}"
        )
    print("within-model test (slower seeds better?):")
    for w in pooled:
        print(
            f"  {w['model']:9s} envs={w['envs']:2d} runs={w['runs']:3d} "
            f"rho={w['rho']:+.2f} p={w['p']:.3f}"
        )
    counts: dict[str, int] = defaultdict(int)
    for t in trade:
        counts[t["verdict"]] += 1
    print("trade-off verdicts:", dict(counts))
    for p in pos:
        print(
            f"  {p['model']:9s} envs={p['n_envs']:2d} time_z={p['time_z']:+.2f} "
            f"[{p['time_z_lo']:+.2f},{p['time_z_hi']:+.2f}] "
            f"reward_z={p['reward_z']:+.2f} "
            f"[{p['reward_z_lo']:+.2f},{p['reward_z_hi']:+.2f}] "
            f"slowest in {p['slowest_share']:.0%}"
        )
    changed = [w for w in winners if w["best_model_changes"]]
    print(
        f"best model differs between a 0.1 s and a 60 s limit in {len(changed)} of "
        f"{len(winners)} envs:"
    )
    for w in changed:
        print(
            f"  {w['env']:34s} 0.1 s: {w['best_at_0.1s']} ({w['score_at_0.1s']})"
            f"  60 s: {w['best_at_60s']} ({w['score_at_60s']})"
        )
    print("Kendall W (3 models):", w3)
    print("Kendall W (4 models):", w4)
    print(f"outputs: {args.out}")


if __name__ == "__main__":
    main()
