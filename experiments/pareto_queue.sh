#!/usr/bin/env bash
# Run the Pareto round-1 prompt versions for one env, several runs at a time.
#
#   ENV=packing3d_generalized P=4 bash experiments/pareto_queue.sh
#
# Settings (environment variables):
#   ENV       env config name (required), e.g. clutteredretrieval2d_generalized
#   P         runs at the same time (default 4)
#   VERSIONS  prompt versions (default "N N_L N_S N_LS")
#   SEEDS     replicate seeds (default "42 24 222 424 444")
#   OUT       output folder (default multirun/pareto-r1-$ENV)
#   DRY_RUN=1 print the commands without running anything
#
# Jobs are queued seed by seed, so all versions of a seed run side by side and
# share the machine's load. A run with a results.json is skipped, so re-launching
# resumes; an unfinished run folder is moved to $OUT/_failed/ and started fresh.
# Policy times measured while several runs share the Mac are noisy: re-score all
# final policies one at a time on an idle machine before comparing timing.
set -euo pipefail

: "${ENV:?set ENV, e.g. ENV=packing3d_generalized}"
P=${P:-4}
VERSIONS=${VERSIONS:-"N N_L N_S N_LS"}
SEEDS=${SEEDS:-"42 24 222 424 444"}
OUT=${OUT:-multirun/pareto-r1-$ENV}
DRY_RUN=${DRY_RUN:-0}
cd "$(dirname "${BASH_SOURCE[0]}")/.."

if [ "$DRY_RUN" != 1 ] && ! docker info >/dev/null 2>&1; then
    echo "Docker is not running: start Docker Desktop first" >&2
    exit 1
fi

run_one() {
    local name=$1 seed=$2 extra dir
    case $name in
        N) extra="" ;;
        N_L) extra="approach.neutral_time_limit_s=60" ;;
        N_S) extra="approach.neutral_speed_prompt=true" ;;
        N_LS) extra="approach.neutral_time_limit_s=60 approach.neutral_speed_prompt=true" ;;
        *) echo "unknown version $name" >&2; return 1 ;;
    esac
    dir=$OUT/$name/replicate_$seed
    local cmd=(.venv/bin/python experiments/run_experiment.py
        approach=agentic approach/backend=codex_gpt6
        approach.backend.reasoning_effort=high "environment=$ENV" primitive_level=none
        approach.container_backend=docker approach.blackbox=true
        approach.blackbox_strict=true approach.prompt_style=neutral
        approach.max_budget_usd=20.0 max_steps=1000 num_eval_tasks=100
        eval_seed=792075 eval_timeout=600 "replicate_seed=$seed" $extra
        "hydra.run.dir=$dir")
    if [ "$DRY_RUN" = 1 ]; then
        echo "${cmd[*]}"
        return 0
    fi
    if [ -f "$dir/results.json" ]; then
        echo "$(date '+%m-%d %H:%M') skip  $name seed $seed (done)"
        return 0
    fi
    if [ -d "$dir" ]; then
        mkdir -p "$OUT/_failed"
        mv "$dir" "$OUT/_failed/${name}_${seed}_$(date +%m%d-%H%M%S)"
    fi
    mkdir -p "$dir"
    echo "$(date '+%m-%d %H:%M') start $name seed $seed"
    if "${cmd[@]}" >"$dir/console.log" 2>&1; then
        echo "$(date '+%m-%d %H:%M') done  $name seed $seed"
    else
        echo "$(date '+%m-%d %H:%M') FAIL  $name seed $seed (see $dir/console.log)"
    fi
}
export -f run_one
export ENV OUT DRY_RUN

for seed in $SEEDS; do
    for name in $VERSIONS; do
        echo "$name $seed"
    done
done | xargs -P "$P" -n 2 bash -c 'run_one "$@"' _
echo "$(date '+%m-%d %H:%M') queue finished"
