"""Queue resumption must not repeat completed policy development."""

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "experiments/pareto_queue.sh"


def run_queue(tmp_path, mode, *, developed=False, dry=False, exitcode=0):
    """Use a fake host interpreter; no Docker or model calls are made."""
    directory = tmp_path / "runs/N/replicate_42"
    directory.mkdir(parents=True)
    if developed:
        (directory / "development.json").write_text("{}")
    (directory / "keep.txt").write_text("original development")
    executable = tmp_path / "python"
    executable.write_text(
        f'#!/bin/bash\nprintf "%s\\n" "$@" > "{tmp_path / "arguments"}"\n'
        f"exit {exitcode}\n"
    )
    executable.chmod(0o755)
    return (
        subprocess.run(
            ["bash", str(SCRIPT)],
            env={
                **os.environ,
                "ENV": "packing3d_generalized",
                "P": "1",
                "MODE": mode,
                "VERSIONS": "N",
                "SEEDS": "42",
                "OUT": str(tmp_path / "runs"),
                "PYTHON": str(executable),
                "DRY_RUN": "1" if dry else "0",
            },
            capture_output=True,
            text=True,
            check=False,
        ),
        directory,
    )


def test_develop_skips_completed_development(tmp_path):
    """Repeated development commands reuse the completed artifact."""
    result, directory = run_queue(tmp_path, "develop", developed=True)
    assert result.returncode == 0
    assert "(developed)" in result.stdout
    assert not (tmp_path / "arguments").exists()
    assert (directory / "keep.txt").exists()


@pytest.mark.parametrize("mode", ["all", "evaluate"])
def test_existing_development_dispatches_only_evaluation(tmp_path, mode):
    """Both full and evaluation modes resume a saved policy without synthesis."""
    result, directory = run_queue(tmp_path, mode, developed=True)
    assert result.returncode == 0, result.stderr
    args = (tmp_path / "arguments").read_text().splitlines()
    assert args == ["experiments/evaluate_runs.py", str(directory)]
    assert (directory / "keep.txt").exists()
    assert not (tmp_path / "runs/_failed").exists()


def test_evaluate_missing_checkpoint_fails_without_synthesis(tmp_path):
    """Evaluation never falls back to development when its checkpoint is missing."""
    result, directory = run_queue(tmp_path, "evaluate")
    assert result.returncode != 0
    assert "No development checkpoint" in result.stderr
    assert not (tmp_path / "arguments").exists()
    assert (directory / "keep.txt").exists()


def test_evaluation_failure_is_reported_and_preserves_development(tmp_path):
    """A failed evaluator causes a failed queue without discarding its input."""
    result, directory = run_queue(tmp_path, "evaluate", developed=True, exitcode=7)
    assert result.returncode != 0
    assert (directory / "development.json").exists()
    assert (directory / "keep.txt").exists()


def test_develop_dry_run_keeps_unfinished_folder(tmp_path):
    """Previewing commands has no side effects on incomplete development."""
    result, directory = run_queue(tmp_path, "develop", dry=True)
    assert result.returncode == 0
    assert "mode=develop" in result.stdout
    assert (directory / "keep.txt").exists()
    assert not (tmp_path / "arguments").exists()
