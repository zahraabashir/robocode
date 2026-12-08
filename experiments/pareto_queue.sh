#!/usr/bin/env bash
# Run the Pareto round-1 prompt versions for one env, several runs at a time.
#
#   ENV=packing3d_generalized P=4 bash experiments/pareto_queue.sh
#
# Settings (environment variables):
#   ENV       env config name (required), e.g. clutteredretrieval2d_generalized
#   P         runs at the same time (default 4)
#   MODE      all (default), develop, or evaluate; evaluate needs no Docker
#   VERSIONS  prompt versions (default "N N_L N_S N_LS")
#   SEEDS     replicate seeds (default "42 24 222 424 444")
#   OUT       output folder (default multirun/pareto-r1-$ENV)
#   PYTHON    host interpreter (default .venv/bin/python)
#   EVAL_SEED experimenter-only suite seed (default 792075)
#   NUM_EVAL_TASKS  evaluation episodes saved in the checkpoint (default 100)
#   EXTRA     more Hydra overrides for every run (default none), e.g.
#             EXTRA=environment.hold_out_from_synthesis=true
#   SCENE_SEEDS  one development scene per replicate (default none), as
#             replicate:scene pairs, e.g. SCENE_SEEDS="42:7 24:913"; adds
#             environment.development_scene_seed=<scene> to that replicate's runs
#   DRY_RUN=1 print the commands without running anything
#
# Jobs are queued seed by seed, so all versions of a seed run side by side and
# share the machine's load. A run with a results.json is skipped, so re-launching
# resumes. A development.json also skips synthesis: develop skips it, while all
# and evaluate finish its evaluation. Only folders without a completed development
# checkpoint are moved to $OUT/_failed/ and developed again.
# Policy times measured while several runs share the Mac are noisy: re-score all
# final policies one at a time on an idle machine before comparing timing.
set -euo pipefail

: "${ENV:?set ENV, e.g. ENV=packing3d_generalized}"
P=${P:-4}
MODE=${MODE:-all}
VERSIONS=${VERSIONS:-"N N_L N_S N_LS"}
SEEDS=${SEEDS:-"42 24 222 424 444"}
OUT=${OUT:-multirun/pareto-r1-$ENV}
DRY_RUN=${DRY_RUN:-0}
PYTHON=${PYTHON:-.venv/bin/python}
EVAL_SEED=${EVAL_SEED:-792075}
NUM_EVAL_TASKS=${NUM_EVAL_TASKS:-100}
EXTRA=${EXTRA:-}
SCENE_SEEDS=${SCENE_SEEDS:-}
cd "$(dirname "${BASH_SOURCE[0]}")/.."

case $MODE in
    all|develop|evaluate) ;;
    *) echo "MODE must be all, develop, or evaluate" >&2; exit 1 ;;
esac

run_one() {
    local name=$1 seed=$2 extra dir logfile synthesis=1
    case $name in
        N) extra="" ;;
        N_L) extra="approach.neutral_time_limit_s=60" ;;
        N_S) extra="approach.neutral_speed_prompt=true" ;;
        N_LS) extra="approach.neutral_time_limit_s=60 approach.neutral_speed_prompt=true" ;;
        *) echo "unknown version $name" >&2; return 1 ;;
    esac
    local pair
    for pair in $SCENE_SEEDS; do
        if [ "${pair%%:*}" = "$seed" ]; then
            extra="$extra environment.development_scene_seed=${pair#*:}"
        fi
    done
    dir=$OUT/$name/replicate_$seed
    local cmd=("$PYTHON" experiments/run_experiment.py "mode=$MODE"
        approach=agentic approach/backend=codex_gpt6
        approach.backend.reasoning_effort=high "environment=$ENV" primitive_level=none
        approach.container_backend=docker approach.blackbox=true
        approach.blackbox_strict=true approach.prompt_style=neutral
        approach.max_budget_usd=20.0 max_steps=1000 "num_eval_tasks=$NUM_EVAL_TASKS"
        "eval_seed=$EVAL_SEED" eval_timeout=600 "replicate_seed=$seed" $extra $EXTRA
        "hydra.run.dir=$dir")
    if [ -f "$dir/results.json" ]; then
        echo "$(date '+%m-%d %H:%M') skip  $name seed $seed (done)"
        return 0
    fi
    logfile=$dir/console.log
    if [ -f "$dir/development.json" ]; then
        if [ "$MODE" = develop ]; then
            echo "$(date '+%m-%d %H:%M') skip  $name seed $seed (developed)"
            return 0
        fi
        cmd=("$PYTHON" experiments/evaluate_runs.py "$dir")
        synthesis=0
        logfile=$dir/evaluation-console.log
    elif [ "$MODE" = evaluate ]; then
        echo "No development checkpoint: $dir" >&2
        return 1
    fi
    if [ "$DRY_RUN" = 1 ]; then
        printf '%q ' "${cmd[@]}"
        printf '\n'
        return 0
    fi
    if [ "$synthesis" = 1 ] && ! docker info >/dev/null 2>&1; then
        echo "Docker is not running: start Docker Desktop first" >&2
        return 1
    fi
    if [ "$synthesis" = 1 ] && [ -d "$dir" ]; then
        mkdir -p "$OUT/_failed"
        mv "$dir" "$OUT/_failed/${name}_${seed}_$(date +%m%d-%H%M%S)"
    fi
    mkdir -p "$dir"
    echo "$(date '+%m-%d %H:%M') start $name seed $seed"
    if "${cmd[@]}" >"$logfile" 2>&1; then
        echo "$(date '+%m-%d %H:%M') done  $name seed $seed"
    else
        echo "$(date '+%m-%d %H:%M') FAIL  $name seed $seed (see $logfile)"
        return 1
    fi
}
export -f run_one
export ENV OUT DRY_RUN MODE PYTHON EVAL_SEED NUM_EVAL_TASKS EXTRA SCENE_SEEDS

for seed in $SEEDS; do
    for name in $VERSIONS; do
        echo "$name $seed"
    done
done | xargs -P "$P" -n 2 bash -c 'run_one "$@"' _
echo "$(date '+%m-%d %H:%M') queue finished"
