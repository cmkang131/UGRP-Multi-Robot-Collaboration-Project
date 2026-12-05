#!/bin/bash
# usage: run_eval_one.sh <tag> <model_actor_dir> <seed>   (tree ~/eval/src, sim venv, actor venv)
TAG=$1; MODEL=$2; SEED=$3
cd ~/eval/src
export UGRP_GCP1_PROJECT=ugrp-sim-d-1016 MUJOCO_GL=osmesa OMP_NUM_THREADS=1 LP_NUM_THREADS=${LP_NUM_THREADS:-2}
OUT=~/eval/out-$TAG/$SEED
[ -e $OUT ] && exit 0
mkdir -p ~/eval/out-$TAG
start=$(date +%s)
~/wide/src/.venv-sim/bin/python -m scripts.run_grasp_act_student --plan ${PLANS:-~/eval/plans}/plan-$SEED.json --protocol ${PLANS:-~/eval/plans}/protocol.json \
  --model $MODEL --output $OUT --actor-python ${ACTOR_PY:-~/train/venv/bin/python} --cap-s ${CAP_S:-60} --actor-threads 1 > ~/eval/out-$TAG/$SEED.log 2>&1
echo "rc=$? wall=$(( $(date +%s)-start ))" > ~/eval/out-$TAG/$SEED.done
