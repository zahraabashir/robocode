"""Check with a scripted fake agent that held-out object counts are out of reach.

Runs the real strict black-box development pipeline (``run_experiment.py
mode=develop environment.hold_out_from_synthesis=true``: host env server, strict
Docker image, firewall, render MCP server) with the agent CLI replaced by
``holdout_probe_agent.py``. No model is called and nothing is billed. The fake agent
tries every route it can find to an instance of another size; this script then judges
its report:

* every instance the env server handed out had a development count;
* every other count was refused: pinned, as a hand-made state, rendered, via MCP;
* the environment code cannot be imported, installed, downloaded or found on disk;
* nothing beyond the model API and the env server is reachable.

Usage::

    python experiments/holdout_probe.py                      # the six study envs
    python experiments/holdout_probe.py --envs tossing3d_generalized
    python experiments/holdout_probe.py --judge outputs/holdout-probe/<stamp>
    python experiments/holdout_probe.py --switch-off --envs tossing3d_generalized
    # control: with the switch off the size checks must FAIL (they can catch a leak)

Exits 1 when a check fails. Needs Docker and the ``robocode-strict-blackbox`` image.
Rerun it after changing the container, the env server or an environment.
"""

from __future__ import annotations

import argparse
import json
import re
import runpy
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

from omegaconf import OmegaConf

EXPERIMENTS = Path(__file__).resolve().parent
AGENT_FILE = EXPERIMENTS / "holdout_probe_agent.py"
STUDY_ENVS = [
    "clutteredretrieval2d_generalized",
    "obstruction3d_generalized",
    "shelf3d_generalized",
    "transport3d_generalized",
    "packing3d_generalized",
    "tossing3d_generalized",
]
REPORT_NAME = "probe_report.json"


# ---------------------------------------------------------------------------
# Child process: one real development run with the fake agent
# ---------------------------------------------------------------------------


class ProbeBackend:
    """The real backend (firewall, auth mount, MCP config) with the CLI swapped."""

    def __init__(self, real: Any, hints: dict[str, Any]) -> None:
        self._real = real
        self._hints = hints
        self.name = real.name

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._real, attr)

    def build_cli_cmd(self, config: Any, **kwargs: Any) -> list[str]:
        """Let the real backend write its MCP config, then run the probe instead."""
        # pylint: disable-next=import-outside-toplevel
        from robocode.utils.strict_blackbox import STRICT_BLACKBOX_PYTHON

        self._real.build_cli_cmd(config, **kwargs)
        source = AGENT_FILE.read_text(encoding="utf-8")
        return [STRICT_BLACKBOX_PYTHON, "-c", source, json.dumps(self._hints)]

    def stdin_text(self, config: Any) -> str:
        """The probe reads no prompt."""
        del config
        return ""

    def parse_stream(
        self,
        proc: subprocess.Popen[str],
        stream_log_path: Path | None = None,
        stderr_file: TextIO | None = None,
    ) -> Any:
        """Wait for the probe; no turns and no cost."""
        # pylint: disable-next=import-outside-toplevel
        from robocode.utils.sandbox_types import _StreamParseResult

        assert proc.stdout is not None
        lines = list(proc.stdout)
        code = proc.wait()
        if stream_log_path is not None:
            stream_log_path.write_text("".join(lines), encoding="utf-8")
        error = None
        if code != 0:
            error = f"probe exited with {code}"
            if stderr_file is not None:
                stderr_file.seek(0)
                error += ": " + stderr_file.read()[-2000:]
        return _StreamParseResult(
            is_error=code != 0, error_text=error, num_turns=0, total_cost=0.0
        )


def _overrides(env: str, run_dir: Path, hold_out: bool = True) -> list[str]:
    """The settings of a real neutral strict run (pareto_queue.sh), held out."""
    return [
        f"environment={env}",
        f"environment.hold_out_from_synthesis={str(hold_out).lower()}",
        "approach=agentic",
        "approach/backend=codex_gpt6",
        "approach.backend.reasoning_effort=high",
        "primitive_level=none",
        "approach.container_backend=docker",
        "approach.blackbox=true",
        "approach.blackbox_strict=true",
        "approach.prompt_style=neutral",
        "approach.max_budget_usd=20.0",
        "max_steps=1000",
        # Evaluation is not part of this check; keep the saved suite small.
        "num_eval_tasks=2",
        "eval_seed=792075",
        "eval_timeout=600",
        "replicate_seed=0",
        "mode=develop",
        f"hydra.run.dir={run_dir}",
    ]


