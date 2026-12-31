#!/usr/bin/env bash
# 6-Trial 3-Robot Ping-Pong CMAS vs OWN Real ACT Experiment Suite
#
# Forward trials (1, 3, 5): ugrp1 (Room 0) -> ras1 (Room 1) -> ras2 (Room 2)  [--sign-ids 0,1,2]
# Reverse trials (2, 4, 6): ras2  (Room 2) -> ras1 (Room 1) -> ugrp1 (Room 0) [--sign-ids 2,1,0]
# (Ping-Pong order eliminates manual human cube reset between trials 1->2, 2->3, 3->4, 4->5!)
#
# Usage:
#   bash run_3r_live_suite.sh --dry-run --out /tmp/test_3r_suite_dry
#   bash run_3r_live_suite.sh --color green --out runs/live_3r_pingpong
#   bash run_3r_live_suite.sh --color green --only 5,6 --out runs/live_3r_pingpong

set -euo pipefail

KIT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="${PY:-python3}"

DRY_RUN=0
FLEET_APPLY=1
COLOR="green"
PLANNER="nemotron"
CAP_S="240"
ONLY="1,2,3,4,5,6"
OUT=""

usage() {
  cat <<EOF
Usage: bash $(basename "$0") [options]
  --dry-run                Skip preflight and run all selected trials in --dry-run mode (zero robot motion)
  --no-fleet-apply         Live mode: run preflight_fleet.sh check-only (no file sync / server restart);
                           the per-robot >= 6850 mV + server-running gate still runs before trials
  --color green|red|blue   Target cube color (default: green)
  --out <dir>              Output directory (default: $KIT/runs/{live|dry}_3r_pingpong_<timestamp>)
  --only <csv>             Comma-separated trial numbers to run from 1..6 (default: 1,2,3,4,5,6)
  --planner nemotron|replay Planner backend (default: nemotron)
  --cap-s <sec>            Per-skill wall timeout in seconds (default: 240)
  -h, --help               Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --no-fleet-apply) FLEET_APPLY=0; shift ;;
    --color) COLOR="${2:?missing value for --color}"; shift 2 ;;
    --out) OUT="${2:?missing value for --out}"; shift 2 ;;
    --only) ONLY="${2:?missing value for --only}"; shift 2 ;;
    --planner) PLANNER="${2:?missing value for --planner}"; shift 2 ;;
    --cap-s) CAP_S="${2:?missing value for --cap-s}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "[ERROR] Unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

case "$COLOR" in
  green|red|blue) ;;
  *) echo "[ERROR] --color must be green, red, or blue (got '$COLOR')" >&2; exit 2 ;;
esac

case "$PLANNER" in
  nemotron|replay) ;;
  *) echo "[ERROR] --planner must be nemotron or replay (got '$PLANNER')" >&2; exit 2 ;;
esac

if [[ -z "$OUT" ]]; then
  STAMP="$(date +%Y%m%dT%H%M%S)"
  PREFIX="live"
  [[ "$DRY_RUN" -eq 1 ]] && PREFIX="dry"
  OUT="$KIT/runs/${PREFIX}_3r_pingpong_${COLOR}_${STAMP}"
fi
mkdir -p "$OUT"

want_trial() {
  local num="$1"
  [[ ",${ONLY}," == *",${num},"* ]]
}

echo "========================================================================"
echo " 3-Robot Ping-Pong CMAS vs OWN Real ACT Suite"
echo " mode=$([[ "$DRY_RUN" -eq 1 ]] && echo DRY-RUN || echo LIVE)  color=$COLOR  planner=$PLANNER  only=$ONLY"
echo " out=$OUT"
echo "========================================================================"

if [[ "$DRY_RUN" -eq 0 ]]; then
  if [[ "$FLEET_APPLY" -eq 1 ]]; then
    echo "[PREFLIGHT] Running preflight_fleet.sh --apply --start-servers ..."
    bash "$KIT/preflight_fleet.sh" --apply --start-servers
  else
    echo "[PREFLIGHT] Running preflight_fleet.sh (check-only, --no-fleet-apply) ..."
    bash "$KIT/preflight_fleet.sh" || true
  fi
  echo "[PREFLIGHT] Verifying all 3 robots (ugrp1, ras1, ras2) >= 6850 mV + servers running ..."
  "$PY" -c "
