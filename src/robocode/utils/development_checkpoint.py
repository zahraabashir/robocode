"""Portable handoff from policy development to host-side evaluation.

The original sandbox is never executed by a checkpoint evaluation. Each attempt
gets a fresh copy, so native builds and policy-written files cannot alter the
artifact being transferred or affect a later attempt.
"""

import hashlib
import importlib.metadata
import json
import os
import platform
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from omegaconf import DictConfig, OmegaConf

from robocode.utils.env_server import read_env_server_usage

CHECKPOINT = "development.json"
SCHEMA = 1
AGENTIC_TARGET = "robocode.approaches.agentic_approach.AgenticApproach"
_EXCLUDED = {".git", ".agent_sessions", "__pycache__"}


def write_json(path: Path, value: Any) -> None:
    """Publish a complete JSON file atomically, including on interrupted jobs."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(value, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def generation_results(approach: Any, directory: Path) -> dict[str, Any]:
    """Development metrics shared by immediate and deferred final results."""
    result = {}
    for attribute, key in (
        ("total_cost_usd", "agent_cost_usd"),
        ("num_generations", "num_generations"),
    ):
        value = getattr(approach, attribute, None)
        if value is not None:
            result[key] = value
    metrics = getattr(approach, "generation_metrics", None)
    if metrics is not None:
        result.update(metrics.to_dict())
    result.update(read_env_server_usage(directory) or {})
    return result


def provenance() -> dict:
    """Record code, dependencies and hardware without requiring a git checkout."""
    repo = Path(__file__).resolve().parents[3]

    def git(*args: str) -> str | None:
        try:
            return (
                subprocess.check_output(
                    ["git", "-C", str(repo), *args],
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                )
                .decode()
                .strip()
            )
        except (OSError, subprocess.SubprocessError):
            return None

    diff = git("diff", "HEAD", "--", "src", "experiments", "pyproject.toml", "uv.lock")
    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "hostname": platform.node(),
        "git_revision": git("rev-parse", "HEAD"),
        "git_diff_sha256": hashlib.sha256(diff.encode()).hexdigest() if diff else None,
        "submodules": git("submodule", "status"),
        "packages": dict(
            sorted(
                (d.metadata["Name"], d.version)
                for d in importlib.metadata.distributions()
                if d.metadata["Name"]
            )
        ),
    }


def artifact_hashes(sandbox: Path) -> dict[str, str]:
    """Hash all runtime files; reject links that would break after a transfer."""
    result = {}
    root = sandbox.resolve()
    for path in sorted(sandbox.rglob("*")):
        relative = path.relative_to(sandbox)
        if any(part in _EXCLUDED for part in relative.parts):
            continue
        if path.is_symlink():
            target = os.readlink(path)
            if Path(target).is_absolute() or not path.resolve().is_relative_to(root):
                raise ValueError(f"Non-portable sandbox symlink: {relative}")
            if not path.exists():
                raise ValueError(f"Broken sandbox symlink: {relative}")
            result[str(relative)] = "symlink:" + target
        elif path.is_file():
            with path.open("rb") as stream:
                result[str(relative)] = hashlib.file_digest(
                    stream, "sha256"
                ).hexdigest()
    if "approach.py" not in result:
        raise ValueError("Development did not produce sandbox/approach.py")
    return result


def save_checkpoint(
    directory: Path,
    cfg: DictConfig,
    env_name: str | None,
    approach: Any,
    eval_seeds: list[int],
    eval_counts: list[int] | None,
    episode_steps: list[int],
) -> dict:
    """Freeze the experimenter-only configuration after synthesis finishes."""
    checkpoint = {
        "schema": SCHEMA,
        "config": OmegaConf.to_container(cfg, resolve=True),
        "env_name": env_name,
        "generation_results": generation_results(approach, directory),
        "eval_seeds": eval_seeds,
        "eval_counts": eval_counts,
        "episode_max_steps": episode_steps,
        "artifact_hashes": artifact_hashes(directory / "sandbox"),
        "provenance": provenance(),
    }
    write_json(directory / CHECKPOINT, checkpoint)
    write_json(directory / "run_status.json", {"status": "development_complete"})
    return checkpoint


def load_checkpoint(directory: Path) -> dict:
    """Read a saved run and ensure its transferred artifact is unchanged."""
    checkpoint = json.loads((directory / CHECKPOINT).read_text(encoding="utf-8"))
    if checkpoint.get("schema") != SCHEMA:
        raise ValueError("Unsupported development checkpoint schema")
    if checkpoint["config"]["approach"]["_target_"] != AGENTIC_TARGET:
        raise ValueError("Deferred evaluation supports approach=agentic only")
    if artifact_hashes(directory / "sandbox") != checkpoint["artifact_hashes"]:
        raise ValueError(
            "Sandbox differs from the development checkpoint; refusing evaluation"
        )
    return checkpoint


def prepare_evaluation(directory: Path) -> Path:
    """Copy the original artifact into a new attempt; retain earlier attempts."""
    parent = directory / "evaluation"
    parent.mkdir(exist_ok=True)
    attempt = Path(tempfile.mkdtemp(prefix="attempt-", dir=parent))
    shutil.copytree(
        directory / "sandbox",
        attempt / "sandbox",
        symlinks=True,
        ignore=shutil.ignore_patterns(*_EXCLUDED),
    )
    return attempt
