#!/bin/bash
# usage: run_eval_batch.sh <parallel> <model_actor_dir> <jobs-file>   jobs-file lines: "<tag> <plans_dir> <seed>"   (cap 90 sim-s, same runner/flags as run_eval_one.sh)
PAR=$1; export MODEL=$2; JOBS=$3
export CAP_S=90 LP_NUM_THREADS=${LP_NUM_THREADS:-2}
xargs -P $PAR -L1 bash -c 'PLANS=$1 ~/eval/run_eval_one.sh $0 $MODEL $2' < $JOBS
echo EVAL_BATCH_DONE $(date -u) $JOBS