import sys, types
sys.path.insert(0, '$KIT')
import run_real_comm_exp as m
a = types.SimpleNamespace(hosts='', repo=m.REPO_DEFAULT)
ex = m.RealExecutor(a, lambda *x, **k: None)
bad = []
for r in ('ugrp1', 'ras1', 'ras2'):
    ok, info = ex.preflight(r)
    print(f'  [{r}] ok={ok} battery_mv={info.get(\"battery_mv\")} err={info.get(\"error\")}', flush=True)
    if not ok:
        bad.append((r, info.get('error')))
if bad:
    raise SystemExit(f'PREFLIGHT NO-GO: {bad}')
print('[PREFLIGHT] ALL 3 ROBOTS GO!', flush=True)
"
else
  echo "[PREFLIGHT] Skipped (--dry-run mode, zero robot contact)."
fi

run_one_trial() {
  local num="$1"
  local mode="$2"
  local fault="$3"
  local robots="$4"
  local sign_ids="$5"
  local door_dirs="$6"
  local desc="$7"

  if ! want_trial "$num"; then
    return 0
  fi

  echo ""
  echo "------------------------------------------------------------------------"
  echo "[TRIAL $num/6] $desc"
  echo "  mode=$mode  fault=$fault  robots=$robots  sign_ids=$sign_ids  door_dirs=$door_dirs"
  echo "------------------------------------------------------------------------"

  local extra_args=()
  if [[ "$DRY_RUN" -eq 1 ]]; then
    extra_args+=(--dry-run)
  fi

  "$PY" "$KIT/run_real_comm_exp.py" \
    --mode "$mode" \
    --fault "$fault" \
    --robots "$robots" \
    --sign-ids "$sign_ids" \
    --door-directions "$door_dirs" \
    --planner "$PLANNER" \
    --pick-policy act \
    --skill-backend green_room \
    --skill-mode mixed \
    --color "$COLOR" \
    --marker-dict apriltag36h11 \
    --wb-temp auto \
    --cap-s "$CAP_S" \
    --operator-auto \
    --out "$OUT" \
    "${extra_args[@]}"
}

# Forward (0 -> 1 -> 2): ugrp1 -> ras1 -> ras2
FWD_ROBOTS="ugrp1,ras1,ras2"
FWD_SIGNS="0,1,2"
FWD_DIRS="ugrp1=right,ras1=right,ras2=left"

# Reverse (2 -> 1 -> 0): ras2 -> ras1 -> ugrp1
REV_ROBOTS="ras2,ras1,ugrp1"
REV_SIGNS="2,1,0"
REV_DIRS="ras2=left,ras1=left,ugrp1=right"

run_one_trial 1 cmas none         "$FWD_ROBOTS" "$FWD_SIGNS" "$FWD_DIRS" "CMAS | none | Forward (0->1->2, lands at ID 2)"
run_one_trial 2 own  none         "$REV_ROBOTS" "$REV_SIGNS" "$REV_DIRS" "OWN  | none | Reverse (2->1->0, returns to ID 0)"
run_one_trial 3 cmas drop_r2      "$FWD_ROBOTS" "$FWD_SIGNS" "$FWD_DIRS" "CMAS | drop_r2 | Forward (0->1->2, lands at ID 2)"
run_one_trial 4 own  drop_r2      "$REV_ROBOTS" "$REV_SIGNS" "$REV_DIRS" "OWN  | drop_r2 | Reverse (2->1->0, returns to ID 0)"
run_one_trial 5 cmas order_change "$FWD_ROBOTS" "$FWD_SIGNS" "$FWD_DIRS" "CMAS | order_change | Forward (0->1->2, reroutes to ID 1)"
run_one_trial 6 own  order_change "$REV_ROBOTS" "$REV_SIGNS" "$REV_DIRS" "OWN  | order_change | Reverse (2->1->0, reroutes to ID 1)"

echo ""
echo "========================================================================"
echo "[AGGREGATE] Building comparison_table.md ..."
"$PY" "$KIT/run_real_comm_exp.py" --aggregate "$OUT"

echo "[PLOT] Building comparison_charts.png ..."
python3 "$KIT/plot_comm_results.py" "$OUT"

echo "========================================================================"
echo "DONE! Outputs:"
echo "  Table : $OUT/comparison_table.md"
echo "  Charts: $OUT/comparison_charts.png"
echo "========================================================================"
