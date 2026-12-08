#!/bin/bash
# usage: run_eval_all.sh <tag> <model_actor_dir> <parallel>   (all 40 seeds of wide-eval, cap 90 sim-s)
TAG=$1; MODEL=$2; PAR=$3
export CAP_S=90 LP_NUM_THREADS=${LP_NUM_THREADS:-2}
export -f 2>/dev/null
seq 91000 91039 | xargs -P $PAR -I{} ~/eval/run_eval_one.sh $TAG $MODEL {}
echo EVAL_DONE $TAG $(date -u) > ~/eval/EVAL_DONE-$TAG
