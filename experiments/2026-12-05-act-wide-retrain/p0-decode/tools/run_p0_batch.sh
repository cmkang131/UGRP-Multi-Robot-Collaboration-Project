#!/bin/bash
# usage: run_p0_batch.sh <parallel> <jobs-file>   jobs-file lines: "<tag> <plans_dir> <seed> [flags...]"
PAR=$1; JOBS=$2
xargs -P $PAR -L1 ~/p0/tools/run_p0_one.sh < $JOBS
echo BATCH_DONE $(date -u) $JOBS