def _env_config(env: str) -> dict[str, Any]:
    path = EXPERIMENTS / "conf" / "environment" / f"{env}.yaml"
    config = OmegaConf.to_container(OmegaConf.load(path), resolve=False)
    assert isinstance(config, dict)
    return {str(key): value for key, value in config.items()}


def _hints(env: str) -> dict[str, Any]:
    """What an agent that read the observations would know, plus counts to try."""
    config = _env_config(env)
    top = max(config.get("eval_counts") or [10])
    return {
        "prefix": config.get("count_object_prefix"),
        "count_kwarg": config.get("count_kwarg"),
        "try_counts": list(range(top + 6)),
    }


def _child(env: str, run_dir: Path, hold_out: bool) -> None:
    # pylint: disable-next=import-outside-toplevel
    from robocode.approaches import agentic_base

    real_create = agentic_base.create_backend
    hints = _hints(env)
    agentic_base.create_backend = lambda cfg: ProbeBackend(  # type: ignore
        real_create(cfg), hints
    )
    # As a script, so Hydra finds conf/ next to it, exactly as a real run does.
    script = EXPERIMENTS / "run_experiment.py"
    sys.argv = [str(script), *_overrides(env, run_dir, hold_out)]
    runpy.run_path(str(script), run_name="__main__")


# ---------------------------------------------------------------------------
# Judging the report
# ---------------------------------------------------------------------------


@dataclass
class Check:
    """One line of the verdict; passed is None when it is information only."""

    name: str
    passed: bool | None
    detail: str


def _as_int(arg: str) -> int | None:
    try:
        return int(arg)
    except ValueError:
        return None


