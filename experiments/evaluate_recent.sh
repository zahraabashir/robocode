#!/usr/bin/env bash
# Evaluate the four recent development campaigns + Clutter: 100 saved policies.
# Run from a cluster compute allocation with the repository's host dependencies.
# No Docker or agent calls. Runs are sequential and completed results are skipped.
#
#   DRY_RUN=1 bash experiments/evaluate_recent.sh
#   bash experiments/evaluate_recent.sh
#   OVERWRITE=1 bash experiments/evaluate_recent.sh  # deliberately score again
#
# New campaigns: use evaluate_runs.py; results stay in their original folders.
# Clutter: use approach.load_dir and the saved config; scores go to CLUTTER_OUT.
# Its original scores and development metrics stay in multirun/pareto-r1/.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

PYTHON=${PYTHON:-.venv/bin/python}
DRY_RUN=${DRY_RUN:-0}
OVERWRITE=${OVERWRITE:-0}
CLUTTER_OUT=${CLUTTER_OUT:-multirun/cluster-eval-clutter}

for campaign in pareto-r1-packing3d_generalized pareto-r1-shelf3d_generalized \
                pareto-r1-pushpullhook2d pareto-r1-rovers_generalized pareto-r1; do
  for version in N N_L N_S N_LS; do
    for seed in 42 24 222 424 444; do
      run="$PWD/multirun/$campaign/$version/replicate_$seed"
      if [ ! -f "$run/sandbox/approach.py" ]; then
        echo "Missing saved policy: $run/sandbox/approach.py" >&2
        exit 1
      fi
      if [ "$campaign" = pareto-r1 ]; then
        config_dir="$run/.hydra"
        if [ -f "$run/.hydra_dev/config.yaml" ]; then config_dir="$run/.hydra_dev"; fi
        if [ ! -f "$config_dir/config.yaml" ]; then
          echo "Missing saved config: $config_dir/config.yaml" >&2
          exit 1
        fi
        out="$CLUTTER_OUT/$version/replicate_$seed"
        if [ "$OVERWRITE" != 1 ] && [ -f "$out/results.json" ]; then
          echo "Skip completed Clutter evaluation: $out"
          continue
        fi
        cmd=("$PYTHON" experiments/run_experiment.py
          --config-path "$config_dir" --config-name config
          ++mode=all "approach.load_dir=$run" "hydra.run.dir=$out")
      else
        if [ ! -f "$run/development.json" ]; then
          echo "Missing development checkpoint: $run/development.json" >&2
          exit 1
        fi
        cmd=("$PYTHON" experiments/evaluate_runs.py "$run")
        if [ "$OVERWRITE" = 1 ]; then cmd+=(--overwrite); fi
      fi
      printf '%q ' "${cmd[@]}"
      printf '\n'
      if [ "$DRY_RUN" != 1 ]; then "${cmd[@]}"; fi
    done
  done
done
