#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BENCHMARK="${1:-}"; CONDITION="${2:-AI_ONLY}"; REPLICATE="${3:-1}"; BASE_SEED="${4:-1101}"; MODE="${5:-execute}"
if [[ -z "$BENCHMARK" || "$BENCHMARK" == --help || "$BENCHMARK" == -h ]]; then
  printf '%s\n' 'Usage: ./scripts/run-selected-benchmark.sh BENCHMARK [AI_ONLY|AI_HITL] [REPLICATE] [BASE_SEED] [--preflight-only]'
  exit 0
fi
case "$BENCHMARK" in
  spring-petclinic) WORKTREE="$ROOT/workspaces/spring-petclinic";;
  jpetstore) WORKTREE="$ROOT/workspaces/jpetstore-6";;
  shopizer) WORKTREE="$ROOT/workspaces/shopizer";;
  apache-ofbiz) WORKTREE="$HOME/fmexp-benchmarks/ofbiz-framework";;
  *) printf 'ERROR: Unsupported benchmark: %s\n' "$BENCHMARK" >&2; exit 2;;
esac
cd "$ROOT"
python3 run_experiment.py environment-check --benchmark "$BENCHMARK" --worktree "$WORKTREE"
if [[ "$MODE" == --preflight-only ]]; then exit 0; fi
exec python3 run_experiment.py execute --benchmark "$BENCHMARK" --condition "$CONDITION" --replicate "$REPLICATE" --seed "$BASE_SEED" --worktree "$WORKTREE"