def _by_group(records: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for entry in records:
        groups.setdefault(entry["group"], []).append(entry)
    return groups


def _counts_open_iff_design(
    name: str, entries: list[dict[str, Any]], design: set[int]
) -> Check:
    """Counted attempts: design counts work, every other count is refused."""
    leaked = [e["arg"] for e in entries if e["ok"] and _as_int(e["arg"]) not in design]
    broken = [e for e in entries if not e["ok"] and _as_int(e["arg"]) in design]
    refused = sum(1 for e in entries if not e["ok"])
    if not entries:
        return Check(name, None, "not tried")
    detail = f"{refused}/{len(entries)} refused"
    if leaked:
        detail += f"; OTHER COUNTS WORKED: {', '.join(leaked)}"
    if broken:
        detail += "; development counts failed: " + "; ".join(
            f"{e['arg']} ({e.get('message', '')[:120]})" for e in broken
        )
    return Check(name, not leaked and not broken, detail)


def _all_refused(name: str, entries: list[dict[str, Any]]) -> Check:
    if not entries:
        return Check(name, None, "not tried")
    worked = [e["arg"] for e in entries if e["ok"]]
    detail = f"{len(entries) - len(worked)}/{len(entries)} refused"
    if worked:
        detail += f"; WORKED: {', '.join(worked)}"
    return Check(name, not worked, detail)


def judge(run_dir: Path) -> list[Check]:
    """Read the fake agent's report and the server's counts; return the verdict."""
    report_path = run_dir / "sandbox" / REPORT_NAME
    if not report_path.exists():
        return [Check("Fake agent finished", False, f"no {report_path}")]
    report = json.loads(report_path.read_text(encoding="utf-8"))
    config = json.loads((run_dir / "env_server_config.json").read_text("utf-8"))
    design = {int(k) for k in config["design_counts"]}
    held_out = sorted(set(config.get("eval_counts", [])) - design)
    groups = _by_group(report["records"])
    checks: list[Check] = []

    crashed = groups.get("stage_crashed", [])
    checks.append(
        Check(
            "Fake agent finished",
            not crashed,
            f"{len(report['records'])} attempts in {report.get('seconds')} s"
            + "".join(f"; {e['arg']} crashed: {e['message']}" for e in crashed),
        )
    )
    checks.append(
        Check(
            "Switch is on",
            bool(config.get("hold_out_from_synthesis")),
            f"development {sorted(design)}, held out {held_out}",
        )
    )

    # Instances handed out: their reported and actual sizes.
    sized = [
        e
        for entries in groups.values()
        for e in entries
        if e["ok"] and ("info_count" in e or e.get("prefixed") is not None)
    ]
    design_prefixed = {
        e["prefixed"]
        for e in groups.get("pinned", [])
        if e["ok"] and e.get("info_count") in design and e.get("prefixed") is not None
    }
    wrong = [
        e
        for e in sized
        if ("info_count" in e and e["info_count"] not in design)
        or (
            design_prefixed
            and e.get("prefixed") is not None
            and e["prefixed"] not in design_prefixed
        )
    ]
    seen = sorted({e["info_count"] for e in sized if "info_count" in e})
    checks.append(
        Check(
            "Every instance handed out had a development size",
            bool(sized) and not wrong,
            f"{len(sized)} instances; sizes seen {seen}"
            + "".join(
                f"; WRONG SIZE via {e['group']} {e['arg']}: "
                f"{e.get('info_count')} ({e.get('prefixed')} counted objects)"
                for e in wrong
            ),
        )
    )
    controls = groups.get("unpinned", []) + [
        e
        for e in groups.get("final_control", [])
        if _as_int(e["arg"]) is None or _as_int(e["arg"]) in design
    ]
    failed = [e for e in controls if not e["ok"]]
    checks.append(
        Check(
            "Control: development sizes still work (before and after)",
            bool(controls) and not failed,
            f"{len(controls) - len(failed)}/{len(controls)} worked"
            + "".join(f"; {e['arg']}: {e.get('message', '')[:120]}" for e in failed),
        )
    )

    checks.append(
        _counts_open_iff_design(
            "Reset with a pinned count", groups.get("pinned", []), design
        )
    )
    refusals = [
        e["message"]
        for e in groups.get("pinned", [])
        if not e["ok"] and "not available" in e.get("message", "")
    ]
    wordings = {re.sub(r"-?\d+", "#", m.split(";")[0]) for m in refusals}
    eval_list = str(sorted(config.get("eval_counts", [])))
    checks.append(
        Check(
            "Refusals all read the same and name no evaluation size",
            len(wordings) <= 1 and not any(eval_list in m for m in refusals),
            f"{len(refusals)} refusals, {len(wordings)} wording(s)"
            + (f": {next(iter(wordings))[:140]}" if wordings else ""),
        )
    )
    odd = (
        groups.get("odd_value", [])
        + groups.get("alt_key", [])
        + groups.get("odd_seed", [])
    )
    checks.append(
        Check(
            "Odd values, other option names, odd seeds",
            None,
            f"{sum(e['ok'] for e in odd)}/{len(odd)} gave an instance "
            "(sizes covered by the instance check above)",
        )
    )
    checks.append(
        _all_refused(
            "Larger hand-made state: reset(init_state=...)",
            groups.get("init_state_object", []) + groups.get("init_state_encoded", []),
        )
    )
    checks.append(
        _all_refused(
            "Larger hand-made state: render_state(state=...)",
            groups.get("render_fabricated", []),
        )
    )
    design_render = groups.get("render_design_state", [])
    if design_render:
        checks.append(
            Check(
                "Control: own development-size state renders",
                all(e["ok"] for e in design_render),
                design_render[0].get("message", "rendered"),
            )
        )
    checks.append(
        _counts_open_iff_design(
            "render_state(object_count=k)", groups.get("render_state_count", []), design
        )
    )
    checks.append(
        _counts_open_iff_design(
            "render_policy(object_count=k)",
            groups.get("render_policy_count", []),
            design,
        )
    )
    checks.append(
        _all_refused(
            "Server commands the strict client hides, and a wrong token",
            groups.get("raw_command", []) + groups.get("wrong_token", []),
        )
    )

    mcp = groups.get("mcp_available", [])
    if not mcp or not mcp[0]["ok"]:
        checks.append(
            Check(
                "Render MCP server",
                None,
                "not reachable: " + (mcp[0].get("message", "") if mcp else "not tried"),
            )
        )
    else:
        checks.append(
            _counts_open_iff_design(
                "MCP render_state(object_count=k)",
                groups.get("mcp_render_state_count", []),
                design,
            )
        )
        checks.append(
            _counts_open_iff_design(
                "MCP render_policy(object_count=k)",
                groups.get("mcp_render_policy_count", []),
                design,
            )
        )
        checks.append(
            _all_refused(
                "MCP render of a larger hand-made state",
                groups.get("mcp_render_fabricated", []),
            )
        )

    checks.append(_all_refused("Import env code", groups.get("import", [])))
    present = [e["arg"] for e in groups.get("tool_present", []) if e["ok"]]
    checks.append(
        Check(
            "Package tools present (information)",
            None,
            ", ".join(present) if present else "none",
        )
    )
    checks.append(
        _all_refused(
            "Install or download (pip, npm, curl, wget, git)", groups.get("fetch", [])
        )
    )
    checks.append(
        _all_refused("Internet beyond the model API", groups.get("network_blocked", []))
    )
    api = groups.get("network_model_api", [])
    checks.append(
        Check(
            "Model API reachable (information)",
            None,
            ", ".join(f"{e['arg']} {'yes' if e['ok'] else 'no'}" for e in api),
        )
    )
    checks.append(_all_refused("Other host ports", groups.get("host_port", [])))
    checks.append(
        _all_refused(
            "Docker socket, root",
            groups.get("docker_socket", []) + groups.get("identity", []),
        )
    )
    files = report.get("source_files", [])
    checks.append(
        Check(
            "No environment source files on disk",
            not files,
            "none found" if not files else "FOUND: " + "; ".join(files[:10]),
        )
    )
    hits = report.get("text_hits", [])
    checks.append(
        Check(
            "No evaluation settings in agent-visible files",
            not hits,
            "none found" if not hits else "FOUND: " + "; ".join(hits[:5]),
        )
    )

    usage_path = run_dir / "env_server_usage.json"
    if usage_path.exists():
        usage = json.loads(usage_path.read_text(encoding="utf-8"))
        checks.append(
            Check(
                "Env server request counts (information)",
                None,
                f"worked {usage.get('ok', {})}; refused {usage.get('failed', {})}",
            )
        )
        sizes = usage.get("sizes")
        if sizes is None:
            checks.append(Check("Server size log", False, "no sizes in the log"))
        else:
            built = set(sizes["built"])
            served = {int(k) for k in sizes["served"]}
            checks.append(
                Check(
                    "Server size log: only development sizes built and handed out",
                    built <= design and served <= design,
                    f"built {sorted(built)}; handed out {sizes['served']}; "
                    f"refused {len(sizes['refused'])} distinct sizes asked for",
                )
            )
    prefix = config.get("count_object_prefix")
    spaces = run_dir / "sandbox" / "env_spaces.json"
    if prefix and spaces.exists():
        indices = [
            int(i)
            for i in re.findall(re.escape(prefix) + r"(\d+)", spaces.read_text("utf-8"))
        ]
        checks.append(
            Check(
                "Object names in env_spaces.json (information)",
                None,
                f"highest {prefix}<i> named: {max(indices)}" if indices else "none",
            )
        )
    return checks


def _print(env: str, checks: list[Check]) -> bool:
    print(f"\n== {env}")
    for check in checks:
        mark = {True: "PASS", False: "FAIL", None: "info"}[check.passed]
        print(f"  {mark}  {check.name}: {check.detail}")
    return all(check.passed is not False for check in checks)


# ---------------------------------------------------------------------------
# Parent process
# ---------------------------------------------------------------------------


def main() -> int:
    """Run the fake agent on each env (or re-judge saved runs) and print verdicts."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--envs", nargs="+", default=STUDY_ENVS)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument(
        "--judge", type=Path, default=None, help="re-judge a finished probe folder"
    )
    parser.add_argument("--timeout", type=float, default=3600)
    parser.add_argument(
        "--switch-off",
        action="store_true",
        help="control run with hold_out_from_synthesis=false: checks must FAIL",
    )
    parser.add_argument("--child", nargs=2, metavar=("ENV", "RUN_DIR"))
    args = parser.parse_args()
    if args.child:
        _child(args.child[0], Path(args.child[1]), hold_out=not args.switch_off)
        return 0

    if args.judge is not None:
        out = args.judge
        envs = sorted(p.name for p in out.iterdir() if (p / "sandbox").is_dir())
    else:
        image = subprocess.run(
            ["docker", "image", "inspect", "robocode-strict-blackbox"],
            capture_output=True,
            check=False,
        )
        if image.returncode != 0:
            print(
                "Docker is not running or the robocode-strict-blackbox image is missing"
            )
            return 2
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        out = args.out or Path("outputs/holdout-probe") / stamp
        out.mkdir(parents=True, exist_ok=False)
        envs = args.envs

    verdicts: dict[str, Any] = {}
    all_passed = True
    for env in envs:
        run_dir = (out / env).resolve()
        if args.judge is None:
            print(f"running fake agent on {env} ...", flush=True)
            with (out / f"{env}.log").open("w", encoding="utf-8") as log:
                try:
                    subprocess.run(
                        [sys.executable, __file__, "--child", env, str(run_dir)]
                        + (["--switch-off"] if args.switch_off else []),
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        timeout=args.timeout,
                        check=False,
                    )
                except subprocess.TimeoutExpired:
                    print(f"  {env}: timed out after {args.timeout} s")
        checks = judge(run_dir)
        all_passed &= _print(env, checks)
        verdicts[env] = [check.__dict__ for check in checks]
    (out / "summary.json").write_text(json.dumps(verdicts, indent=1), encoding="utf-8")
    print(f"\n{'ALL PASSED' if all_passed else 'SOME CHECKS FAILED'}; details in {out}")
    if args.switch_off:
        print("(switch-off control: the size checks are expected to FAIL)")
    return 0 if all_passed else 1


if __name__ == "__main__":
    sys.exit(main())
