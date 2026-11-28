"""Complete developed run folders on this host, without Docker or agent calls.

    python experiments/evaluate_runs.py path/to/replicate_42
    python experiments/evaluate_runs.py multirun/pareto-r1-packing3d_generalized

A parent directory discovers all development.json checkpoints below it. Runs are
evaluated sequentially to avoid competing policy-time measurements. Existing
results are skipped unless --overwrite is supplied. Failed attempts can be retried
with the same command; a retry starts the full evaluation suite afresh.
"""

import argparse
import logging
from pathlib import Path

# Running this file puts experiments/ on sys.path; it is not an installed package.
# pylint: disable-next=import-error
from run_experiment import evaluate_saved_run  # type: ignore[import-not-found]

from robocode.utils.development_checkpoint import CHECKPOINT


def main() -> int:
    """Finish one run, or all saved runs below one or more campaign folders."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directories", nargs="+", type=Path)
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Reevaluate even when results.json exists",
    )
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s"
    )
    runs: set[Path] = set()
    for directory in args.directories:
        directory = directory.resolve()
        checkpoints = (
            [directory / CHECKPOINT]
            if (directory / CHECKPOINT).is_file()
            else sorted(directory.rglob(CHECKPOINT))
        )
        if not checkpoints:
            parser.error(f"No development checkpoints in {directory}")
        runs.update(p.parent for p in checkpoints)
    failures = 0
    for directory in sorted(runs):
        handler = logging.FileHandler(directory / "evaluation.log")
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(name)s %(levelname)s %(message)s")
        )
        logging.getLogger().addHandler(handler)
        try:
            evaluate_saved_run(directory, overwrite=args.overwrite)
        except Exception:  # pylint: disable=broad-exception-caught
            failures += 1
            logging.exception(
                "Evaluation failed for %s; development is preserved", directory
            )
        finally:
            logging.getLogger().removeHandler(handler)
            handler.close()
    return int(failures > 0)


if __name__ == "__main__":
    raise SystemExit(main())
