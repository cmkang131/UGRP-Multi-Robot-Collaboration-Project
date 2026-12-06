#!/bin/bash
# usage: run_p0_one.sh <tag> <plans_dir> <seed> [extra runner flags e.g. --wheel-snap-v1]    (runs on the VM; tree ~/eval/src; same flags as the original run_eval_one.sh)
TAG=$1; PLANS=$2; SEED=$3; shift 3
MODEL=${MODEL:-$HOME/models/histmask8000/actor}
cd ~/eval/src
export UGRP_GCP1_PROJECT=$(curl -s -H 'Metadata-Flavor: Google' http://metadata.google.internal/computeMetadata/v1/project/project-id)
export MUJOCO_GL=osmesa OMP_NUM_THREADS=1 LP_NUM_THREADS=${LP_NUM_THREADS:-2} POSE_LOG=1
OUT=~/eval/out-$TAG/$SEED
[ -e $OUT ] && exit 0
mkdir -p ~/eval/out-$TAG
start=$(date +%s)
~/wide/src/.venv-sim/bin/python -m scripts.run_grasp_act_student --plan $PLANS/plan-$SEED.json --protocol $PLANS/protocol.json \
  --model $MODEL --output $OUT --actor-python ~/train/venv/bin/python --cap-s ${CAP_S:-90} --actor-threads 1 "$@" > ~/eval/out-$TAG/$SEED.log 2>&1
echo "rc=$? wall=$(( $(date +%s)-start ))" > ~/eval/out-$TAG/$SEED.done
